import asyncio
import base64
import json
import struct
import unittest
from unittest import mock

from aiohttp import FormData, WSMessage, WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer
from yarl import URL
import opuslib_next as opus

from stackchan.audio import Audio, FRAME_BYTES, FRAME_MS, RATE, SAMPLES
from stackchan.battery import correct_reading
from stackchan.camera import CAMERA
from stackchan.device import Device
from stackchan.realtime import MODEL, Conversation, Realtime
from stackchan.server import make_app
from stackchan.tools import CAMERA_INSTRUCTIONS, GOODBYE_INSTRUCTIONS, HEAD, NATIVE_GESTURES, SEARCH_INSTRUCTIONS
from support import make_prompts


class BridgeTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.connected = asyncio.Queue()
        self.events = asyncio.Queue()

        async def openai(request):
            self.assertEqual(request.headers["Authorization"], "Bearer test-key")
            self.assertEqual(request.query["model"], MODEL)
            socket = web.WebSocketResponse()
            await socket.prepare(request)
            await self.connected.put(socket)
            async for msg in socket:
                await self.events.put(msg.json())
            return socket

        upstream = web.Application()
        upstream.router.add_get("/v1/realtime", openai)
        async def search(request):
            self.assertEqual(request.headers["Authorization"], "Bearer test-key")
            body = await request.json()
            self.assertEqual(body["tool_choice"], "required")
            self.assertTrue(body["tools"][0]["external_web_access"])
            self.assertEqual(body["max_tool_calls"], 1)
            self.assertEqual(body["model"], "gpt-5.4-mini")
            self.assertRegex(body["instructions"], r"^The bridge's local date is \d{4}-\d\d-\d\d\. ")
            if body["input"] == "fail":
                raise web.HTTPServiceUnavailable()
            self.assertEqual(body["input"], "weather forecast for Shanghai today")
            return web.json_response({"status": "completed", "output": [
                {"type": "web_search_call", "status": "completed"},
                {"type": "message", "content": [{"type": "output_text", "text": "Rain expected.",
                 "annotations": [{"type": "url_citation", "url": "https://example.org/forecast",
                                  "title": "Example forecast"}]}]},
            ]})
        upstream.router.add_post("/v1/responses", search)
        mock = TestServer(upstream)
        await mock.start_server()
        self.addAsyncCleanup(mock.close)
        self.prompts = make_prompts(self)
        backend = Realtime("test-key", MODEL, self.prompts, str(mock.make_url("/v1/realtime").with_scheme("ws")),
                           str(mock.make_url("/v1/responses")))
        bridge = make_app("robot-secret", backend)
        self.client = TestClient(TestServer(bridge))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def recorded_battery_reminder(self, level, transcript, *, expected_instructions=None):
        async with asyncio.timeout(5):
            request = asyncio.ensure_future(self.client.get(f"/xiaozhi/battery/{level}?played=0", headers={
                "Device-Id": "robot", "Authorization": "Bearer robot-secret"}))
            api = await self.connected.get()
            event = await self.events.get()
            self.assertEqual(event["type"], "response.create")
            if expected_instructions is not None:
                self.assertEqual(event["response"]["instructions"], expected_instructions)
            self.assertIn(f"{level} percent", event["response"]["input"][0]["content"][0]["text"])
            await api.send_json({"type": "response.output_audio.delta", "delta": base64.b64encode(bytes(4800)).decode()})
            if transcript is not None:
                await api.send_json({"type": "response.output_audio_transcript.done", "transcript": transcript})
            await api.send_json({"type": "response.done", "response": {"status": "completed"}})
            return await request

    async def test_realtime_battery_reminder_without_microphone(self):
        self.prompts.file("system/low-battery").write_text("Say <battery_level>. Example: <battery_level> left.")
        response = await self.recorded_battery_reminder(
            20, "I have twenty percent battery left. Plug me in.",
            expected_instructions="Say twenty percent. Example: twenty percent left.")
        self.assertEqual(response.status, 200)
        self.assertIn(b"OpusHead", await response.read())

    async def test_realtime_rejects_wrong_or_missing_reading(self):
        for transcript in ("I have twenty percent battery left. Plug me in.", None):
            with self.subTest(transcript=transcript), self.assertLogs(level="ERROR"):
                response = await self.recorded_battery_reminder(5, transcript)
                self.assertEqual(response.status, 503)
                self.assertNotIn(b"OpusHead", await response.read())
        response = await self.recorded_battery_reminder(5, "I'm at 5% battery. Plug me in.")
        self.assertEqual(response.status, 200)
        self.assertIn(b"OpusHead", await response.read())

    def test_battery_reading_uses_the_amount_in_the_opening_sentence(self):
        for level, transcript in (
            (0, "Zero per cent battery left. Plug me in."),
            (5, "Five percent. Your phone gets a hundred percent of your attention."),
            (19, "I only have nineteen percent battery left. Nice thumbs."),
        ):
            with self.subTest(transcript=transcript):
                self.assertTrue(correct_reading(level, transcript))
        for transcript in (
            "I have twenty-five percent battery left.",
            "I have twenty five percent battery left.",
            "I have five point five percent battery left.",
            "I have 5.5% battery left.",
            "I have twenty percent battery left. That's five percent, right?",
            "Plug me in. I have five percent battery left.",
            "I have five percent or twenty percent left.",
        ):
            with self.subTest(transcript=transcript):
                self.assertFalse(correct_reading(5, transcript))

    async def test_bootstrap_and_auth(self):
        for method in ("get", "post"):
            response = await getattr(self.client, method)("/xiaozhi/ota/robot-secret")
            self.assertEqual(response.status, 200)
            settings = (await response.json())["websocket"]
            self.assertEqual(settings["version"], 3)
            self.assertEqual(settings["token"], "robot-secret")
            self.assertTrue(settings["url"].endswith("/xiaozhi/ws"))
        self.assertEqual((await self.client.post("/xiaozhi/ota/wrong")).status, 404)
        self.assertEqual((await self.client.get("/xiaozhi/ws")).status, 401)
        self.assertTrue(self.connected.empty())

    async def test_conversation_with_gesture_and_audio(self):
        async with asyncio.timeout(8):
            device = await self.client.ws_connect("/xiaozhi/ws", headers={
                "Authorization": "Bearer robot-secret",
            })
            await device.send_json({"type": "hello", "transport": "websocket", "version": 3,
                                    "audio_params": {"format": "opus", "channels": 1, "sample_rate": 16000},
                                    "features": {"mcp": True, "saga_viseme_v1": True}})
            hello = await device.receive_json()
            self.assertEqual(hello["audio_params"]["sample_rate"], 24000)
            self.assertNotIn("features", hello)  # Realtime audio has no mouth cues, so lip-sync stays off
            api = await self.connected.get()
            config = (await self.events.get())["session"]
            self.assertEqual(config["audio"]["input"]["format"]["rate"], 24000)
            self.assertFalse(config["audio"]["input"]["turn_detection"]["create_response"])
            self.assertEqual(config["audio"]["output"]["voice"], "marin")
            self.assertIn("search_web", [t["name"] for t in config["tools"]])
            # Realtime speaks natively, so it gets the system prompt without the speech synthesizer rule.
            self.assertEqual(config["instructions"], "\n\n".join([
                self.prompts["personality"], SEARCH_INSTRUCTIONS, CAMERA_INSTRUCTIONS, GOODBYE_INSTRUCTIONS]))

            async def answer(method, result):
                envelope = await device.receive_json()
                self.assertEqual(envelope["session_id"], hello["session_id"])
                rpc = envelope["payload"]
                self.assertEqual(rpc["method"], method)
                await device.send_json({"type": "mcp", "payload": {
                    "jsonrpc": "2.0", "id": rpc["id"], "result": result}})
                return rpc["params"]

            await answer("initialize", {"protocolVersion": "2024-11-05"})
            await answer("tools/list", {"tools": [{"name": tool} for tool in NATIVE_GESTURES.values()], "nextCursor": "2"})
            self.assertEqual(await answer("tools/list", {"tools": [{"name": HEAD}]}), {"cursor": "2"})
            self.assertEqual([t["name"] for t in (await self.events.get())["session"]["tools"]],
                             ["show_emotion", "end_conversation", "search_web", "look", "nod", "shake_head"])
            await device.send_json({"type": "listen", "state": "start", "mode": "auto"})
            mic = opus.Encoder(16000, 1, "voip").encode(bytes(1920), 960)
            await device.send_bytes(struct.pack("!BBH", 0, 0, len(mic)) + mic)
            recorded = await self.events.get()
            self.assertEqual(recorded["type"], "input_audio_buffer.append")
            # One 60 ms microphone packet, decoded at Realtime's 24 kHz.
            self.assertEqual(len(base64.b64decode(recorded["audio"])), RATE * 60 // 1000 * 2)

            calls = [("look", {"yaw": -20, "pitch": 10}),
                     ("show_emotion", {"emotion": "happy"}),
                     ("look", {"yaw": 0, "pitch": 99}),
                     ("search_web", {"query": "weather forecast for Shanghai today"}),
                     ("search_web", {"query": "fail"})]
            await api.send_json({"type": "response.created", "response": {"id": "r1"}})
            await api.send_json({"type": "response.done", "response": {
                "id": "r1", "status": "completed", "output": [
                    {"type": "function_call", "call_id": str(i), "name": name, "arguments": json.dumps(args)}
                    for i, (name, args) in enumerate(calls)]}})
            move = await answer("tools/call", {"content": [{"type": "text", "text": "true"}]})
            self.assertEqual(move, {"name": HEAD, "arguments": {"yaw": -20, "pitch": 10, "speed": 150}})
            self.assertEqual((await device.receive_json())["emotion"], "happy")
            for i in range(len(calls)):
                item = (await self.events.get())["item"]
                self.assertEqual(item["call_id"], str(i))
                if i in (2, 4):
                    self.assertIn("error", json.loads(item["output"]))
                if i == 3:
                    result = json.loads(item["output"])
                    self.assertEqual(result["answer"], "Rain expected.")
                    self.assertEqual(result["sources"][0]["title"], "Example forecast")
            self.assertEqual((await self.events.get())["type"], "response.create")
            # Each lookup puts up a doubtful face, and the answer's first audio clears it.
            self.assertEqual([(await device.receive_json())["emotion"] for _ in range(2)], ["doubtful"] * 2)

            await api.send_json({"type": "response.created", "response": {"id": "r2"}})
            audio = b"\x20\x00" * (SAMPLES + 100)
            await api.send_json({"type": "response.output_audio.delta", "response_id": "r2",
                                 "delta": base64.b64encode(audio).decode(), "item_id": "i2"})
            await api.send_json({"type": "response.output_audio.done", "response_id": "r2", "item_id": "i2"})
            await api.send_json({"type": "response.done", "response": {"id": "r2", "status": "completed", "output": []}})
            self.assertEqual((await device.receive_json())["emotion"], "neutral")
            self.assertEqual((await device.receive_json())["state"], "start")
            decoder = opus.Decoder(RATE, 1)
            for _ in range(2):
                packet = await device.receive_bytes()
                self.assertEqual(struct.unpack("!BBH", packet[:4]), (0, 0, len(packet) - 4))
                self.assertEqual(len(decoder.decode(packet[4:], SAMPLES)), FRAME_BYTES)
            self.assertEqual((await device.receive_json())["state"], "stop")
            await device.close()

    async def test_calls_run_while_speaking(self):
        async with asyncio.timeout(8):
            device = await self.client.ws_connect("/xiaozhi/ws", headers={"Authorization": "Bearer robot-secret"})
            await device.send_json({"type": "hello", "transport": "websocket", "version": 3,
                                    "audio_params": {"format": "opus"}})
            await device.receive_json()
            api = await self.connected.get()
            await self.events.get()

            async def reply(response_id, frames, output=()):
                await api.send_json({"type": "response.created", "response": {"id": response_id}})
                item = {"response_id": response_id, "item_id": f"{response_id}-audio"}
                await api.send_json({"type": "response.output_audio.delta", **item,
                                     "delta": base64.b64encode(bytes(FRAME_BYTES * frames)).decode()})
                await api.send_json({"type": "response.output_audio.done", **item})
                await api.send_json({"type": "response.done", "response": {
                    "id": response_id, "status": "completed", "output": list(output)}})

            # StackChan says a line, then looks something up.
            await reply("r1", 12, [{"type": "function_call", "call_id": "c1", "name": "search_web",
                                    "arguments": json.dumps({"query": "weather forecast for Shanghai today"})}])
            self.assertEqual(json.loads((await self.events.get())["item"]["output"])["answer"], "Rain expected.")
            self.assertEqual((await self.events.get())["type"], "response.create")
            await reply("r2", 2)
            heard = []
            while heard[-1:] != [("tts", "stop")]:
                message = await device.receive()
                event = message.json() if message.type == WSMsgType.TEXT else {"type": "audio"}
                heard.append((event["type"], event.get("state") or event.get("emotion")))
            frames = [i for i, (kind, _) in enumerate(heard) if kind == "audio"]
            self.assertEqual(len(frames), 14)
            # The face turns doubtful as the call arrives, while the line before it is still playing...
            self.assertLess(heard.index(("llm", "doubtful")), frames[11])
            # ...and StackChan keeps speaking through the lookup into the answer, whose first audio clears it.
            self.assertTrue(frames[11] < heard.index(("llm", "neutral")) < frames[12])
            self.assertEqual([entry for entry in heard if entry[0] == "tts"], [("tts", "start"), ("tts", "stop")])
            await device.close()

    def test_audio_framing(self):
        for version in (1, 2, 3):
            codec = Audio(version)
            self.assertEqual(len(codec.decode(codec.encode(bytes(FRAME_BYTES)))), FRAME_BYTES)
            # The local backend decodes the microphone at 16 kHz.
            self.assertEqual(len(Audio(version, 16000).decode(codec.encode(bytes(FRAME_BYTES)))), FRAME_MS * 16 * 2)

    async def test_requested_camera_upload(self):
        async with asyncio.timeout(8):
            device = await self.client.ws_connect("/xiaozhi/ws", headers={
                "Authorization": "Bearer robot-secret", "Host": "127.0.0.1"})
            await device.send_json({"type": "hello", "version": 3, "transport": "websocket",
                                    "audio_params": {"format": "opus"}, "features": {"mcp": True}})
            await device.receive_json()
            api = await self.connected.get()
            await self.events.get()

            async def rpc_reply(rpc, result):
                await device.send_json({"type": "mcp", "payload": {"id": rpc["id"], "result": result}})

            init = (await device.receive_json())["payload"]
            vision = init["params"]["capabilities"]["vision"]
            self.assertEqual(URL(vision["url"]).port, self.client.server.port)
            path = URL(vision["url"]).path
            auth = {"Authorization": "Bearer " + vision["token"]}
            await rpc_reply(init, {"protocolVersion": "2024-11-05"})
            await rpc_reply((await device.receive_json())["payload"], {"tools": [{"name": HEAD}], "nextCursor": "2"})
            await rpc_reply((await device.receive_json())["payload"], {"tools": [{"name": CAMERA}]})
            self.assertIn("take_photo", [t["name"] for t in (await self.events.get())["session"]["tools"]])
            self.assertEqual((await self.client.post(path, headers=auth)).status, 409)

            async def call_camera():
                await api.send_json({"type": "response.created", "response": {"id": "rc"}})
                await api.send_json({"type": "response.done", "response": {
                    "id": "rc", "status": "completed", "output": [{"type": "function_call",
                    "name": "take_photo", "call_id": "cc", "arguments": "{}"}]}})

            async def upload(question, jpeg, headers):
                body = FormData()
                body.add_field("question", question)
                body.add_field("file", jpeg, filename="camera.jpg", content_type="image/jpeg")
                return await self.client.post(path, headers=headers, data=body, chunked=True)

            await call_camera()
            capture = (await device.receive_json())["payload"]
            self.assertEqual(capture["params"]["name"], CAMERA)
            question = capture["params"]["arguments"]["question"]
            jpeg = b"\xff\xd8\xff\xe0test\xff\xd9"
            self.assertEqual((await upload(question, jpeg, {})).status, 401)
            self.assertEqual((await upload("old capture", jpeg, auth)).status, 409)
            self.assertEqual((await upload(question, b"invalid", auth)).status, 400)
            self.assertEqual((await upload(question, jpeg, auth)).status, 200)
            self.assertEqual((await upload(question, jpeg, auth)).status, 409)
            await rpc_reply(capture, {"content": [{"type": "text", "text": "ok"}]})
            image = (await self.events.get())["item"]["content"][0]
            self.assertEqual(image, {"type": "input_image", "image_url":
                                    "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()})
            self.assertTrue(json.loads((await self.events.get())["item"]["output"])["success"])
            self.assertEqual((await self.events.get())["type"], "response.create")
            await call_camera()
            self.assertIn("error", json.loads((await self.events.get())["item"]["output"]))
            await self.events.get()

            await api.send_json({"type": "input_audio_buffer.committed"})
            await call_camera()
            capture = (await device.receive_json())["payload"]
            await rpc_reply(capture, {"isError": True})
            self.assertIn("error", json.loads((await self.events.get())["item"]["output"]))
            self.assertEqual((await self.events.get())["type"], "response.create")
            await device.close()

    async def test_interrupt_drops_pending_audio(self):
        await self.interrupt_during_playback(generated=False)

    async def test_interrupt_after_generation_drops_pending_audio(self):
        await self.interrupt_during_playback(generated=True)

    async def interrupt_during_playback(self, generated):
        async with asyncio.timeout(5):
            device = await self.client.ws_connect("/xiaozhi/ws", headers={
                "Authorization": "Bearer robot-secret",
            })
            await device.send_json({"type": "hello", "transport": "websocket", "version": 1,
                                    "audio_params": {"format": "opus"}})
            await device.receive_json()
            api = await self.connected.get()
            await self.events.get()
            await api.send_json({"type": "response.created", "response": {"id": "r1"}})
            await api.send_json({"type": "response.output_audio.delta", "response_id": "r1",
                                 "delta": base64.b64encode(bytes(FRAME_BYTES * 12)).decode(), "item_id": "i1"})
            if generated:
                await api.send_json({"type": "response.output_audio.done", "response_id": "r1", "item_id": "i1"})
                await api.send_json({"type": "response.done", "response": {
                    "id": "r1", "status": "completed", "output": []}})
            self.assertEqual((await device.receive_json())["state"], "start")
            await device.receive_bytes()
            await device.send_json({"type": "abort"})
            if not generated:
                self.assertEqual((await self.events.get())["type"], "response.cancel")
            truncate = await self.events.get()
            self.assertEqual(truncate["item_id"], "i1")
            # Only audio the device could have played counts, not the frames queued ahead.
            self.assertLessEqual(truncate["audio_end_ms"], Device.LEAD * 1000 + FRAME_MS)
            sent = 1
            while (message := await device.receive()).type == WSMsgType.BINARY:
                sent += 1
            self.assertEqual(message.json()["state"], "stop")
            self.assertLess(sent, 12)
            if not generated:
                await api.send_json({"type": "response.output_audio.done", "response_id": "r1", "item_id": "i1"})
                await api.send_json({"type": "response.done", "response": {
                    "id": "r1", "status": "cancelled", "output": []}})
            await device.send_json({"type": "listen", "state": "start"})
            await device.send_json({"type": "listen", "state": "stop"})
            self.assertEqual((await self.events.get())["type"], "input_audio_buffer.append")
            await device.close()


class TurnTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        api = mock.MagicMock()
        api.send_json = mock.AsyncMock()
        self.device = Device(None, {"version": 3}, "http://bridge/vision")
        self.conversation = Conversation(self.device, api, mock.Mock())
        self.api = api

    async def send(self, kind, **fields):
        event = json.dumps({"type": kind, **fields})
        self.api.__aiter__.return_value = [WSMessage(WSMsgType.TEXT, event, None)]
        await self.conversation.read_api()

    async def test_interrupt_before_response_is_created(self):
        await self.send("input_audio_buffer.committed")
        self.api.send_json.assert_awaited_once_with({"type": "response.create"})
        await self.conversation.interrupt()
        await self.send("response.created", response={"id": "old"})
        self.api.send_json.assert_awaited_with({"type": "response.cancel", "response_id": "old"})
        await self.send("response.output_audio.delta", response_id="old", item_id="audio", delta="AAAA")
        await self.send("response.done", response={"id": "old", "status": "cancelled", "output": []})
        self.assertTrue(self.conversation.audio.empty())
        self.assertFalse(self.device.turn_busy())
        await self.send("input_audio_buffer.committed")
        await self.send("response.created", response={"id": "next"})
        await self.send("response.output_audio.delta", response_id="next", item_id="new-audio", delta="AAAA")
        self.assertEqual(self.conversation.audio.get_nowait(), ("new-audio", bytes(3), False))

    async def test_old_response_cannot_release_a_new_turn(self):
        for committed_first in (True, False):
            self.api.send_json.reset_mock()
            await self.send("response.created", response={"id": "old"})
            await self.send("input_audio_buffer.speech_started")
            if committed_first:
                await self.send("input_audio_buffer.committed")
            old = {"id": "old", "status": "completed", "output": []}
            await self.send("response.done", response=old)
            self.conversation.audio.get_nowait()  # the old reply's stop has reached the player
            self.assertTrue(self.device.turn_busy())
            if not committed_first:
                self.api.send_json.assert_not_awaited()
                await self.send("input_audio_buffer.committed")
            self.api.send_json.assert_awaited_once_with({"type": "response.create"})
            await self.send("response.created", response={"id": "new"})
            await self.send("response.done", response=old)
            self.assertTrue(self.device.turn_busy())
            await self.send("response.done", response={"id": "new", "status": "completed", "output": []})
            self.conversation.audio.get_nowait()
            self.assertFalse(self.device.turn_busy())


class PacingTest(unittest.IsolatedAsyncioTestCase):
    async def test_goodbye_waits_for_the_requested_reply(self):
        socket = mock.AsyncMock()
        device = Device(socket, {"version": 3}, "http://bridge/vision")
        device.goodbye = True
        pending = True
        device.turn_busy = lambda: pending
        with mock.patch("stackchan.device.GOODBYE", 0):
            watcher = asyncio.create_task(device.hang_up_when_quiet())
            await asyncio.sleep(0)
            socket.close.assert_not_awaited()
            pending = False
            await asyncio.wait_for(watcher, 2)
        socket.close.assert_awaited_once()

    async def test_audio_waits_for_speaking_and_resyncs_after_a_gap(self):
        loop = asyncio.get_running_loop()
        sent = []

        class Socket:
            closed = False

            async def send_json(self, data):
                sent.append((loop.time(), data["type"]))

            async def send_bytes(self, data):
                sent.append((loop.time(), "audio"))

        device = Device(Socket(), {"version": 3}, "http://bridge/xiaozhi/vision")
        await device.play(bytes(FRAME_BYTES * 2))
        (started, kind), (first_audio, _) = sent[:2]
        self.assertEqual(kind, "tts")
        # The device discards audio that arrives before it has switched to speaking.
        self.assertGreaterEqual(first_audio - started, Device.SETTLE - 0.01)
        await asyncio.sleep(2 * FRAME_MS / 1000 + 0.1)  # both frames have played; the device is quiet
        await device.play(bytes(FRAME_BYTES))
        # The quiet spell is not counted as playback, so truncation stays accurate.
        self.assertLessEqual(device.played_samples(), 2 * SAMPLES + RATE // 50)
        with self.assertLogs(level="INFO") as logs:
            await device.stop()
        self.assertIn("Speech paused 1 time(s)", logs.output[0])
