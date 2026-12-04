import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from stackchan.camera import CAMERA
from stackchan.realtime import Conversation
from stackchan.tools import HEAD, NATIVE_GESTURES, Toolbox


READ_HEAD = "self.robot.get_head_angles"


class GestureTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.device = SimpleNamespace(tools={HEAD, READ_HEAD, CAMERA}, read=AsyncMock(), rpc=AsyncMock(return_value={}))
        self.toolbox = Toolbox(self.device, {})

    def test_discovery(self):
        for capabilities in (set(), {READ_HEAD}, {HEAD}, {HEAD, READ_HEAD}):
            with self.subTest(capabilities=capabilities):
                self.device.tools = capabilities
                specs = {s["name"]: s["parameters"] for s in self.toolbox.specs()}
                self.assertEqual("look" in specs, HEAD in capabilities)
                for name in ("nod", "shake_head"):
                    self.assertEqual(name in specs, capabilities == {HEAD, READ_HEAD})
                    if name in specs:
                        self.assertEqual(specs[name]["required"], [])
                        self.assertEqual(specs[name]["properties"], {})

    async def test_motion_from_current_angle(self):
        cases = [("nod", "pitch", 5, [13, 5] * 3), ("nod", "pitch", 85, [77, 85] * 3),
                 ("nod", "pitch", 0, [13, 5] * 3),  # stock home lies below the bridge's pitch limit
                 ("shake_head", "yaw", -20, [-28, -12] * 3 + [-20]),
                 ("shake_head", "yaw", 128, [120, 128] * 3), ("shake_head", "yaw", -128, [-120, -128] * 3)]
        for gesture, axis, start, expected in cases:
            with self.subTest(gesture=gesture, start=start), patch("stackchan.tools.asyncio.sleep", new_callable=AsyncMock):
                self.device.read.side_effect = [{axis: n} for n in [start, *expected]]
                self.device.rpc.reset_mock()
                result, _ = await self.toolbox.call(gesture, "{}")
                self.assertTrue(result.get("success"), result)
                self.device.read.assert_awaited_with(READ_HEAD)
                self.assertEqual([c.args for c in self.device.rpc.await_args_list],
                                 [("tools/call", {"name": HEAD, "arguments": {axis: n, "speed": 1000}}) for n in expected])

    async def test_native_discovery_and_completion(self):
        for name, tool in NATIVE_GESTURES.items():
            with self.subTest(name=name):
                self.device.tools = {tool}
                names = {s["name"] for s in self.toolbox.specs()}
                self.assertEqual(names & NATIVE_GESTURES.keys(), {name})
                self.device.tools.update({HEAD, READ_HEAD})
                self.device.read.reset_mock()
                self.device.read.side_effect = [{"state": "running"}, {"state": "running"}, {"state": "done"}]
                before = asyncio.get_running_loop().time()
                with patch("stackchan.tools.asyncio.sleep", new_callable=AsyncMock):
                    result, _ = await self.toolbox.call(name, "{}")
                after = asyncio.get_running_loop().time()
                self.assertEqual(result, {"success": True})
                self.assertGreaterEqual(self.toolbox.head_still_at, before + self.toolbox.GESTURE_SETTLE)
                self.assertLessEqual(self.toolbox.head_still_at, after + self.toolbox.GESTURE_SETTLE)
                start, *polls = self.device.read.await_args_list
                self.assertEqual(start.args, (tool,))
                self.assertTrue(1 <= start.kwargs["id"] < 2**31)
                self.assertTrue(all(c.args == (tool,) and c.kwargs == {**start.kwargs, "action": "status"}
                                    for c in polls))
                self.device.rpc.assert_not_awaited()

    async def test_native_failure_does_not_replay_on_stock_path(self):
        tool = NATIVE_GESTURES["nod"]
        self.device.tools.add(tool)
        self.device.read.side_effect = [{"state": "running"}, {"state": "missed_target"}]
        self.toolbox.GESTURE_POLL = 0
        before = asyncio.get_running_loop().time()
        result, _ = await self.toolbox.call("nod", "{}")
        self.assertIn("missed_target", result["error"])
        self.assertGreaterEqual(self.toolbox.head_still_at, before + self.toolbox.HEAD_SETTLE)
        self.device.rpc.assert_not_awaited()

    async def test_native_cancellation_with_start_acknowledgement_pending(self):
        tool = NATIVE_GESTURES["shake_head"]
        self.device.tools.add(tool)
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

    async def test_native_interruption_and_timeout_cancel_only_the_started_gesture(self):
        tool = NATIVE_GESTURES["nod"]
        self.device.tools.add(tool)
        self.device.read.return_value = {"state": "running"}
        self.toolbox.HEAD_SETTLE = 0
        self.toolbox.GESTURE_TIMEOUT = 0.02
        for interrupt in (True, False):
            with self.subTest(interrupt=interrupt):
                self.device.read.reset_mock()
                self.device.rpc.reset_mock()
                result, _ = await self.toolbox.call("nod", "{}", interrupted=lambda: interrupt and self.device.read.await_count > 0)
                self.assertIn("error", result)
                self.device.rpc.assert_awaited_once_with("tools/call", {
                    "name": tool, "arguments": {**self.device.read.await_args_list[0].kwargs, "action": "cancel"}},
                    wait_for_reply=False)

    async def test_nod_requires_distinct_positions_before_reversing(self):
        # Each stroke reports a position 3° short before it reaches the 2° tolerance.
        positions = [5] + [10, 11, 8, 7] * 3
        self.device.read.side_effect = [{"pitch": angle} for angle in positions]
        with patch("stackchan.tools.asyncio.sleep", new_callable=AsyncMock):
            result, _ = await self.toolbox.call("nod", "{}")
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self.device.read.await_count, len(positions))

    async def test_stuck_head_stops_before_reversing(self):
        self.device.read.return_value = {"yaw": 0, "pitch": 14}
        self.toolbox.GESTURE_TIMEOUT = 0.04
        self.toolbox.GESTURE_POLL = 0.005
        result, _ = await self.toolbox.call("nod", "{}")
        self.assertIn("error", result)
        self.device.rpc.assert_awaited_once()
        self.assertGreater(self.device.read.await_count, 2)

    async def test_failed_move_stops_sequence(self):
        self.device.read.return_value = {"yaw": 0, "pitch": 5}
        self.device.rpc.return_value = {"isError": True, "content": [{"type": "text", "text": "servo busy"}]}
        result, _ = await self.toolbox.call("shake_head", "{}")
        self.assertIn("error", result)
        self.device.rpc.assert_awaited_once()

    async def test_gesture_waits_for_look_and_photo_waits_for_return(self):
        clock = asyncio.get_running_loop().time
        moves, reads = [], []
        angles = {"yaw": -20, "pitch": 5}
        def moved(method, params):
            moves.append(clock())
            angles.update(params["arguments"])
            return {}
        def pose(tool):
            reads.append(clock())
            return angles
        def capture(rpc):
            self.assertGreaterEqual(clock() - moves[-1], self.toolbox.HEAD_SETTLE - 0.001)
            return b"jpeg"
        self.device.rpc.side_effect = moved
        self.device.read.side_effect = pose
        self.device.camera = SimpleNamespace(take_photo=AsyncMock(side_effect=capture))
        self.toolbox.HEAD_SETTLE = 0.04
        await self.toolbox.call("look", '{"yaw":-20,"pitch":5}')
        self.toolbox.GESTURE_POLL = 0.005
        result, _ = await self.toolbox.call("nod", "{}")
        self.assertTrue(result.get("success"), result)
        _, photo = await self.toolbox.call("take_photo", "{}")
        self.assertTrue(photo)
        self.assertGreaterEqual(reads[0] - moves[0], self.toolbox.HEAD_SETTLE - 0.001)

    async def test_invalid_arguments_and_pose_send_no_moves(self):
        for args in ('{"speed":"normal"}', '{"yaw":5}', '[]'):
            result, _ = await self.toolbox.call("nod", args)
            self.assertIn("error", result)
        self.device.read.assert_not_awaited()
        self.device.read.return_value = {"pitch": True}
        result, _ = await self.toolbox.call("nod", "{}")
        self.assertIn("error", result)
        self.device.rpc.assert_not_awaited()

    async def test_realtime_abort_during_shake(self):
        moving = asyncio.Event()
        async def move(method, params):
            moving.set()
            return {}
        self.device.read.return_value = {"yaw": 0, "pitch": 5}
        self.device.rpc.side_effect = move
        self.device.stop = AsyncMock()
        api = SimpleNamespace(send_json=AsyncMock())
        conversation = Conversation(self.device, api, self.toolbox)
        conversation.response_id = "reply"
        calls = [{"call_id": "one", "name": "shake_head", "arguments": "{}"}]
        async with asyncio.timeout(2):
            task = asyncio.create_task(conversation.call_tools("reply", calls))
            await moving.wait()
            await conversation.interrupt()
            self.assertFalse(await task)
        item = api.send_json.await_args.args[0]["item"]
        self.assertIn("error", json.loads(item["output"]))
        self.device.rpc.assert_awaited_once()

    async def test_realtime_calls_run_together(self):
        angles, moving, release = {"yaw": 0, "pitch": 30}, asyncio.Event(), asyncio.Event()
        async def move(method, params):
            moving.set()
            await release.wait()
            angles.update({k: v for k, v in params["arguments"].items() if k in angles})
            return {}
        self.device.read.side_effect = lambda tool: dict(angles)
        self.device.rpc.side_effect = move
        self.device.send = AsyncMock()
        api = SimpleNamespace(send_json=AsyncMock())
        conversation = Conversation(self.device, api, self.toolbox)
        calls = [{"call_id": "nod", "name": "nod", "arguments": "{}"},
                 {"call_id": "face", "name": "show_emotion", "arguments": '{"emotion": "happy"}'}]
        async with asyncio.timeout(2):
            with patch.object(Toolbox, "GESTURE_POLL", 0.01):
                task = asyncio.create_task(conversation.call_tools("reply", calls))
                await moving.wait()
                self.device.send.assert_awaited_once_with("llm", emotion="happy")  # the face changes mid-nod
                release.set()
                self.assertTrue(await task)
        items = [c.args[0]["item"] for c in api.send_json.await_args_list if "item" in c.args[0]]
        self.assertEqual([item["call_id"] for item in items], ["nod", "face"])  # results keep the model's order
        self.assertTrue(json.loads(items[0]["output"])["success"])
