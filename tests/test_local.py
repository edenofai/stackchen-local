import asyncio
import base64
import itertools
import json
import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiohttp import FormData, WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer
from yarl import URL
import opuslib_next as opus

from stackchan import agent, lmstudio, tools, visemes
from stackchan.audio import FRAME_BYTES, RATE, SAMPLES
from stackchan.camera import CAMERA
from stackchan.local import Local
from stackchan.sentences import Sentences
from stackchan.server import make_app
from stackchan.settings import settings
from stackchan.speech import kokoro_voice
from stackchan.tools import HEAD, NATIVE_GESTURES
from stackchan.vad import Endpointer, FRAME_BYTES as VAD_FRAME
from support import make_prompts


class FakeSpeech:
    """Stands in for Qwen3-ASR and Kokoro so the pipeline runs without models."""

    def __init__(self):
        self.transcripts, self.heard, self.spoken = [], [], []
        self.ready = {}
        self.cues = [(visemes.REST, SAMPLES * 2)]  # the mouth poses of each sentence's two frames

    async def load(self):
        pass

    async def transcribe(self, pcm):
        self.heard.append(len(pcm))
        return self.transcripts.pop(0), "english"

    async def synthesize(self, text, language, *, mouth_cues=True):
        self.spoken.append((text, language))
        return bytes(FRAME_BYTES * 2), self.cues if mouth_cues else []


def sse(*deltas, finish="stop"):
    """One OpenAI-style streamed completion."""
    chunks = [{"id": "chatcmpl-1", "object": "chat.completion.chunk", "created": 0, "model": "test-model",
               "choices": [{"index": 0, "delta": delta, "finish_reason": None}]} for delta in deltas]
    chunks[-1]["choices"][0]["finish_reason"] = finish
    return chunks


def call(name, arguments, index=0):
    return {"tool_calls": [{"index": index, "id": f"call-{name}", "type": "function",
                            "function": {"name": name, "arguments": json.dumps(arguments)}}]}


class LocalTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(mock.patch.object(settings.speech, "show_speech_bubble", False))
        self.enterContext(mock.patch.dict(os.environ))
        os.environ.pop("TAVILY_API_KEY", None)
        self.memory = Path(self.enterContext(tempfile.TemporaryDirectory())) / "memory.sqlite"
        self.requests, self.replies, self.rpcs = [], [], []

        async def models(request):
            return web.json_response({"data": [
                {"id": "lmstudio/test-model-mlx", "type": "llm", "state": "loaded", "capabilities": ["tool_use"]},
                {"id": "text-embedding-test", "type": "embeddings", "state": "not-loaded"}]})

        async def completions(request):
            self.requests.append(await request.json())
            reply = self.replies.pop(0)
            if isinstance(reply, int):  # an HTTP error, as when no model is loaded
                return web.json_response({"error": {"message": "No models loaded"}}, status=reply)
            if isinstance(reply, str):
                return web.json_response({"id": "battery", "model": "test-model", "object": "chat.completion",
                                          "created": 1, "choices": [{"index": 0, "finish_reason": "stop",
                                          "message": {"role": "assistant", "content": reply}}]})
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(request)
            for chunk in reply:
                await response.write(f"data: {json.dumps(chunk)}\n\n".encode())
            await response.write(b"data: [DONE]\n\n")
            return response

        server = web.Application()
        server.router.add_get("/api/v0/models", models)
        server.router.add_post("/v1/chat/completions", completions)
        mock_server = TestServer(server)
        await mock_server.start_server()
        self.addAsyncCleanup(mock_server.close)
        self.speech = FakeSpeech()
        self.lmstudio = str(mock_server.make_url("")).rstrip("/")
        self.prompts = make_prompts(self)
        self.backend = Local(self.speech, self.prompts, "test-model", self.lmstudio, self.memory, "low")
        self.client = TestClient(TestServer(make_app("robot-secret", self.backend)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def test_battery_reminder_without_voice_session(self):
        headers = {"Device-Id": "robot-1", "Authorization": "Bearer robot-secret"}
        self.assertEqual((await self.client.get("/xiaozhi/battery/19")).status, 401)
        for level in ("21", "-1", "unknown"):
            self.assertEqual((await self.client.get("/xiaozhi/battery/" + level, headers=headers)).status, 400)
        for robot, level, word, joke, previous in [
            ("robot-1", 20, "twenty", "Aborted.", "(first reminder)"),
            ("robot-1", 19, "nineteen", "First joke.", "(first reminder)"),
            ("robot-1", 10, "ten", "New joke.", "First joke."),
            ("robot-1", 5, "five", "Final joke.", "New joke."),
            ("robot-2", 8, "eight", "Already low.", "(first reminder)"),
            ("robot-2", 0, "zero", "Last call.", "Already low."),
        ]:
            headers["Device-Id"] = robot
            self.replies.append(f"I have <battery_level> battery left. {joke}")
            response = await self.client.get(f"/xiaozhi/battery/{level}", headers=headers)
            self.assertEqual(response.status, 200)
            self.assertEqual(response.content_type, "audio/ogg")
            audio = await response.read()
            self.assertTrue(audio.startswith(b"OggS"))
            self.assertIn(b"OpusHead", audio)
            self.assertEqual(self.speech.spoken[-1], (f"I have {word} percent battery left. {joke}", "english"))
            instructions, facts = (message["content"] for message in self.requests[-1]["messages"])
            self.assertIn("<battery_level>", instructions)
            self.assertIn(str(level), facts)
            self.assertIn(previous, facts)
        async with self.backend.memory.conn.execute("SELECT COUNT(*) FROM robots") as rows:
            self.assertEqual(await rows.fetchone(), (0,))

    async def test_battery_reminder_rejects_malformed_placeholder_before_synthesis(self):
        headers = {"Device-Id": "robot-1", "Authorization": "Bearer robot-secret"}
        for line in (
            "I have twenty percent battery left. Plug me in.",
            "I have <battery_level> battery left. Repeating: <battery_level>.",
            "Nice thumbs! I have <battery_level> battery left.",
            "I have twenty percent or <battery_level> battery left. Plug me in.",
        ):
            with self.subTest(line=line), self.assertLogs(level="ERROR"):
                self.replies.append(line)
                response = await self.client.get("/xiaozhi/battery/5?played=0", headers=headers)
                self.assertEqual(response.status, 503)
                self.assertFalse(self.speech.spoken)
        self.replies.append("I have <battery_level> battery left. Try that charger.")
        response = await self.client.get("/xiaozhi/battery/5?played=0", headers=headers)
        self.assertEqual(response.status, 200)
        self.assertEqual(self.speech.spoken, [("I have five percent battery left. Try that charger.", "english")])

    async def test_battery_reminder_defers_to_new_conversation(self):
        device, _ = await self.connect([])
        headers = {"Device-Id": "robot-1", "Authorization": "Bearer robot-secret"}
        response = await self.client.get("/xiaozhi/battery/19", headers=headers)
        self.assertEqual(response.status, 409)
        self.assertFalse(self.requests)
        await device.close()

    async def test_previous_battery_complaint_advances_only_after_playback(self):
        headers = {"Device-Id": "robot-1", "Authorization": "Bearer robot-secret"}
        for level, played, line, previous in [
            (10, 0, "Interrupted.", "(first reminder)"),
            (11, 0, "Heard this time.", "(first reminder)"),
            (5, 1, "Discarded.", "Heard this time."),
            (5, 1, "Final joke.", "Heard this time."),
            (20, 2, "Recharged.", "Final joke."),
            (8, 0, "Rebooted.", "(first reminder)"),
        ]:
            self.replies.append(f"I have <battery_level> battery left. {line}")
            response = await self.client.get(f"/xiaozhi/battery/{level}?played={played}", headers=headers)
            self.assertEqual(response.status, 200)
            self.assertTrue((await response.read()).startswith(b"OggS"))
            previous_line, battery = self.requests[-1]["messages"][-1]["content"].splitlines()
            self.assertIn(previous, previous_line)
            self.assertEqual(battery, f"Battery: {level} percent.")

    async def test_battery_request_in_flight_yields_to_conversation(self):
        headers = {"Device-Id": "robot-1", "Authorization": "Bearer robot-secret"}
        started, finish = asyncio.Event(), asyncio.Event()

        async def generate(*args):
            started.set()
            await finish.wait()
            return "Nineteen percent. Plug me in.", bytes(FRAME_BYTES)

        with mock.patch.object(self.backend, "battery_speech", generate):
            pending = asyncio.ensure_future(self.client.get("/xiaozhi/battery/19", headers=headers))
            await asyncio.wait_for(started.wait(), timeout=3)
            self.assertEqual((await self.client.get("/xiaozhi/battery/19", headers=headers)).status, 409)
            device, _ = await self.connect([])
            finish.set()
            self.assertEqual((await pending).status, 409)
            await device.close()

    async def connect(self, tools, device_id="robot-1", **features):
        device = await self.client.ws_connect("/xiaozhi/ws", headers={
            "Authorization": "Bearer robot-secret", "Device-Id": device_id})
        await device.send_json({"type": "hello", "transport": "websocket", "version": 3,
                                "audio_params": {"format": "opus", "channels": 1, "sample_rate": 16000},
                                "features": {"mcp": True, **features}})
        self.hello = await device.receive_json()
        self.assertEqual(self.hello["audio_params"]["sample_rate"], 24000)
        init = (await device.receive_json())["payload"]
        await device.send_json({"type": "mcp", "payload": {"id": init["id"], "result": {}}})
        listing = (await device.receive_json())["payload"]
        await device.send_json({"type": "mcp", "payload": {"id": listing["id"], "result": {
            "tools": [{"name": name} for name in tools]}}})
        return device, init["params"]["capabilities"]["vision"]

    async def say(self, device, transcript):
        """Push-to-talk one utterance; the fake ASR hears the transcript."""
        self.speech.transcripts.append(transcript)
        mic = opus.Encoder(16000, 1, "voip")
        await device.send_json({"type": "listen", "state": "start", "mode": "manual"})
        for _ in range(5):
            packet = mic.encode(bytes(1920), 960)
            await device.send_bytes(struct.pack("!BBH", 0, 0, len(packet)) + packet)
        await device.send_json({"type": "listen", "state": "stop"})

    async def reply(self, device, on_rpc=None):
        """Collect device messages until StackChan stops talking; on_rpc answers device tool calls."""
        events, frames = [], 0
        while True:
            message = await device.receive()
            if message.type == WSMsgType.BINARY:
                frames += 1
                continue
            event = message.json()
            if event["type"] == "mcp":
                self.rpcs.append(event["payload"]["params"])
                result = await on_rpc(event["payload"]) if on_rpc else {"moved": True}
                await device.send_json({"type": "mcp", "payload": {"id": event["payload"]["id"], "result": result}})
            events.append((event["type"], event.get("state") or event.get("text") or event.get("emotion")))
            if event == {**event, "type": "tts", "state": "stop"}:
                return events, frames

    async def test_tools_streamed_speech_and_memory(self):
        async with asyncio.timeout(10):
            device, _ = await self.connect([HEAD])
            self.replies = [
                sse({"role": "assistant", "content": "Hi there!"}, call("show_emotion", {"emotion": "happy"}),
                    call("look", {"yaw": -20, "pitch": 10}, index=1), finish="tool_calls"),
                sse({"content": "I looked "}, {"content": "**left**."}),
            ]
            await self.say(device, "Hello! Look left.")
            events, frames = await self.reply(device)
            self.assertEqual(events[:2], [("stt", "Hello! Look left."), ("tts", "start")])
            # The greeting plays while the face changes and the head turns.
            self.assertEqual(sorted(events[2:-1]), [("llm", "happy"), ("mcp", None)])
            self.assertEqual(events[-1], ("tts", "stop"))
            self.assertEqual(self.speech.spoken, [("Hi there!", "english"), ("I looked left.", "english")])
            self.assertEqual(frames, 4)
            self.assertEqual(self.rpcs, [{"name": HEAD, "arguments": {"yaw": -20, "pitch": 10, "speed": 150}}])

            first, second = self.requests
            self.assertEqual(first["model"], "lmstudio/test-model-mlx")  # matched from LM Studio's list
            self.assertEqual(first["reasoning_effort"], "low")  # from the reasoning setting
            self.assertEqual([t["function"]["name"] for t in first["tools"]], ["show_emotion", "end_conversation", "look"])
            system = first["messages"][0]["content"]
            self.assertTrue(system.startswith("Test prompt\n\n"))
            self.assertTrue(system.endswith(self.prompts["system/spoken"]))
            results = [(m["role"], json.loads(m["content"])) for m in second["messages"][-2:]]
            self.assertEqual(results, [("tool", {"sent": "happy"}), ("tool", {"moved": True})])
            await device.close()

            # A new connection from the same robot remembers the conversation.
            device, _ = await self.connect([HEAD])
            self.replies = [sse({"content": "You said hello."})]
            await self.say(device, "What did I say?")
            await self.reply(device)
            history = [(m["role"], m.get("content")) for m in self.requests[2]["messages"]]
            self.assertIn(("user", "Hello! Look left."), history)
            self.assertIn(("assistant", "I looked **left**."), history)
            self.assertEqual(history[-1], ("user", "What did I say?"))
            await device.close()

            # After five minutes away the robot has slept, and it wakes to a blank conversation.
            with mock.patch("stackchan.local.SLEEP", 0):
                device, _ = await self.connect([HEAD])
                self.replies = [sse({"content": "This is our first chat."})]
                await self.say(device, "What did I say?")
                await self.reply(device)
            self.assertEqual([(m["role"], m["content"]) for m in self.requests[3]["messages"][1:]],
                             [("user", "What did I say?")])
            await device.close()

    async def test_conversation_survives_bridge_restart(self):
        async with asyncio.timeout(10):
            device, _ = await self.connect([])
            await device.close()
            await self.client.close()  # the old bridge exits
            restarted = Local(self.speech, self.prompts, "test-model", self.lmstudio, self.memory, "low")
            await restarted.start()
            self.addAsyncCleanup(restarted.stop)
            self.assertEqual(await restarted.wake("robot-1"), "robot-1#1")

    async def test_nod_then_shake_in_one_reply(self):
        running = set()
        async def robot(rpc):  # like the firmware, which refuses a gesture while another runs
            tool, arguments = rpc["params"]["name"], rpc["params"]["arguments"]
            if arguments.get("action") == "status":
                running.discard(tool)
                state = "done"
            elif running:
                state = "busy"
            else:
                running.add(tool)
                state = "running"
            return {"content": [{"type": "text", "text": json.dumps({"state": state})}]}

        async with asyncio.timeout(10):
            device, _ = await self.connect(list(NATIVE_GESTURES.values()))
            self.replies = [sse(call("nod", {}), call("shake_head", {}, index=1), finish="tool_calls"),
                            sse({"content": "Done."})]
            await self.say(device, "Nod, then shake your head.")
            with mock.patch.object(tools.Toolbox, "GESTURE_POLL", 0.01):
                await self.reply(device, robot)
            names = [tool["function"]["name"] for tool in self.requests[0]["tools"]]
            self.assertIn("nod", names)
            self.assertIn("shake_head", names)
            # Movements take turns in the order asked, so the shake starts only once the nod is done.
            self.assertEqual([name for name, _ in itertools.groupby(rpc["name"] for rpc in self.rpcs)],
                             [NATIVE_GESTURES["nod"], NATIVE_GESTURES["shake_head"]])
            results = [m for m in self.requests[1]["messages"] if m["role"] == "tool"]
            self.assertEqual([(m["tool_call_id"], json.loads(m["content"])) for m in results],
                             [("call-nod", {"success": True}), ("call-shake_head", {"success": True})])
            await device.close()

    async def test_native_gesture_abort_before_start_acknowledgement(self):
        async with asyncio.timeout(10):
            name = "self.robot.nod"
            self.enterContext(mock.patch("stackchan.tools.secrets.randbelow", side_effect=[321, 654]))
            device, _ = await self.connect([name])
            self.replies = [sse(call("nod", {}), finish="tool_calls")]
            await self.say(device, "Nod.")
            self.assertEqual((await device.receive_json())["type"], "stt")
            self.assertEqual((await device.receive_json())["state"], "start")
            start = (await device.receive_json())["payload"]
            self.assertEqual(start["params"]["name"], name)
            await device.send_json({"type": "abort"})
            cancel = (await device.receive_json())["payload"]
            self.assertEqual(cancel["params"], {"name": name, "arguments": {
                **start["params"]["arguments"], "action": "cancel"}})
            self.assertNotEqual(start["id"], cancel["id"])
            self.assertEqual((await asyncio.wait_for(device.receive_json(), 2))["state"], "stop")
            # A subsequent turn can run even if the interrupted requests reply late.
            for rpc in (start, cancel):
                await device.send_json({"type": "mcp", "payload": {"id": rpc["id"], "result": {}}})
            self.replies = [sse(call("nod", {}), finish="tool_calls"), sse({"content": "Done."})]
            await self.say(device, "Nod again.")
            async def robot(rpc):
                args = rpc["params"]["arguments"]
                self.assertNotEqual(args["id"], start["params"]["arguments"]["id"])
                state = "done" if args.get("action") == "status" else "running"
                return {"content": [{"type": "text", "text": json.dumps({"state": state})}]}
            await self.reply(device, robot)
            # The reply needn't wait for the nod. The bridge checks on it until it ends, answered here if still due.
            while len(self.rpcs) < 2:
                rpc = (await device.receive_json())["payload"]
                self.rpcs.append(rpc["params"])
                await device.send_json({"type": "mcp", "payload": {"id": rpc["id"], "result": await robot(rpc)}})
            self.assertEqual([rpc["name"] for rpc in self.rpcs], [name, name])
            self.assertEqual(self.rpcs[1]["arguments"]["action"], "status")
            await device.close()

    async def test_interrupted_tool_call_is_closed_in_memory(self):
        async with asyncio.timeout(10):
            device, _ = await self.connect([HEAD])
            self.replies = [sse({"role": "assistant"}, call("look", {"yaw": 30, "pitch": 40}), finish="tool_calls")]
            await self.say(device, "Look right.")
            self.assertEqual((await device.receive_json())["type"], "stt")
            self.assertEqual((await device.receive_json())["state"], "start")
            self.assertEqual((await device.receive_json())["payload"]["params"]["name"], HEAD)  # never answered
            await device.send_json({"type": "abort"})
            self.assertEqual((await device.receive_json())["state"], "stop")

            self.replies = [sse({"content": "Okay."})]
            await self.say(device, "Never mind.")
            await self.reply(device)
            messages = self.requests[1]["messages"]
            self.assertEqual(messages[-3]["tool_calls"][0]["function"]["name"], "look")
            self.assertEqual((messages[-2]["role"], messages[-2]["content"]), ("tool", "Interrupted by the user."))
            self.assertEqual(messages[-1], {"role": "user", "content": "Never mind."})
            await device.close()

    async def test_abort_mid_batch_keeps_finished_results(self):
        async with asyncio.timeout(10):
            device, _ = await self.connect([HEAD, CAMERA])
            self.replies = [sse({"role": "assistant"}, call("look", {"yaw": 30, "pitch": 40}),
                                call("take_photo", {}, index=1), finish="tool_calls")]
            await self.say(device, "Look right. What do you see?")
            self.assertEqual((await device.receive_json())["type"], "stt")
            self.assertEqual((await device.receive_json())["state"], "start")
            look = (await device.receive_json())["payload"]
            await device.send_json({"type": "mcp", "payload": {"id": look["id"], "result": {"moved": True}}})
            self.assertEqual((await device.receive_json())["payload"]["params"]["name"], CAMERA)  # never answered
            await device.send_json({"type": "abort"})
            self.assertEqual((await device.receive_json())["state"], "stop")

            self.replies = [sse({"content": "Okay."})]
            await self.say(device, "Never mind.")
            await self.reply(device)
            messages = self.requests[1]["messages"]
            self.assertEqual([c["id"] for c in messages[-4]["tool_calls"]], ["call-look", "call-take_photo"])
            self.assertEqual([(m["tool_call_id"], m["content"]) for m in messages[-3:-1]],
                             [("call-look", '{"moved": true}'), ("call-take_photo", "Interrupted by the user.")])
            self.assertEqual(messages[-1], {"role": "user", "content": "Never mind."})
            await device.close()

    async def test_photo_is_shown_but_not_stored(self):
        async with asyncio.timeout(10):
            device, vision = await self.connect([HEAD, CAMERA])
            jpeg = b"\xff\xd8\xff\xe0local-photo\xff\xd9"

            async def robot(rpc):
                if rpc["params"]["name"] == HEAD:
                    return {"moved": True}
                form = FormData()
                form.add_field("question", rpc["params"]["arguments"]["question"])
                form.add_field("file", jpeg, filename="camera.jpg", content_type="image/jpeg")
                upload = await self.client.post(URL(vision["url"]).path, data=form,
                                                headers={"Authorization": "Bearer " + vision["token"]})
                self.assertEqual(upload.status, 200)
                return {"content": [{"type": "text", "text": "ok"}]}

            self.replies = [sse({"role": "assistant"}, call("look", {"yaw": 60, "pitch": 30}),
                                call("take_photo", {}, index=1), finish="tool_calls"),
                            sse({"content": "A tiny test photo."})]
            await self.say(device, "Look left. What am I holding?")
            await self.reply(device, robot)
            # The photo waits its turn behind the look, and the firmware holds it until the head stops.
            self.assertEqual([rpc["name"] for rpc in self.rpcs], [HEAD, CAMERA])
            messages = self.requests[1]["messages"]
            self.assertEqual(messages[-2]["role"], "tool")
            self.assertEqual(messages[-1]["content"][1]["image_url"]["url"],
                             "data:image/jpeg;base64," + base64.b64encode(jpeg).decode())
            await device.close()
            stored = self.memory.read_bytes() + Path(f"{self.memory}-wal").read_bytes() \
                if Path(f"{self.memory}-wal").exists() else self.memory.read_bytes()
            self.assertNotIn(b"local-photo", stored)
            self.assertNotIn(base64.b64encode(jpeg), stored)

    async def test_goodbye_ends_the_session(self):
        async with asyncio.timeout(10):
            device, _ = await self.connect([HEAD])
            self.replies = [sse({"role": "assistant"}, call("end_conversation", {}), finish="tool_calls"),
                            sse({"content": "Good night!"})]
            with mock.patch("stackchan.device.GOODBYE", 0.2):
                await self.say(device, "Go to sleep.")
                await self.reply(device)
                center = (await device.receive_json())["payload"]
                self.assertEqual((center["method"], center["params"]),
                                 ("tools/call", {"name": HEAD, "arguments": {"yaw": 0, "pitch": 0}}))
                await device.send_json({"type": "mcp", "payload": {"id": center["id"], "result": {
                    "content": [{"type": "text", "text": "true"}]}}})
                # Only a closed session lets the robot go idle and, later, sleep.
                self.assertEqual((await device.receive()).type, WSMsgType.CLOSE)
            self.assertEqual(self.speech.spoken, [("Good night!", "english")])
            self.assertIn(tools.GOODBYE_INSTRUCTIONS, self.requests[0]["messages"][0]["content"])
            self.assertEqual(json.loads(self.requests[1]["messages"][-1]["content"])["message"],
                             "Say a short goodbye now. You stop listening after it.")

    async def test_lookup_face(self):
        async with asyncio.timeout(10):
            async def search(query):
                await asyncio.sleep(0.3)  # long enough for the words said before it to start playing
                return {"answer": "Rain.", "sources": [{"title": "Example", "url": "https://example.org"}]}

            self.backend.search = search
            device, _ = await self.connect([])
            lookup = call("search_web", {"query": "Shanghai weather today"})
            self.replies = [sse({"role": "assistant", "content": "Let me look that up."}, lookup, finish="tool_calls"),
                            sse({"content": "Rain today, says Example."})]
            await self.say(device, "Will it rain?")
            events, _ = await self.reply(device)
            self.assertIn(tools.SEARCH_INSTRUCTIONS, self.requests[0]["messages"][0]["content"])
            # The face turns doubtful during the lookup, then clears as the answer plays.
            self.assertEqual(events[2:], [("llm", "doubtful"), ("llm", "neutral"), ("tts", "stop")])
            self.assertEqual(self.speech.spoken[-1], ("Rain today, says Example.", "english"))

            # A face the model picks after the lookup stays up.
            self.replies = [sse({"role": "assistant"}, lookup, finish="tool_calls"),
                            sse({"role": "assistant"}, call("show_emotion", {"emotion": "sad"}), finish="tool_calls"),
                            sse({"content": "Rain all week."})]
            await self.say(device, "And tomorrow?")
            events, _ = await self.reply(device)
            self.assertEqual(events[2:], [("llm", "doubtful"), ("llm", "sad"), ("tts", "stop")])

            # So does one picked alongside the lookup, though the lookup finishes after it.
            self.replies = [sse({"role": "assistant"}, lookup, call("show_emotion", {"emotion": "happy"}, index=1),
                                finish="tool_calls"),
                            sse({"content": "Sunny on Sunday."})]
            await self.say(device, "And the weekend?")
            events, _ = await self.reply(device)
            self.assertEqual(events[2:], [("llm", "doubtful"), ("llm", "happy"), ("tts", "stop")])
            await device.close()

    async def test_prompt_edits_apply_from_the_next_conversation(self):
        async with asyncio.timeout(10):
            device, _ = await self.connect([])
            self.replies = [sse({"content": "Hi."})]
            await self.say(device, "Hello.")
            await self.reply(device)
            await device.close()
            # Edited by hand, as on the admin page: the next connection reads the new text.
            self.prompts.file("personality").write_text("You are a pirate robot.\n", encoding="utf-8")
            old_tool_prompt = self.prompts.folder / "tools" / "show_emotion.md"
            old_tool_prompt.parent.mkdir(exist_ok=True)
            old_tool_prompt.write_text("Make a face.\n", encoding="utf-8")
            device, _ = await self.connect([])
            self.replies = [sse({"content": "Arr."})]
            await self.say(device, "Hello again.")
            await self.reply(device)
            first, second = self.requests
            self.assertTrue(first["messages"][0]["content"].startswith("Test prompt"))
            self.assertTrue(second["messages"][0]["content"].startswith("You are a pirate robot.\n\n"))
            self.assertEqual(second["tools"][0]["function"]["description"], "Change the expression on your screen.")
            await device.close()

    async def test_quiet_session_ends(self):
        async with asyncio.timeout(10):
            with mock.patch("stackchan.device.IDLE", 0.3):
                device, _ = await self.connect([])
                self.assertEqual((await device.receive()).type, WSMsgType.CLOSE)

    async def test_home_rows(self):
        rows = {row["label"]: row for row in await self.backend.describe()}
        self.assertEqual(rows["Mode"]["value"], "Local")
        model = rows["Language model"]
        self.assertEqual((model["value"], model["note"], model["problem"]),
                         ("lmstudio/test-model-mlx", "Loaded · tool use", False))
        self.assertEqual((rows["Web search"]["value"], rows["Web search"]["problem"]), ("Off", False))
        self.speech.ready["asr"] = 1.04
        self.assertEqual((await self.backend.describe())[2]["note"], "Loaded in 1.0s")
        self.backend.url = "http://127.0.0.1:9"
        self.assertEqual((await self.backend.describe())[1], model)  # LM Studio is asked at most every 10 s
        self.backend.checked = (float("-inf"), None)
        model = (await self.backend.describe())[1]
        self.assertTrue(model["problem"])
        self.assertEqual(model["note"], "LM Studio isn't answering at http://127.0.0.1:9")

    async def test_lmstudio_error_is_one_warning(self):
        async with asyncio.timeout(10):
            device, _ = await self.connect([])
            self.replies = [400]
            with self.assertLogs(level="WARNING") as logs:
                await self.say(device, "Hello?")
                events, _ = await self.reply(device)
            self.assertEqual(events[-1], ("tts", "stop"))
            self.assertEqual([line for line in logs.output if "LM Studio" in line or "Local reply" in line],
                             ["WARNING:root:LM Studio request failed: Error code: 400 - No models loaded"])
            await device.close()

    async def test_abort_stops_reply(self):
        async with asyncio.timeout(10):
            device, _ = await self.connect([])
            self.replies = [sse(*({"content": f"Sentence {n}. "} for n in range(12)))]
            await self.say(device, "Tell me a long story.")
            self.assertEqual((await device.receive_json())["type"], "stt")
            self.assertEqual((await device.receive_json())["state"], "start")
            await device.receive_bytes()
            await device.send_json({"type": "abort"})
            _, frames = await self.reply(device)
            self.assertLess(frames, 23)
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(device.receive(), 0.4)
            await device.close()

    async def test_speech_bubble_shows_each_sentence_before_its_audio(self):
        settings.speech.show_speech_bubble = True
        async with asyncio.timeout(10):
            device, _ = await self.connect([])
            self.replies = [sse({"content": "Hello! Goodbye."})]
            await self.say(device, "Say hello and goodbye.")
            self.assertEqual((await device.receive_json())["type"], "stt")
            self.assertEqual((await device.receive_json())["state"], "start")
            for sentence in ("Hello!", "Goodbye."):
                caption = await device.receive_json()
                self.assertEqual((caption["type"], caption["state"], caption["text"]), ("tts", "sentence_start", sentence))
                for _ in range(2):
                    self.assertTrue(await device.receive_bytes())
            self.assertEqual((await device.receive_json())["state"], "stop")
            await device.close()

    async def test_lip_sync_cues_travel_in_each_audio_frame(self):
        self.speech.cues = [(visemes.CLOSED, 960), (visemes.EE, 960), (visemes.OO, 960), (visemes.REST, SAMPLES)]
        speaker = opus.Decoder(RATE, 1)

        async def first_frame(device):
            self.replies = [sse({"content": "Peekaboo!"})]
            await self.say(device, "Say peekaboo.")
            while (message := await device.receive()).type != WSMsgType.BINARY:
                pass
            kind, _, size = struct.unpack("!BBH", message.data[:4])
            self.assertEqual((kind, size), (0, len(message.data) - 4))
            await self.reply(device)
            await device.close()
            return message.data[4:]

        async with asyncio.timeout(10):
            device, _ = await self.connect([], saga_viseme_v1=True)
            self.assertEqual(self.hello["features"], {"saga_viseme_v1": True})
            payload = await first_frame(device)
            self.assertEqual(payload[:2], bytes.fromhex("0135"))  # closed, EE, OO: 40 ms each
            self.assertEqual(len(speaker.decode(payload[2:], SAMPLES)), FRAME_BYTES)
            # A robot that did not ask, or asked with anything but true, gets the plain Opus it always did.
            for asked in ({}, {"saga_viseme_v1": 1}):
                device, _ = await self.connect([], "robot-2", **asked)
                self.assertNotIn("features", self.hello)
                self.assertEqual(len(speaker.decode(await first_frame(device), SAMPLES)), FRAME_BYTES)

    async def test_replies_are_logged(self):
        async with asyncio.timeout(10):
            device, _ = await self.connect([HEAD])
            self.replies = [
                sse({"role": "assistant", "content": "Hi there!"}, call("show_emotion", {"emotion": "happy"}),
                    finish="tool_calls"),
                sse({"content": "I smiled "}, {"content": "at you."}),
            ]
            with self.assertLogs(level="INFO") as logs:
                await self.say(device, "Hello!")
                await self.reply(device)
            await device.close()
            heard = next(i for i, line in enumerate(logs.output) if line.endswith(": Hello!"))
            self.assertIn("INFO:root:Replied: Hi there! I smiled at you.", logs.output[heard:])


class TavilyTest(unittest.IsolatedAsyncioTestCase):
    async def test_search_is_trimmed_and_fails_softly(self):
        from langchain_tavily import TavilySearch
        with mock.patch.dict(os.environ, {"TAVILY_API_KEY": "tvly-test"}):
            found = {"answer": "Rain.", "results": [{"title": f"T{n}", "url": f"https://e.org/{n}",
                                                     "content": "x" * 900, "score": 0.9} for n in range(5)]}
            with mock.patch.object(TavilySearch, "ainvoke", mock.AsyncMock(return_value=found)) as invoke:
                result = await agent.tavily_search()("weather in Shanghai today")
            invoke.assert_awaited_once_with({"query": "weather in Shanghai today"})
            self.assertEqual(result, {"answer": "Rain.",
                                      "note": "Answer in one or two short spoken sentences with the key facts.",
                                      "sources": [{"title": f"T{n}", "url": f"https://e.org/{n}"} for n in range(3)]})
            with mock.patch.object(TavilySearch, "ainvoke", mock.AsyncMock(return_value={**found, "answer": None})):
                result = await agent.tavily_search()("weather in Shanghai today")
            self.assertEqual([len(s["content"]) for s in result["sources"]], [300, 300, 300])
            with mock.patch.object(TavilySearch, "ainvoke", mock.AsyncMock(side_effect=RuntimeError("quota"))):
                self.assertIn("error", await agent.tavily_search()("anything"))
        with mock.patch.dict(os.environ, clear=True):
            self.assertIsNone(agent.tavily_search())


class PartsTest(unittest.TestCase):
    def test_sentences(self):
        splitter = Sentences()
        self.assertEqual(splitter.feed("It costs 3.5 dollars. Want"), ["It costs 3.5 dollars."])
        self.assertEqual(splitter.feed(" one?\n- **Yes**, "), ["Want one?"])
        self.assertEqual(splitter.feed("please.\n你好！🤖今天"), ["Yes, please.", "你好！"])
        self.assertEqual(splitter.flush(), ["今天"])
        self.assertEqual(splitter.feed("[hello there.] ") + splitter.flush(), ["hello there."])

    def test_degrees_are_spoken(self):
        self.assertEqual(Sentences().feed("It is 18.8°C (65°F) today. Turn 90° left. "),
                         ["It is 18.8 degrees Celsius (65 degrees Fahrenheit) today.", "Turn 90 degrees left."])
        self.assertEqual(Sentences().feed("上海今天18°C。"), ["上海今天18摄氏度。"])

    def test_pick_model(self):
        def model(id, loaded=False):
            return {"id": id, "loaded": loaded}
        listed = [model("qwen3.6-35b-a3b-mlx"), model("qwen/qwen3.8-27b")]
        self.assertEqual(lmstudio.pick(listed, "qwen3.6-35b-a3b"), "qwen3.6-35b-a3b-mlx")
        self.assertEqual(lmstudio.pick(listed, "qwen/qwen3.8-27b"), "qwen/qwen3.8-27b")
        self.assertEqual(lmstudio.pick(listed, "missing"), "missing")
        # A loaded second copy is used rather than loading the model again; with none loaded, the exact id wins.
        copies = [model("qwen/qwen3.6-35b-a3b:2", loaded=True), model("qwen/qwen3.6-35b-a3b")]
        self.assertEqual(lmstudio.pick(copies, "qwen/qwen3.6-35b-a3b"), "qwen/qwen3.6-35b-a3b:2")
        copies[0]["loaded"] = False
        self.assertEqual(lmstudio.pick(copies, "qwen/qwen3.6-35b-a3b"), "qwen/qwen3.6-35b-a3b")

    def test_kokoro_voice(self):
        self.assertEqual(kokoro_voice("Hello", "english"), "af_bella")
        self.assertEqual(kokoro_voice("你好", "english"), "zf_xiaobei")
        self.assertEqual(kokoro_voice("OK", "chinese"), "af_bella")
        self.assertEqual(kokoro_voice("Hola", "spanish"), "ef_dora")
        self.assertEqual(kokoro_voice("Hallo", "german"), "af_bella")

    def test_endpointer(self):
        vad = Endpointer()
        self.assertIsNone(vad.feed(bytes(VAD_FRAME * 100)))  # silence never opens a turn
        self.assertIsNone(vad.flush())
        vad.reset(manual=True)
        self.assertIsNone(vad.feed(bytes(VAD_FRAME * 3 + 10)))
        self.assertEqual(len(vad.flush()), VAD_FRAME * 3)
