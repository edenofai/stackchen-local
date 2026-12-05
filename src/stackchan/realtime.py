"""OpenAI Realtime backend: device audio streams straight to gpt-realtime over a WebSocket."""

import asyncio
import base64
import json
import logging
from functools import partial

from aiohttp import ClientSession, ClientTimeout, WSMsgType

from . import search
from .audio import RATE
from .battery import NUMBERS, correct_reading
from .settings import settings
from .status import row
from .tools import Toolbox


REALTIME = settings.realtime
MODEL = REALTIME.model
URL = "wss://api.openai.com/v1/realtime"
SILENCE_MS = 850  # silence that ends the user's turn, measured by OpenAI's server VAD


def b64(data):
    return base64.b64encode(data).decode("ascii")


PUSH_TO_TALK_TAIL = b64(bytes(RATE * 2 * (SILENCE_MS + 150) // 1000))  # silence past SILENCE_MS for cut-off turns


async def recorded_line(api):
    pcm, transcript = bytearray(), ""
    async for msg in api:
        if msg.type != WSMsgType.TEXT:
            break
        event = msg.json()
        if event["type"] == "response.output_audio.delta":
            pcm.extend(base64.b64decode(event["delta"]))
        elif event["type"] == "response.output_audio_transcript.done":
            transcript = event["transcript"]
        elif event["type"] == "response.done":
            if event["response"]["status"] == "completed" and pcm:
                return transcript, bytes(pcm)
            break
        elif event["type"] == "error":
            break
    raise RuntimeError("Realtime did not finish the battery reminder")


class Realtime:
    mic_rate = RATE
    visemes = False  # the API sends audio without phonemes, so the robot moves its mouth on its own

    def __init__(self, key, model, prompts, api_url=URL, responses_url=search.URL):
        self.key, self.model, self.prompts = key, model, prompts
        self.api_url, self.responses_url = api_url, responses_url

    async def start(self):
        pass

    async def stop(self):
        pass

    async def battery_speech(self, instructions, facts, level):
        # A desk reminder can arrive without an open conversation. Use the configured Realtime voice.
        async with ClientSession() as client:
            async with client.ws_connect(self.api_url, params={"model": self.model},
                                         headers={"Authorization": f"Bearer {self.key}"}) as api:
                request = {"type": "response.create", "response": {
                    "conversation": "none", "output_modalities": ["audio"], "instructions": instructions + (
                        f"\nRecord both parts. First say exactly '{NUMBERS[level]} percent.' Then deliver the joke."),
                    "input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": facts}]}],
                    "audio": {"output": {"voice": REALTIME.voice, "format": {"type": "audio/pcm", "rate": RATE}}},
                }}
                for _ in range(2):
                    await api.send_json(request)
                    line, pcm = await recorded_line(api)
                    if correct_reading(level, line):
                        return line, pcm
        raise ValueError("Realtime spoke the wrong battery percentage")

    async def describe(self):
        """The rows Home shows about this backend."""
        return [row("Mode", "OpenAI Realtime"), row("Model", self.model), row("Voice", REALTIME.voice),
                row("Web search", "OpenAI", f"Looked up by {search.MODEL}")]

    async def session(self, device):
        async with ClientSession(timeout=ClientTimeout(total=None, sock_connect=15)) as client:
            async with client.ws_connect(self.api_url, params={"model": self.model},
                                         headers={"Authorization": f"Bearer {self.key}"}) as api:
                logging.info("Device connected to %s", self.model)
                self.prompts.reload()  # prompts edited since the last conversation apply from this one
                lookup = partial(search.web_search, client, self.responses_url, self.key)
                await Conversation(device, api, Toolbox(device, self.prompts, lookup)).run()


