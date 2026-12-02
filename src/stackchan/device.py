"""One XiaoZhi device session: messaging, MCP calls, microphone events, and paced playback."""

import asyncio
import logging
import uuid

from aiohttp import WSMsgType

from .audio import Audio, FRAME_BYTES, FRAME_MS, RATE, SAMPLES
from .camera import Camera


LEAD = 0.24  # seconds of audio to keep queued on the device so scheduler jitter never starves it


class Device:
    def __init__(self, ws, hello, vision_url, mic_rate=RATE, device_id=None):
        self.ws = ws
        self.id = device_id or "stackchan"  # XiaoZhi firmware sends its MAC address as Device-Id
        self.session_id = uuid.uuid4().hex
        self.audio = Audio(hello["version"], mic_rate)
        self.has_mcp = hello.get("features", {}).get("mcp", False)
        self.camera = Camera(f"{vision_url}/{self.session_id}")
        self.tools = set()
        self.listening = False
        self.speaking = False
        self.sent_samples = 0
        self._request_id = 0
        self._pending = {}
        self._pcm = bytearray()
        self._clock = None
        self._epoch = 0

    async def send(self, kind, **fields):
        await self.ws.send_json({"type": kind, "session_id": self.session_id, **fields})

    async def hello(self):
        await self.send("hello", transport="websocket", version=self.audio.version,
                        audio_params={"format": "opus", "sample_rate": RATE,
                                      "channels": 1, "frame_duration": FRAME_MS})

    async def rpc(self, method, params, timeout=5):
        self._request_id += 1
        key = self._request_id
        future = asyncio.get_running_loop().create_future()
        self._pending[key] = future
        try:
            await self.send("mcp", payload={"jsonrpc": "2.0", "id": key, "method": method, "params": params})
            reply = await asyncio.wait_for(future, timeout=timeout)
            if "error" in reply:
                raise ValueError(str(reply["error"]))
            return reply["result"]
        finally:
            self._pending.pop(key, None)

    async def discover(self):
        """Learn which MCP tools the firmware offers. Replies arrive through events()."""
        if not self.has_mcp:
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
        return self.tools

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
                    yield "listen", event.get("mode", "auto")
                elif kind == "listen" and event.get("state") == "stop" and self.listening:
                    self.listening = False
                    yield "stop", None
                elif kind == "abort":
                    yield "abort", None
                elif kind == "goodbye":
                    return

    async def start_speaking(self):
        if not self.speaking:
            self.speaking = True
            self.sent_samples = 0
            self._clock = None
            await self.send("tts", state="start")

    async def play(self, pcm, final=False):
        """Send 24 kHz PCM as Opus frames, paced just ahead of real time. stop() ends it early."""
        epoch = self._epoch
        self._pcm.extend(pcm)
        loop = asyncio.get_running_loop()
        while epoch == self._epoch and (len(self._pcm) >= FRAME_BYTES or (final and self._pcm)):
            frame = bytes(self._pcm[:FRAME_BYTES]).ljust(FRAME_BYTES, b"\0")
            del self._pcm[:FRAME_BYTES]
            await self.start_speaking()
            if epoch != self._epoch:
                break
            await self.ws.send_bytes(self.audio.encode(frame))
            if self._clock is None:
                self._clock = loop.time()
            self.sent_samples += SAMPLES
            queued = self._clock + self.sent_samples / RATE - loop.time()
            if queued < 0:
                self._clock -= queued  # the device ran dry; restart the schedule from now
            elif queued > LEAD:
                await asyncio.sleep(queued - LEAD)
        if final and epoch == self._epoch:
            await self.stop()

    def played_samples(self):
        if self._clock is None:
            return 0
        elapsed = asyncio.get_running_loop().time() - self._clock
        return min(self.sent_samples, max(0, int(elapsed * RATE)))

    async def stop(self):
        self._epoch += 1
        self._pcm.clear()
        if self.speaking:
            self.speaking = False
            if not self.ws.closed:
                await self.send("tts", state="stop")
