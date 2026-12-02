"""One OpenAI Realtime conversation on one StackChan device socket."""

import asyncio
import base64
import json
import logging
import uuid

from aiohttp import WSMsgType

from .audio import Audio, FRAME_BYTES, FRAME_MS, RATE
from .camera import CAMERA, Camera


MODEL = "gpt-realtime-2.1"
INSTRUCTIONS = (
    "You are StackChan, a small desk robot. Answer naturally and briefly in the "
    "language the user speaks. Use your face to express emotion when appropriate. "
    "When asked to turn your head, use the head tool. Only claim a movement succeeded "
    "after a successful tool result."
)
FACES = ["neutral", "happy", "angry", "sad", "sleepy", "doubtful"]
HEAD = "self.robot.set_head_angles"


def tool(name, description, properties):
    return {"type": "function", "name": name, "description": description,
            "parameters": {"type": "object", "properties": properties,
                           "required": list(properties), "additionalProperties": False}}


FACE_TOOL = tool("show_emotion", "Change the expression on your screen.", {
    "emotion": {"type": "string", "enum": FACES},
})
HEAD_TOOL = tool("look", "Set your head position in degrees. Negative yaw is your left.", {
    "yaw": {"type": "integer", "minimum": -128, "maximum": 128},
    "pitch": {"type": "integer", "minimum": 5, "maximum": 85},
})
SEARCH_TOOL = tool("search_web", "Look up current public facts and return a sourced answer.", {
    "query": {"type": "string", "description": "A standalone question with relevant place and date."},
})
CAMERA_TOOL = tool("take_photo", "Capture one new photo when the user asks to see, identify, read, "
                   "or describe something in front of the robot.", {})
CAMERA_INSTRUCTIONS = (
    "When the user asks what you see, what they are holding, or asks you to inspect a real object, "
    "call take_photo once and answer from the returned image. If asked just to turn or look left or "
    "right, use look alone. Use the previous photo for follow-up questions unless a new view is "
    "requested. If capture fails or the image is unclear, tell the user. Only capture on request."
)
SEARCH_INSTRUCTIONS = (
    "Use search_web before answering questions about current or changing public facts, "
    "such as news, forecasts, scores, release versions or prices, and when asked to look something up. "
    "Ask for a location if needed. For ordinary conversation or stable facts, answer directly. "
    "After searching, briefly answer in the user's language and name the source aloud. "
    "If the lookup fails, say you could not verify that fact. Do not guess or automatically retry."
)