class Conversation:
    def __init__(self, device, api, toolbox):
        self.device, self.api, self.toolbox = device, api, toolbox
        self.response_id = None
        self.user_speaking = False
        self.reply_pending = False
        self.reply_in_flight = False
        device.turn_busy = lambda: (self.user_speaking or self.reply_pending or self.reply_in_flight
                                    or self.item_id is not None or not self.audio.empty())
        self.interrupted = False  # applies to the one requested response, including before its ID arrives
        # Reply audio, played by its own task so that the API is read, and calls run, while StackChan talks.
        # Entries are (item_id, pcm, end), and an item_id of None ends the speech.
        self.audio = asyncio.Queue()
        self.item_id = None  # the audio item playing
        self.item_start = 0  # samples of this speech sent before that item
        self.calls = []  # the tasks running a response's tool calls, for an abort to cancel

    async def configure(self):
        pcm = {"type": "audio/pcm", "rate": RATE}
        await self.api.send_json({"type": "session.update", "session": {
            "type": "realtime", "output_modalities": ["audio"],
            "instructions": self.toolbox.instructions(),
            "tools": self.tools(),
            "audio": {"input": {"format": pcm, "turn_detection": {
                "type": "server_vad", "silence_duration_ms": SILENCE_MS, "interrupt_response": False,
                "create_response": False}},
                "output": {"format": pcm, "voice": REALTIME.voice}},
        }})

    def tools(self):
        return [{"type": "function", **tool} for tool in self.toolbox.specs()]

    async def enable_device_tools(self):
        if await self.device.discover():
            await self.api.send_json({"type": "session.update",
                                      "session": {"type": "realtime", "tools": self.tools()}})

    async def interrupt(self):
        cancel_id = self.response_id if not self.interrupted else None
        self.interrupted = self.reply_in_flight
        for task in self.calls:
            task.cancel()
        # Generation can finish well before paced playback. Drop everything still waiting to be spoken.
        while not self.audio.empty():
            self.audio.get_nowait()
        item_id, self.item_id = self.item_id, None
        heard = max(0, self.device.played_samples() - self.item_start) if item_id and self.device.speaking else 0
        await self.device.stop()
        if cancel_id:
            await self.api.send_json({"type": "response.cancel", "response_id": cancel_id})
        if item_id:
            await self.api.send_json({"type": "conversation.item.truncate", "item_id": item_id, "content_index": 0,
                                      "audio_end_ms": heard * 1000 // RATE})

    async def read_device(self):
        async for kind, data in self.device.events():
            if kind == "audio":
                await self.api.send_json({"type": "input_audio_buffer.append", "audio": b64(data)})
            elif kind == "stop":
                await self.api.send_json({"type": "input_audio_buffer.append", "audio": PUSH_TO_TALK_TAIL})
            elif kind == "abort":
                await self.interrupt()

    async def play(self):
        """Play reply audio in order. StackChan keeps speaking through a reply's calls into the reply to them."""
        while True:
            item_id, pcm, end = await self.audio.get()
            if item_id is None:
                self.item_id = None
                await self.device.stop()
                continue
            if item_id != self.item_id:  # a new item: the answer to a lookup clears its face
                self.item_id = item_id
                self.item_start = self.device.sent_samples if self.device.speaking else 0
                await self.toolbox.speaking()
                if self.item_id != item_id:  # interrupted while sending the expression
                    continue
            await self.device.play(pcm, flush=end)
            if end:
                self.item_id = None  # all sent, so there is nothing left to truncate

    async def call_tools(self, calls):
        """Run a response's calls together and send their results in order.

        Return whether the results need a reply. Movements and the photo take turns, in order, in the Toolbox,
        and an abort cancels the calls still running."""
        self.calls = [asyncio.create_task(self.toolbox.call(call["name"], call["arguments"])) for call in calls]
        await asyncio.gather(*self.calls, return_exceptions=True)  # each task's outcome is read below
        for call, task in zip(calls, self.calls):
            result, image = ({"error": "Interrupted by the user"}, None) if task.cancelled() else task.result()
            if image and self.interrupted:  # the user aborted once the photo was taken
                result = {"error": "Interrupted by the user"}
            elif image:
                await self.api.send_json({"type": "conversation.item.create", "item": {
                    "type": "message", "role": "user", "content": [{"type": "input_image", "image_url": image}]}})
                logging.info("Forwarded requested camera photo to Realtime")
            await self.api.send_json({"type": "conversation.item.create", "item": {
                "type": "function_call_output", "call_id": call["call_id"],
                "output": json.dumps(result, ensure_ascii=False)}})
        self.calls.clear()
        return not self.interrupted

    async def reply_if_ready(self):
        # A committed turn can arrive while the previous response is still finishing.
        if self.reply_pending and not self.user_speaking and not self.reply_in_flight:
            self.reply_pending = False
            self.reply_in_flight = True
            await self.api.send_json({"type": "response.create"})

    async def read_api(self):
        async for msg in self.api:
            if msg.type != WSMsgType.TEXT:
                continue
            event = msg.json()
            kind = event["type"]
            if kind == "input_audio_buffer.speech_started":
                self.user_speaking = True
                self.device.note_activity()
            elif kind == "input_audio_buffer.committed":
                self.user_speaking = False
                self.reply_pending = True
                self.device.note_activity()
                self.toolbox.photo_taken = False
                await self.reply_if_ready()
            elif kind == "response.created":
                self.response_id = event["response"]["id"]
                self.reply_in_flight = True
                if self.interrupted:
                    await self.api.send_json({"type": "response.cancel", "response_id": self.response_id})
            elif kind in ("response.output_audio.delta", "response.output_audio.done"):
                if not self.interrupted and event["response_id"] == self.response_id:
                    self.audio.put_nowait((event["item_id"], base64.b64decode(event.get("delta", "")),
                                           kind.endswith(".done")))
            elif kind == "response.done":
                response = event["response"]
                if response["id"] != self.response_id:
                    continue
                if response["status"] == "failed":
                    raise RuntimeError(f"Response failed: {response.get('status_details')}")
                calls = [item for item in response["output"] if item["type"] == "function_call"]
                followup = False
                if calls and response["status"] == "completed" and not self.interrupted:
                    followup = await self.call_tools(calls)
                self.response_id = None
                self.reply_in_flight = False
                if followup:
                    self.reply_pending = True
                elif not self.interrupted:
                    self.audio.put_nowait((None, b"", False))
                self.interrupted = False
                await self.reply_if_ready()
            elif kind == "error":
                error = event["error"]
                if error.get("code") != "response_cancel_not_active":
                    raise RuntimeError(f"Realtime API: {error.get('message')}")

    async def run(self):
        await self.configure()
        readers = [asyncio.create_task(self.read_device()), asyncio.create_task(self.read_api())]
        tasks = [*readers, asyncio.create_task(self.play()), asyncio.create_task(self.enable_device_tools())]
        try:
            active = set(tasks)
            while active:
                done, active = await asyncio.wait(active, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
                if done.intersection(readers):
                    break
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
