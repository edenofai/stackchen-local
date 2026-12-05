import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, call, patch

from stackchan.camera import CAMERA
from stackchan.realtime import Conversation
from stackchan.tools import HEAD, NATIVE_GESTURES, Toolbox


class GestureTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.device = SimpleNamespace(tools={HEAD, CAMERA, *NATIVE_GESTURES.values()}, read=AsyncMock(),
                                      rpc=AsyncMock(return_value={}))
        self.toolbox = Toolbox(self.device, {})

    def test_discovery(self):
        for capabilities in (set(), {HEAD}, set(NATIVE_GESTURES.values())):
            with self.subTest(capabilities=capabilities):
                self.device.tools = capabilities
                specs = {s["name"]: s["parameters"] for s in self.toolbox.specs()}
                self.assertEqual("look" in specs, HEAD in capabilities)
                for name, tool in NATIVE_GESTURES.items():
                    self.assertEqual(name in specs, tool in capabilities)
                    if name in specs:
                        self.assertEqual(specs[name]["required"], [])
                        self.assertEqual(specs[name]["properties"], {})

    async def test_native_discovery_and_completion(self):
        for name, tool in NATIVE_GESTURES.items():
            with self.subTest(name=name):
                self.device.tools = {tool}
                names = {s["name"] for s in self.toolbox.specs()}
                self.assertEqual(names & NATIVE_GESTURES.keys(), {name})
                self.device.read.reset_mock()
                self.device.read.side_effect = [{"state": "running"}, {"state": "running"}, {"state": "done"}]
                before = asyncio.get_running_loop().time()
                with patch("stackchan.tools.asyncio.sleep", new_callable=AsyncMock):
                    result, _ = await self.toolbox.call(name, "{}")
                    # The reply goes on once the robot starts the gesture; the head stays taken until it ends.
                    self.assertEqual(self.device.read.await_count, 1)
                    self.assertTrue(self.toolbox.head.locked())
                    await asyncio.gather(*self.toolbox.gestures)
                after = asyncio.get_running_loop().time()
                self.assertFalse(self.toolbox.head.locked())
                self.assertEqual(result, {"success": True})
                self.assertGreaterEqual(self.toolbox.head_still_at, before + self.toolbox.GESTURE_SETTLE)
                self.assertLessEqual(self.toolbox.head_still_at, after + self.toolbox.GESTURE_SETTLE)
                start, *polls = self.device.read.await_args_list
                self.assertEqual(start.args, (tool,))
                self.assertTrue(1 <= start.kwargs["id"] < 2**31)
                self.assertTrue(all(c.args == (tool,) and c.kwargs == {**start.kwargs, "action": "status"}
                                    for c in polls))
                self.device.rpc.assert_not_awaited()

    async def test_native_failure_settles_without_cancelling(self):
        self.toolbox.GESTURE_POLL, self.toolbox.HEAD_SETTLE = 0, 0.01
        before = asyncio.get_running_loop().time()
        self.device.read.side_effect = [{"state": "limited"}]  # refused at the start: the model hears why
        result, _ = await self.toolbox.call("nod", "{}")
        self.assertIn("limited", result["error"])
        self.device.read.side_effect = [{"state": "running"}, {"state": "missed_target"}]  # failed once under way
        result, _ = await self.toolbox.call("nod", "{}")
        self.assertEqual(result, {"success": True})
        with self.assertLogs(level="WARNING") as logs:
            await asyncio.gather(*self.toolbox.gestures)
        self.assertIn("missed_target", logs.output[0])
        self.assertGreaterEqual(self.toolbox.head_still_at, before + self.toolbox.HEAD_SETTLE)
        self.device.rpc.assert_not_awaited()

    async def test_native_cancellation_with_start_acknowledgement_pending(self):
        tool = NATIVE_GESTURES["shake_head"]
        started = asyncio.Event()
        async def pending(tool, **arguments):
            started.set()
            await asyncio.Future()
        self.device.read.side_effect = pending
        task = asyncio.create_task(self.toolbox.call("shake_head", "{}"))
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.device.rpc.assert_awaited_once_with("tools/call", {
            "name": tool, "arguments": {**self.device.read.await_args.kwargs, "action": "cancel"}}, wait_for_reply=False)

    async def test_native_timeout_cancels_the_gesture(self):
        tool = NATIVE_GESTURES["nod"]
        self.toolbox.GESTURE_TIMEOUT, self.toolbox.HEAD_SETTLE = 0.02, 0
        async def silent(tool, **arguments):
            await asyncio.Future()
        self.device.read.side_effect = silent  # never confirmed: the model hears it failed
        result, _ = await self.toolbox.call("nod", "{}")
        self.assertIn("did not acknowledge", result["error"])
        self.device.read.side_effect = None
        self.device.read.return_value = {"state": "running"}  # started but never finished: the reply goes on
        result, _ = await self.toolbox.call("nod", "{}")
        self.assertEqual(result, {"success": True})
        with self.assertLogs(level="WARNING"):
            await asyncio.gather(*self.toolbox.gestures)
        # Either way the robot is told to stop, in case the gesture is still running.
        starts = [c.kwargs for c in self.device.read.await_args_list if "action" not in c.kwargs]
        self.assertEqual(self.device.rpc.await_args_list, [
            call("tools/call", {"name": tool, "arguments": {**start, "action": "cancel"}}, wait_for_reply=False)
            for start in starts])

    async def test_gesture_waits_for_look_but_photo_does_not(self):
        # The firmware takes a photo once the head stops, but would cut a look short to start a gesture.
        clock = asyncio.get_running_loop().time
        reads = []
        def gesture(tool, **arguments):
            reads.append(clock())
            return {"state": "done"}
        self.device.read.side_effect = gesture
        self.device.camera = SimpleNamespace(take_photo=AsyncMock(return_value=b"jpeg"))
        self.toolbox.HEAD_SETTLE = 0.05
        await self.toolbox.call("look", '{"yaw":-20,"pitch":5}')
        still = self.toolbox.head_still_at
        _, photo = await self.toolbox.call("take_photo", "{}")
        self.assertTrue(photo)
        self.assertLess(clock(), still)
        result, _ = await self.toolbox.call("nod", "{}")
        self.assertEqual(result, {"success": True})
        self.assertGreaterEqual(reads[0], still - 0.001)

    async def test_invalid_arguments_and_missing_gestures_send_nothing(self):
        for tool in ("show_emotion", "end_conversation"):
            result, _ = await self.toolbox.call(tool, "[]")
            self.assertIn("error", result)
        for args in ('{"speed":"normal"}', '{"yaw":5}', '[]'):
            result, _ = await self.toolbox.call("nod", args)
            self.assertIn("error", result)
        self.device.tools = {HEAD}  # stock firmware: no gestures, and no fallback for them
        result, _ = await self.toolbox.call("nod", "{}")
        self.assertIn("error", result)
        self.device.read.assert_not_awaited()
        self.device.rpc.assert_not_awaited()

    async def test_realtime_abort_during_shake(self):
        moving = asyncio.Event()
        async def gesture(tool, **arguments):
            moving.set()
            return {"state": "running"}
        async def lookup(query):
            await asyncio.Future()  # a slow answer, which must not hold up the reader
        self.device.read.side_effect = gesture
        self.device.send = self.device.stop = AsyncMock()
        self.toolbox.search = lookup
        api = SimpleNamespace(send_json=AsyncMock())
        conversation = Conversation(self.device, api, self.toolbox)
        conversation.response_id = "reply"
        conversation.reply_in_flight = True
        calls = [{"call_id": "one", "name": "shake_head", "arguments": "{}"},
                 {"call_id": "two", "name": "look", "arguments": '{"yaw":-20,"pitch":5}'},
                 {"call_id": "three", "name": "search_web", "arguments": '{"query":"weather in Paris"}'}]
        async with asyncio.timeout(0.5):  # the queued look gives up without waiting for the shake to end
            task = asyncio.create_task(conversation.call_tools(calls))
            await moving.wait()
            await conversation.interrupt()
            self.assertFalse(await task)
        items = [c.args[0]["item"] for c in api.send_json.await_args_list if "item" in c.args[0]]
        # The shake had started, so its call had returned, and it runs to its end.
        self.assertEqual([(item["call_id"], json.loads(item["output"])) for item in items],
                         [("one", {"success": True}), *((c["call_id"], {"error": "Interrupted by the user"})
                                                        for c in calls[1:])])
        self.device.rpc.assert_not_awaited()  # nothing stopped the shake, and the look never started

    async def test_movements_and_photo_take_turns_in_order(self):
        log = []
        async def gesture(tool, **arguments):
            log.append((tool, arguments.get("action", "start")))
            return {"state": "done" if "action" in arguments else "running"}
        async def look(method, params):
            log.append(params["name"])
            return {}
        async def photo(rpc):
            log.append(CAMERA)
            return b"jpeg"
        async def face(kind, emotion):
            log.append(emotion)
        self.device.read.side_effect = gesture
        self.device.rpc.side_effect = look
        self.device.send = AsyncMock(side_effect=face)
        self.device.camera = SimpleNamespace(take_photo=AsyncMock(side_effect=photo))
        self.toolbox.GESTURE_POLL = self.toolbox.GESTURE_SETTLE = self.toolbox.HEAD_SETTLE = 0.01
        calls = [("nod", "{}"), ("look", '{"yaw":-20,"pitch":5}'), ("take_photo", "{}"), ("shake_head", "{}"),
                 ("show_emotion", '{"emotion":"happy"}')]
        async with asyncio.timeout(2):
            results = await asyncio.gather(*(self.toolbox.call(name, args) for name, args in calls))
            await asyncio.gather(*self.toolbox.gestures)  # the shake's call returned once it started
        self.assertFalse([result for result, _ in results if "error" in result])
        nod, shake = NATIVE_GESTURES["nod"], NATIVE_GESTURES["shake_head"]
        self.assertLess(log.index("happy"), log.index((nod, "status")))  # a face doesn't wait its turn
        self.assertEqual([entry for entry in log if entry != "happy"],
                         [(nod, "start"), (nod, "status"), HEAD, CAMERA, (shake, "start"), (shake, "status")])

    async def test_realtime_calls_run_together(self):
        moving, release = asyncio.Event(), asyncio.Event()
        async def gesture(tool, **arguments):
            moving.set()
            await release.wait()
            return {"state": "done"}
        self.device.read.side_effect = gesture
        self.device.send = AsyncMock()
        api = SimpleNamespace(send_json=AsyncMock())
        conversation = Conversation(self.device, api, self.toolbox)
        calls = [{"call_id": "nod", "name": "nod", "arguments": "{}"},
                 {"call_id": "face", "name": "show_emotion", "arguments": '{"emotion": "happy"}'}]
        async with asyncio.timeout(2):
            task = asyncio.create_task(conversation.call_tools(calls))
            await moving.wait()
            self.device.send.assert_awaited_once_with("llm", emotion="happy")  # the face changes mid-nod
            release.set()
            self.assertTrue(await task)
        items = [c.args[0]["item"] for c in api.send_json.await_args_list if "item" in c.args[0]]
        self.assertEqual([item["call_id"] for item in items], ["nod", "face"])  # results keep the model's order
        self.assertEqual(json.loads(items[0]["output"]), {"success": True})