class Conversation:
    def __init__(self, device, hello, vision_base_url):
        self.device = device
        self.session_id = uuid.uuid4().hex
        self.audio = Audio(hello["version"])
        self.has_mcp = hello.get("features", {}).get("mcp", False)
        self.camera = Camera(f"{vision_base_url}/{self.session_id}")
        self.device_tools = set()
        self.photo_taken = False
        self.request_id = 0
        self.pending = {}
        self.pcm = bytearray()
        self.response_id = None
        self.cancelled_id = None
        self.item_id = None
        self.sent_samples = 0
        self.speaking = False
        self.mic_started = False

    async def send(self, kind, **fields):
        await self.device.send_json({"type": kind, "session_id": self.session_id, **fields})

    async def hello(self):
        await self.send("hello", transport="websocket", version=self.audio.version,
                        audio_params={"format": "opus", "sample_rate": RATE,
                                      "channels": 1, "frame_duration": FRAME_MS})

    async def rpc(self, method, params, timeout=5):
        self.request_id += 1
        key = self.request_id
        future = asyncio.get_running_loop().create_future()
        self.pending[key] = future
        try:
            await self.send("mcp", payload={"jsonrpc": "2.0", "id": key,
                                            "method": method, "params": params})
            reply = await asyncio.wait_for(future, timeout=timeout)
            if "error" in reply:
                raise ValueError(str(reply["error"]))
            return reply["result"]
        finally:
            self.pending.pop(key, None)

    async def discover_tools(self):
        await self.rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {"vision": self.camera.capability},
                                      "clientInfo": {"name": "stackchan", "version": "0.1"}})
        cursor = ""
        while True:
            page = await self.rpc("tools/list", {"cursor": cursor})
            self.device_tools.update(entry["name"] for entry in page["tools"])
            cursor = page.get("nextCursor")
            if not cursor:
                return

    async def configure(self, instructions):
        pcm = {"type": "audio/pcm", "rate": RATE}
        await self.api.send_json({"type": "session.update", "session": {
            "type": "realtime", "output_modalities": ["audio"],
            "instructions": "\n\n".join((instructions, SEARCH_INSTRUCTIONS, CAMERA_INSTRUCTIONS)),
            "tools": [FACE_TOOL, SEARCH_TOOL],
            "audio": {"input": {"format": pcm, "turn_detection": {
                "type": "server_vad", "silence_duration_ms": 550,
                "interrupt_response": False}},
                "output": {"format": pcm, "voice": "marin"}},
        }})

    async def enable_device_tools(self):
        if self.has_mcp:
            try:
                await self.discover_tools()
            except (TimeoutError, ValueError, KeyError) as exc:
                logging.warning("Device tool discovery incomplete: %r", exc)
            tools = [FACE_TOOL, SEARCH_TOOL]
            if HEAD in self.device_tools:
                tools.append(HEAD_TOOL)
            if CAMERA in self.device_tools:
                tools.append(CAMERA_TOOL)
                logging.info("Device camera available for visual questions")
            await self.api.send_json({"type": "session.update", "session": {"type": "realtime", "tools": tools}})

    async def execute(self, name, arguments):
        try:
            args = json.loads(arguments)
            if name == "search_web":
                return await self.search_web(args["query"])
            if name == "show_emotion" and args["emotion"] in FACES:
                await self.send("llm", emotion=args["emotion"])
                return {"sent": args["emotion"]}
            if name == "take_photo" and CAMERA in self.device_tools:
                if self.photo_taken:
                    return {"error": "A capture was already requested for this turn. Use the previous result."}
                self.photo_taken = True
                jpeg = await self.camera.take_photo(self.rpc)
                if self.response_id == self.cancelled_id:
                    return {"error": "Camera request interrupted"}
                url = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")
                await self.api.send_json({"type": "conversation.item.create", "item": {
                    "type": "message", "role": "user", "content": [{"type": "input_image", "image_url": url}]}})
                logging.info("Forwarded requested camera photo to Realtime")
                return {"success": True, "message": "Answer the user's visual question from the attached photo."}
            if name == "look" and HEAD in self.device_tools:
                yaw, pitch = args["yaw"], args["pitch"]
                if (type(yaw) is int and -128 <= yaw <= 128 and
                        type(pitch) is int and 5 <= pitch <= 85):
                    return await self.rpc("tools/call", {"name": HEAD, "arguments": {
                        "yaw": yaw, "pitch": pitch, "speed": 150}})
            return {"error": "Unavailable action or out-of-range arguments"}
        except TimeoutError:
            return {"error": "Device did not acknowledge the requested action in time"}
        except (KeyError, ValueError, TypeError) as exc:
            return {"error": str(exc)}

    async def stop_playback(self):
        self.pcm.clear()
        if self.speaking:
            self.speaking = False
            await self.send("tts", state="stop")

    async def interrupt(self):
        if not self.response_id or self.cancelled_id == self.response_id:
            return
        self.cancelled_id = self.response_id
        self.camera.pending = None
        await self.api.send_json({"type": "response.cancel", "response_id": self.response_id})
        if self.item_id:
            await self.api.send_json({"type": "conversation.item.truncate", "item_id": self.item_id,
                                      "content_index": 0, "audio_end_ms": self.sent_samples * 1000 // RATE})
        await self.stop_playback()

    async def read_device(self):
        async for msg in self.device:
            if msg.type == WSMsgType.BINARY:
                if self.mic_started:
                    pcm = self.audio.decode(msg.data)
                    await self.api.send_json({"type": "input_audio_buffer.append",
                                              "audio": base64.b64encode(pcm).decode()})
            elif msg.type == WSMsgType.TEXT:
                event = msg.json()
                kind = event["type"]
                if kind == "mcp":
                    payload = event["payload"]
                    future = self.pending.get(payload.get("id"))
                    if future and not future.done():
                        future.set_result(payload)
                elif kind == "abort":
                    await self.interrupt()
                elif kind == "listen" and event["state"] == "start":
                    self.mic_started = True
                elif kind == "listen" and event["state"] == "stop" and self.mic_started:
                    self.mic_started = False
                    # A push-to-talk release can cut off the silence needed by server VAD.
                    await self.api.send_json({"type": "input_audio_buffer.append",
                                              "audio": base64.b64encode(bytes(RATE * 2 * 7 // 10)).decode()})
                elif kind == "goodbye":
                    return

    async def play(self, delta, item_id, final=False):
        self.pcm.extend(delta)
        while len(self.pcm) >= FRAME_BYTES or (final and self.pcm):
            if self.cancelled_id == self.response_id:
                return
            if not self.speaking:
                await self.send("tts", state="start")
                self.speaking = True
            if self.item_id != item_id:
                self.item_id = item_id
                self.sent_samples = 0
            frame = bytes(self.pcm[:FRAME_BYTES])
            del self.pcm[:FRAME_BYTES]
            await self.device.send_bytes(self.audio.encode(frame.ljust(FRAME_BYTES, b"\0")))
            self.sent_samples += len(frame) // 2
            await asyncio.sleep(FRAME_MS / 1000)
        if final:
            await self.stop_playback()

    async def read_api(self):
        async for msg in self.api:
            if msg.type != WSMsgType.TEXT:
                continue
            event = msg.json()
            kind = event["type"]
            if kind == "input_audio_buffer.committed":
                self.photo_taken = False
            elif kind == "response.created":
                self.response_id = event["response"]["id"]
                self.item_id = None
            elif kind == "response.output_audio.delta" and event["response_id"] != self.cancelled_id:
                await self.play(base64.b64decode(event["delta"]), event["item_id"])
            elif kind == "response.output_audio.done" and event["response_id"] != self.cancelled_id:
                await self.play(b"", event["item_id"], final=True)
            elif kind == "response.done":
                response = event["response"]
                calls = [item for item in response["output"] if item["type"] == "function_call"]
                if response["status"] == "completed" and calls and response["id"] != self.cancelled_id:
                    for call in calls:
                        if response["id"] == self.cancelled_id:
                            result = {"error": "Request interrupted"}
                        else:
                            result = await self.execute(call["name"], call["arguments"])
                        await self.api.send_json({"type": "conversation.item.create", "item": {
                            "type": "function_call_output", "call_id": call["call_id"],
                            "output": json.dumps(result)}})
                    if response["id"] != self.cancelled_id:
                        await self.api.send_json({"type": "response.create"})
                elif response["status"] == "failed":
                    raise RuntimeError(f"Response failed: {response.get('status_details')}")
                self.response_id = None
                await self.stop_playback()
            elif kind == "error":
                error = event["error"]
                if error.get("code") != "response_cancel_not_active":
                    raise RuntimeError(f"Realtime API: {error.get('message')}")

    async def run(self, api, instructions, search_web):
        self.api = api
        self.search_web = search_web
        await self.configure(instructions)
        readers = [asyncio.create_task(self.read_device()), asyncio.create_task(self.read_api())]
        config = asyncio.create_task(self.enable_device_tools())
        tasks = [*readers, config]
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
