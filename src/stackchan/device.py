"""One XiaoZhi device session: messaging, MCP calls, microphone events, and paced playback."""

import asyncio
import json
import logging
import uuid
from collections import deque

from aiohttp import WSMsgType

from . import visemes
from .audio import Audio, FRAME_BYTES, FRAME_MS, RATE, SAMPLES
from .camera import Camera
from .tools import HEAD


# The firmware leaves listening, and can later sleep, only once the server closes the session. XiaoZhi's own
# server closes it after a goodbye or 120 s without speech; this bridge does the same.
IDLE = 120
GOODBYE = 3  # quiet seconds after StackChan's goodbye, enough for queued audio and a follow-up reply to start


class Device:
    # Seconds of audio kept queued on the device to ride out Wi-Fi stalls. The device queues up to
    # 20 frames (2.4 s) and drops the rest. A tap or wake word lets this queue play out before it listens.
    LEAD = 0.5
    # After "tts start" the device discards audio until its main loop has switched to speaking.
    SETTLE = 0.15

    def __init__(self, ws, hello, vision_url, mic_rate=RATE, device_id=None, visemes=False):
        self.ws = ws
        self.id = device_id or "stackchan"  # XiaoZhi firmware sends its MAC address as Device-Id
        self.session_id = uuid.uuid4().hex
        self.audio = Audio(hello["version"], mic_rate)
        self.has_mcp = hello.get("features", {}).get("mcp", False)
        # Lip-sync: the backend has mouth cues to send and this robot's firmware asked for them.
        self.visemes = visemes and hello.get("features", {}).get("saga_viseme_v1") is True
        self.camera = Camera(f"{vision_url}/{self.session_id}")
        self.tools = set()
        self.discovered = asyncio.Event()  # set once discover() is done, whatever it found
        self.listening = False
        self.speaking = False
        self.turn_busy = lambda: False  # the backend knows about speech detection and unfinished replies
        self.sent_samples = 0
        self._request_id = 0
        self._pending = {}
        self._pcm = bytearray()
        self._cues = deque()  # ordered (pose, first, last) for the audio in _pcm, in samples counted from _at
        self._at = 0  # where _pcm starts on that count
        self._clock = None
        self._started = 0
        self._waited = []
        self._epoch = 0
        self.goodbye = False  # end_conversation was called: hang up once StackChan has said goodbye
        self.active_at = asyncio.get_running_loop().time()

    def note_activity(self):
        """Someone is talking, so the idle countdown starts over."""
        self.active_at = asyncio.get_running_loop().time()

    async def hang_up_when_quiet(self):
        """Close the session after the goodbye, or once nobody has spoken for IDLE seconds."""
        loop = asyncio.get_running_loop()
        while True:
            while (self.speaking or (self.goodbye and self.turn_busy())
                   or loop.time() - self.active_at < (GOODBYE if self.goodbye else IDLE)):
                await asyncio.sleep(0.5)
            if not self.goodbye or HEAD not in self.tools:
                break
            quiet_since = self.active_at
            try:
                await self.read(HEAD, yaw=0, pitch=0)
            except Exception as exc:  # A failed or missing servo reply must still allow sleep.
                logging.warning("Could not center the head after goodbye: %r", exc)
            if not self.speaking and not self.turn_busy() and self.active_at == quiet_since:
                break
        logging.info("Ending the conversation %s", "after goodbye" if self.goodbye else f"after {IDLE} s of quiet")
        await self.ws.close()

    async def send(self, kind, **fields):
        await self.ws.send_json({"type": kind, "session_id": self.session_id, **fields})

    async def hello(self):
        features = {"features": {"saga_viseme_v1": True}} if self.visemes else {}
        await self.send("hello", transport="websocket", version=self.audio.version,
                        audio_params={"format": "opus", "sample_rate": RATE,
                                      "channels": 1, "frame_duration": FRAME_MS}, **features)

    async def rpc(self, method, params, timeout=5, *, wait_for_reply=True):
        self._request_id += 1
        key = self._request_id
        future = asyncio.get_running_loop().create_future()
        self._pending[key] = future
        try:
            await self.send("mcp", payload={"jsonrpc": "2.0", "id": key, "method": method, "params": params})
            if not wait_for_reply:
                return  # The device event reader can itself be waiting for interruption cleanup.
            reply = await asyncio.wait_for(future, timeout=timeout)
            if "error" in reply:
                raise ValueError(str(reply["error"]))
            return reply["result"]
        finally:
            self._pending.pop(key, None)

    async def discover(self):
        """Learn which MCP tools the firmware offers. Replies arrive through events()."""
        if not self.has_mcp:
            self.discovered.set()
            return self.tools
        try:
            await self.rpc("initialize", {"protocolVersion": "2024-11-05",
                                          "capabilities": {"vision": self.camera.capability},
                                          "clientInfo": {"name": "stackchan", "version": "0.2"}})
            cursor = ""
            while True:
                page = await self.rpc("tools/list", {"cursor": cursor})
                self.tools.update(entry["name"] for entry in page["tools"])
                if not (cursor := page.get("nextCursor")):
                    break
        except (TimeoutError, ValueError, KeyError) as exc:
            logging.warning("Device tool discovery incomplete: %r", exc)
        finally:
            self.discovered.set()
        return self.tools

    async def read(self, tool, **arguments):
        """Call a firmware tool that answers in JSON, such as self.get_device_status, and return its answer."""
        result = await self.rpc("tools/call", {"name": tool, "arguments": arguments})
        if result.get("isError"):
            raise ValueError(f"{tool} reported an error")
        return json.loads(result["content"][0]["text"])

    async def events(self):
        """Yield ("audio", pcm) while the mic is open, ("listen", mode), ("stop", None) and ("abort", None)."""
        async for msg in self.ws:
            if msg.type == WSMsgType.BINARY:
                if self.listening:
                    yield "audio", self.audio.decode(msg.data)
            elif msg.type == WSMsgType.TEXT:
                event = msg.json()
                kind = event.get("type")
                if kind == "mcp":
                    payload = event["payload"]
                    future = self._pending.get(payload.get("id"))
                    if future and not future.done():
                        future.set_result(payload)
                elif kind == "listen" and event.get("state") == "start":
                    self.listening = True
                    self.note_activity()
                    yield "listen", event.get("mode", "auto")
                elif kind == "listen" and event.get("state") == "stop" and self.listening:
                    self.listening = False
                    yield "stop", None
                elif kind == "abort":
                    self.camera.pending = None  # a photo the interrupted turn asked for must not arrive later
                    yield "abort", None
                elif kind == "goodbye":
                    return

    async def start_speaking(self):
        if not self.speaking:
            self.speaking = True
            self.sent_samples = 0
            self._clock = None
            self._waited = []
            self._started = asyncio.get_running_loop().time()
            await self.send("tts", state="start")

    async def play(self, pcm, flush=False, cues=()):
        """Send 24 kHz PCM as Opus frames, paced just ahead of real time. flush pads out and sends the last partial
        frame, as where a reply's audio ends. Speech lasts until stop(), so tool calls can run in its gaps.
        cues are the PCM's mouth poses as (pose, samples) runs; a robot with lip-sync gets them in each frame."""
        epoch = self._epoch
        if self.visemes:
            first = self._at + len(self._pcm) // 2
            for pose, samples in cues:
                self._cues.append((pose, first, first + samples))
                first += samples
        self._pcm.extend(pcm)
        loop = asyncio.get_running_loop()
        while epoch == self._epoch and (len(self._pcm) >= FRAME_BYTES or (flush and self._pcm)):
            frame = bytes(self._pcm[:FRAME_BYTES]).ljust(FRAME_BYTES, b"\0")
            del self._pcm[:FRAME_BYTES]
            # The frame's poses are settled here with its audio, before anything below can wait.
            mouth = None
            if self.visemes:
                mouth = visemes.frame(self._cues, self._at)
                self._at += SAMPLES
                while self._cues and self._cues[0][2] <= self._at:
                    self._cues.popleft()
            await self.start_speaking()
            if self._clock is None:
                await asyncio.sleep(self._started + self.SETTLE - loop.time())
                if epoch != self._epoch:
                    break
                self._clock = loop.time()
            elif (idle := loop.time() - self._clock - self.sent_samples / RATE) > 0:
                self._clock += idle  # the device played everything and went quiet; this frame starts now
                self._waited.append(idle)
            await self.ws.send_bytes(self.audio.encode(frame, mouth))
            self.sent_samples += SAMPLES
            queued = self._clock + self.sent_samples / RATE - loop.time()
            if queued > self.LEAD:
                await asyncio.sleep(queued - self.LEAD)

    def played_samples(self):
        if self._clock is None:
            return 0
        elapsed = asyncio.get_running_loop().time() - self._clock
        return min(self.sent_samples, max(0, int(elapsed * RATE)))

    async def stop(self):
        self._epoch += 1
        self._pcm.clear()
        self._cues.clear()
        if self.speaking:
            self.speaking = False
            self.note_activity()
            if self._waited:
                logging.info("Speech paused %d time(s), %.1fs in all, waiting for the next audio",
                             len(self._waited), sum(self._waited))
            if not self.ws.closed:
                await self.send("tts", state="stop")
