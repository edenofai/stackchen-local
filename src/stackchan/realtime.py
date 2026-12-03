"""OpenAI Realtime backend: device audio streams straight to gpt-realtime over a WebSocket."""

import asyncio
import base64
import json
import logging
from functools import partial

from aiohttp import ClientSession, ClientTimeout, WSMsgType

from . import search
from .audio import RATE
from .settings import settings
from .status import row
from .tools import Toolbox


REALTIME = settings.realtime
MODEL = REALTIME.model
URL = "wss://api.openai.com/v1/realtime"
SILENCE_MS = 550  # silence that ends the user's turn, measured by OpenAI's server VAD


def b64(data):
    return base64.b64encode(data).decode("ascii")


PUSH_TO_TALK_TAIL = b64(bytes(RATE * 2 * 700 // 1000))  # 0.7 s of silence, so server VAD closes a cut-off turn


class Realtime:
    mic_rate = RATE

    def __init__(self, key, model, prompts, api_url=URL, responses_url=search.URL):
        self.key, self.model, self.prompts = key, model, prompts
        self.api_url, self.responses_url = api_url, responses_url

    async def start(self):
        pass

    async def stop(self):
        pass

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
                lookup = partial(search.web_search, client, self.responses_url, self.key, self.prompts)
                await Conversation(device, api, Toolbox(device, self.prompts, lookup)).run()


class Conversation:
    def __init__(self, device, api, toolbox):
        self.device, self.api, self.toolbox = device, api, toolbox
        self.response_id = None
        self.cancelled_id = None
        self.item_id = None

    async def configure(self):
        pcm = {"type": "audio/pcm", "rate": RATE}
        await self.api.send_json({"type": "session.update", "session": {
            "type": "realtime", "output_modalities": ["audio"],
            "instructions": self.toolbox.instructions(),
            "tools": self.tools(),
            "audio": {"input": {"format": pcm, "turn_detection": {
                "type": "server_vad", "silence_duration_ms": SILENCE_MS, "interrupt_response": False}},
                "output": {"format": pcm, "voice": REALTIME.voice}},
        }})

    def tools(self):
        return [{"type": "function", **tool} for tool in self.toolbox.specs()]

    async def enable_device_tools(self):
        if await self.device.discover():
            await self.api.send_json({"type": "session.update",
                                      "session": {"type": "realtime", "tools": self.tools()}})

    async def interrupt(self):
        if not self.response_id or self.cancelled_id == self.response_id:
            return
        self.cancelled_id = self.response_id
        await self.api.send_json({"type": "response.cancel", "response_id": self.response_id})
        if self.item_id:
            # Each audio item ends with device.stop(), so the device's playback clock starts with this item.
            await self.api.send_json({"type": "conversation.item.truncate", "item_id": self.item_id, "content_index": 0,
                                      "audio_end_ms": self.device.played_samples() * 1000 // RATE})
        await self.device.stop()

    async def read_device(self):
        async for kind, data in self.device.events():
            if kind == "audio":
                await self.api.send_json({"type": "input_audio_buffer.append", "audio": b64(data)})
            elif kind == "stop":
                await self.api.send_json({"type": "input_audio_buffer.append", "audio": PUSH_TO_TALK_TAIL})
            elif kind == "abort":
                await self.interrupt()

    async def play(self, event, final=False):
        if event["response_id"] == self.cancelled_id:
            return
        self.item_id = event["item_id"]
        await self.device.play(base64.b64decode(event.get("delta", "")), final=final)

    async def call_tools(self, response_id, calls):
        for call in calls:
            result, image = {"error": "Request interrupted"}, None
            if response_id != self.cancelled_id:
                result, image = await self.toolbox.call(call["name"], call["arguments"])
            if image and response_id == self.cancelled_id:  # the user aborted while the photo was being taken
                result = {"error": "Camera request interrupted"}
            elif image:
                await self.api.send_json({"type": "conversation.item.create", "item": {
                    "type": "message", "role": "user", "content": [{"type": "input_image", "image_url": image}]}})
                logging.info("Forwarded requested camera photo to Realtime")
            await self.api.send_json({"type": "conversation.item.create", "item": {
                "type": "function_call_output", "call_id": call["call_id"],
                "output": json.dumps(result, ensure_ascii=False)}})
        if response_id != self.cancelled_id:
            await self.api.send_json({"type": "response.create"})

    async def read_api(self):
        async for msg in self.api:
            if msg.type != WSMsgType.TEXT:
                continue
            event = msg.json()
            kind = event["type"]
            if kind == "input_audio_buffer.speech_started":
                self.device.note_activity()
            elif kind == "input_audio_buffer.committed":
                self.device.note_activity()
                self.toolbox.photo_taken = False
            elif kind == "response.created":
                self.response_id = event["response"]["id"]
                self.item_id = None
            elif kind == "response.output_audio.delta":
                await self.play(event)
            elif kind == "response.output_audio.done":
                await self.play(event, final=True)
            elif kind == "response.done":
                response = event["response"]
                if response["status"] == "failed":
                    raise RuntimeError(f"Response failed: {response.get('status_details')}")
                calls = [item for item in response["output"] if item["type"] == "function_call"]
                if calls and response["status"] == "completed" and response["id"] != self.cancelled_id:
                    await self.call_tools(response["id"], calls)
                self.response_id = None
                await self.device.stop()
            elif kind == "error":
                error = event["error"]
                if error.get("code") != "response_cancel_not_active":
                    raise RuntimeError(f"Realtime API: {error.get('message')}")

    async def run(self):
        await self.configure()
        readers = [asyncio.create_task(self.read_device()), asyncio.create_task(self.read_api())]
        tasks = [*readers, asyncio.create_task(self.enable_device_tools())]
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
