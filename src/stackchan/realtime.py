"""OpenAI Realtime backend: device audio streams straight to gpt-realtime over a WebSocket."""

import asyncio
import base64
import json
import logging
from functools import partial

from aiohttp import ClientSession, ClientTimeout, WSMsgType

from .audio import RATE
from .search import web_search
from .tools import Toolbox


MODEL = "gpt-realtime-2.1"
PUSH_TO_TALK_TAIL = bytes(RATE * 2 * 7 // 10)  # silence so server VAD can close a cut-off turn


def b64(data):
    return base64.b64encode(data).decode("ascii")


class Realtime:
    name = "OpenAI Realtime"
    mic_rate = RATE

    def __init__(self, key, model=MODEL, instructions="", api_url="wss://api.openai.com/v1/realtime",
                 responses_url="https://api.openai.com/v1/responses"):
        self.key, self.model, self.instructions = key, model, instructions
        self.api_url, self.responses_url = api_url, responses_url

    async def start(self):
        pass

    async def stop(self):
        pass

    async def session(self, device):
        async with ClientSession(timeout=ClientTimeout(total=None, sock_connect=15)) as client:
            async with client.ws_connect(self.api_url, params={"model": self.model},
                                         headers={"Authorization": f"Bearer {self.key}"}) as api:
                logging.info("Device connected to %s", self.model)
                search = partial(web_search, client, self.responses_url, self.key)
                await Conversation(device, api, Toolbox(device, search)).run(self.instructions)


class Conversation:
    def __init__(self, device, api, toolbox):
        self.device, self.api, self.toolbox = device, api, toolbox
        self.response_id = None
        self.cancelled_id = None
        self.item_id = None
        self.item_start = 0

    async def configure(self, instructions):
        pcm = {"type": "audio/pcm", "rate": RATE}
        await self.api.send_json({"type": "session.update", "session": {
            "type": "realtime", "output_modalities": ["audio"],
            "instructions": self.toolbox.instructions(instructions),
            "tools": self.tools(),
            "audio": {"input": {"format": pcm, "turn_detection": {
                "type": "server_vad", "silence_duration_ms": 550, "interrupt_response": False}},
                "output": {"format": pcm, "voice": "marin"}},
        }})

    def tools(self):
        return [{"type": "function", **tool} for tool in self.toolbox.specs()]

    async def enable_device_tools(self):
        if self.device.has_mcp:
            await self.device.discover()
            await self.api.send_json({"type": "session.update",
                                      "session": {"type": "realtime", "tools": self.tools()}})

    async def interrupt(self):
        if not self.response_id or self.cancelled_id == self.response_id:
            return
        self.cancelled_id = self.response_id
        self.device.camera.pending = None
        await self.api.send_json({"type": "response.cancel", "response_id": self.response_id})
        if self.item_id:
            played = max(0, self.device.played_samples() - self.item_start)
            await self.api.send_json({"type": "conversation.item.truncate", "item_id": self.item_id,
                                      "content_index": 0, "audio_end_ms": played * 1000 // RATE})
        await self.device.stop()

    async def read_device(self):
        async for kind, data in self.device.events():
            if kind == "audio":
                await self.api.send_json({"type": "input_audio_buffer.append", "audio": b64(data)})
            elif kind == "stop":
                await self.api.send_json({"type": "input_audio_buffer.append", "audio": b64(PUSH_TO_TALK_TAIL)})
            elif kind == "abort":
                await self.interrupt()

    async def play(self, event, final=False):
        if event["response_id"] == self.cancelled_id:
            return
        if self.item_id != event["item_id"]:
            self.item_id = event["item_id"]
            self.item_start = self.device.sent_samples if self.device.speaking else 0
        await self.device.play(base64.b64decode(event.get("delta", "")), final=final)

    async def call_tools(self, response):
        for call in (item for item in response["output"] if item["type"] == "function_call"):
            result, jpeg = {"error": "Request interrupted"}, None
            if response["id"] != self.cancelled_id:
                result, jpeg = await self.toolbox.call(call["name"], call["arguments"])
            if jpeg is not None:
                if response["id"] == self.cancelled_id:
                    result = {"error": "Camera request interrupted"}
                else:
                    await self.api.send_json({"type": "conversation.item.create", "item": {
                        "type": "message", "role": "user", "content": [
                            {"type": "input_image", "image_url": "data:image/jpeg;base64," + b64(jpeg)}]}})
                    logging.info("Forwarded requested camera photo to Realtime")
            await self.api.send_json({"type": "conversation.item.create", "item": {
                "type": "function_call_output", "call_id": call["call_id"], "output": json.dumps(result)}})
        if response["id"] != self.cancelled_id:
            await self.api.send_json({"type": "response.create"})

    async def read_api(self):
        async for msg in self.api:
            if msg.type != WSMsgType.TEXT:
                continue
            event = msg.json()
            kind = event["type"]
            if kind == "input_audio_buffer.committed":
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
                if (response["status"] == "completed" and response["id"] != self.cancelled_id
                        and any(item["type"] == "function_call" for item in response["output"])):
                    await self.call_tools(response)
                self.response_id = None
                await self.device.stop()
            elif kind == "error":
                error = event["error"]
                if error.get("code") != "response_cancel_not_active":
                    raise RuntimeError(f"Realtime API: {error.get('message')}")

    async def run(self, instructions):
        await self.configure(instructions)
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
