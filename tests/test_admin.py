import asyncio
import json
import logging
import os
import unittest
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from stackchan.admin import Admin
from stackchan.device import Device
from stackchan.server import make_app
from stackchan.settings import SettingsFile, settings
from stackchan.status import INFO, STATUS, Log, Robots, Terminal, announce, row
from stackchan.tools import HEAD, SEARCH_INSTRUCTIONS
from support import copy_settings, make_prompts


class Backend:
    mic_rate = 16000
    visemes = False

    async def start(self):
        pass

    async def stop(self):
        pass

    async def session(self, device):
        pass

    async def describe(self):
        return [row("Mode", "Test")]


class AdminTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.prompts = make_prompts(self)
        self.settings_file = copy_settings(self)
        self.log = Log()
        self.client = TestClient(TestServer(make_app("robot-secret", Backend(), Admin(
            self.prompts, SettingsFile(self.settings_file), log=self.log))))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def api(self, method, path, body=None, etag=None, token="robot-secret"):
        headers = {"Authorization": f"Bearer {token}", **({"If-Match": etag} if etag else {})}
        response = await self.client.request(method, path, json=body, headers=headers)
        return response.status, await response.json(), response.headers.get("ETag")

    async def test_page_is_open_but_the_api_needs_the_token(self):
        page = await self.client.get("/admin")
        self.assertEqual(page.status, 200)
        self.assertIn("<title>StackChan", await page.text())
        for path, kind in [("/admin/style.css", "text/css"), ("/admin/app.js", "text/javascript"),
                           ("/admin/banner.webp", "image/webp")]:
            asset = await self.client.get(path)
            self.assertEqual((asset.status, asset.content_type), (200, kind), path)
        self.assertEqual((await self.client.get("/admin/settings.py")).status, 404)
        for method, path in [("GET", "/admin/api/status"), ("GET", "/admin/api/prompts"),
                             ("PUT", "/admin/api/prompts/personality"),
                             ("GET", "/admin/api/preview"), ("GET", "/admin/api/settings"),
                             ("PUT", "/admin/api/settings"), ("GET", "/admin/api/models")]:
            for token in ("", "wrong"):
                self.assertEqual((await self.api(method, path, {}, token=token))[0], 401, (method, path, token))

    async def test_home_status(self):
        logger = logging.getLogger("stackchan.test-home")
        logger.addHandler(self.log)
        self.addCleanup(logger.removeHandler, self.log)
        logger.setLevel(logging.DEBUG)
        logger.debug("Not kept")
        logger.info("Heard (english): hello")
        status, body, _ = await self.api("GET", "/admin/api/status")
        self.assertEqual(status, 200)
        self.assertEqual(body["bridge"], [row("Mode", "Test")])  # settings.json gets a row only when it needs one
        self.assertEqual(body["robots"], [])
        self.assertLessEqual(body["started"], body["now"])
        self.assertEqual([(line["level"], line["text"]) for line in body["log"]], [("info", "Heard (english): hello")])

        logger.warning("Timed out waiting for the device camera")
        _, body, _ = await self.api("GET", f"/admin/api/status?after={body['log'][-1]['id']}")
        self.assertEqual([(line["level"], line["text"]) for line in body["log"]],
                         [("warning", "Timed out waiting for the device camera")])
        self.assertEqual((await self.api("GET", "/admin/api/status?after=x"))[0], 400)

        data = json.loads(self.settings_file.read_text(encoding="utf-8"))
        data["server"]["port"] += 1
        self.settings_file.write_text(json.dumps(data), encoding="utf-8")
        _, body, _ = await self.api("GET", "/admin/api/status")
        self.assertEqual(body["bridge"][-1], row("settings.json", "Changed since the bridge started",
                                                 "Restart the bridge to apply it", problem=True))

        self.settings_file.write_text("{", encoding="utf-8")  # broken by hand while the bridge runs
        status, body, _ = await self.api("GET", "/admin/api/settings")
        self.assertEqual(status, 500)
        self.assertTrue(body["error"].startswith("Can't read settings.json ("), body["error"])
        _, body, _ = await self.api("GET", "/admin/api/status")
        self.assertEqual(body["bridge"][-1]["value"], "Unreadable")

    async def test_edit_a_prompt(self):
        status, body, _ = await self.api("GET", "/admin/api/prompts")
        self.assertEqual(status, 200)
        catalog = {entry["name"]: entry for entry in body["prompts"]}
        self.assertEqual(list(catalog), ["personality", "system/spoken", "local/memory-summary", "system/low-battery"])
        personality = catalog["personality"]
        self.assertEqual((personality["text"], personality["file"]), ("Test prompt", "personality.md"))

        path = "/admin/api/prompts/personality"
        self.assertEqual((await self.api("PUT", path, {"text": "Be brief."}))[0], 428)  # no If-Match
        status, body, etag = await self.api("PUT", path, {"text": "Be brief."}, personality["etag"])
        self.assertEqual((status, body["etag"]), (200, etag))
        self.assertEqual(self.prompts.file("personality").read_text(encoding="utf-8"), "Be brief.\n")
        self.assertEqual(self.prompts["personality"], "Be brief.")
        self.assertEqual((await self.api("PUT", path, {"text": "Again."}, personality["etag"]))[0], 412)

        summary = catalog["local/memory-summary"]
        status, body, _ = await self.api("PUT", "/admin/api/prompts/local/memory-summary",
                                         {"text": "Summarize."}, summary["etag"])
        self.assertEqual(status, 400)
        self.assertEqual(body["errors"], [{"path": "local/memory-summary",
                                           "message": "Keep {messages}: StackChan fills it in."}])
        self.assertEqual((await self.api("PUT", "/admin/api/prompts/tools/show_emotion", {"text": "x"}, '"x"'))[0], 404)
        self.assertEqual((await self.api("PUT", path, {"words": "x"}, etag))[0], 400)

    async def test_preview_matches_each_backend(self):
        with mock.patch.dict(os.environ, {"TAVILY_API_KEY": ""}):
            status, local, _ = await self.api("GET", "/admin/api/preview?backend=local")
        self.assertEqual(status, 200)
        self.assertEqual((local["search"], local["search_available"]), (False, False))
        self.assertTrue(local["system"].startswith("Test prompt\n\n"))
        self.assertTrue(local["system"].endswith(self.prompts["system/spoken"]))
        self.assertNotIn(SEARCH_INSTRUCTIONS, local["system"])
        self.assertEqual([tool["name"] for tool in local["tools"]],
                         ["show_emotion", "end_conversation", "look", "nod", "shake_head", "take_photo"])

        _, realtime, _ = await self.api("GET", "/admin/api/preview?backend=realtime")
        self.assertTrue(realtime["search"])
        self.assertIn(SEARCH_INSTRUCTIONS, realtime["system"])
        self.assertNotIn(self.prompts["system/spoken"], realtime["system"])
        self.assertIn("search_web", [tool["name"] for tool in realtime["tools"]])
        _, quiet, _ = await self.api("GET", "/admin/api/preview?backend=realtime&search=0")
        self.assertNotIn("search_web", [tool["name"] for tool in quiet["tools"]])
        self.assertEqual((await self.api("GET", "/admin/api/preview?backend=other"))[0], 400)

    async def test_edit_settings(self):
        status, body, etag = await self.api("GET", "/admin/api/settings")
        self.assertEqual(status, 200)
        self.assertNotIn("$schema", body["data"])
        self.assertEqual(body["schema"]["title"], "StackChan settings")
        self.assertFalse(body["restart_needed"])
        data = body["data"]

        data["server"]["port"] = 12801
        data["realtime"]["voice"] = "cedar"
        data["speech"]["voices"]["french"] = "af_bella"
        status, body, _ = await self.api("PUT", "/admin/api/settings", {"data": data}, etag)
        self.assertEqual(status, 400)
        self.assertEqual(body["errors"], [{"path": "speech.voices.french", "message": "af_bella is not a French voice"}])

        data["speech"]["voices"]["french"] = "ff_siwis"
        status, body, new_etag = await self.api("PUT", "/admin/api/settings", {"data": data}, etag)
        self.assertEqual((status, body["etag"]), (200, new_etag))
        saved = json.loads(self.settings_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["$schema"], "./settings.schema.json")
        self.assertEqual((saved["server"]["port"], saved["realtime"]["voice"]), (12801, "cedar"))
        _, body, _ = await self.api("GET", "/admin/api/settings")
        self.assertTrue(body["restart_needed"])  # the running bridge still has the old values
        self.assertEqual((await self.api("PUT", "/admin/api/settings", {"data": data}, etag))[0], 412)

    async def test_speech_bubble_in_older_settings(self):
        self.enterContext(mock.patch.object(settings.speech, "show_speech_bubble", False))
        data = json.loads(self.settings_file.read_text(encoding="utf-8"))
        data["speech"].pop("show_speech_bubble", None)
        self.settings_file.write_text(json.dumps(data), encoding="utf-8")
        path = "/admin/api/settings"
        _, body, tag = await self.api("GET", path)
        self.assertIs(body["data"]["speech"]["show_speech_bubble"], False)
        self.assertFalse(body["restart_needed"])
        for enabled in (True, False):
            body["data"]["speech"]["show_speech_bubble"] = enabled
            self.assertEqual((await self.api("PUT", path, {"data": body["data"]}, tag))[0], 200)
            _, body, tag = await self.api("GET", path)
            self.assertIs(body["data"]["speech"]["show_speech_bubble"], enabled)
            self.assertIs(body["restart_needed"], enabled)

    async def test_lmstudio_models(self):
        async def models(request):
            return web.json_response({"data": [
                {"id": "qwen/qwen3.6-35b-a3b:2", "type": "vlm", "state": "loaded", "capabilities": ["tool_use"]},
                {"id": "qwen/qwen3.6-35b-a3b", "type": "vlm", "state": "not-loaded", "capabilities": ["tool_use"]},
                {"id": "plain-llm", "type": "llm", "state": "not-loaded"},
                {"id": "text-embedding-nomic-embed-text-v1.5", "type": "embeddings", "state": "not-loaded"}]})

        server = web.Application()
        server.router.add_get("/api/v0/models", models)
        lmstudio = TestServer(server)
        await lmstudio.start_server()
        self.addAsyncCleanup(lmstudio.close)
        url = str(lmstudio.make_url("")).rstrip("/")
        for admin in (Admin(self.prompts, SettingsFile(self.settings_file), url),
                      Admin(self.prompts, SettingsFile(self.settings_file), "http://127.0.0.1:9")):
            client = TestClient(TestServer(make_app("robot-secret", Backend(), admin)))
            await client.start_server()
            self.addAsyncCleanup(client.close)
            response = await client.get("/admin/api/models", headers={"Authorization": "Bearer robot-secret"})
            self.assertEqual(response.status, 200)
            body = await response.json()
            if admin.lmstudio_url == url:  # one entry per model, embeddings left out
                self.assertEqual(body, {"models": [
                    {"id": "qwen/qwen3.6-35b-a3b", "loaded": True, "vision": True, "tools": True},
                    {"id": "plain-llm", "loaded": False, "vision": False, "tools": False}]})
            else:  # LM Studio is not running: the page explains instead of failing
                self.assertEqual(body["models"], [])
                self.assertIn("LM Studio is not answering at http://127.0.0.1:9", body["error"])


class StartupLinesTest(unittest.IsolatedAsyncioTestCase):
    async def test_every_part_reports_in_one_format(self):
        with self.assertLogs(level="INFO") as logs:
            client = TestClient(TestServer(make_app("robot-secret", Backend())))
            await client.start_server()
            await client.close()
            announce(row("Language model", "qwen", "LM Studio isn't answering", problem=True))
        self.assertEqual([line for line in logs.output if ":root:" in line],  # asyncio notes the server closing
                         ["INFO:root:Mode: Test", "WARNING:root:Language model: qwen — LM Studio isn't answering"])

    def test_terminal_colors(self):
        def line(level, color=True):
            return Terminal(color).format(logging.makeLogRecord(
                {"levelno": level, "levelname": logging.getLevelName(level), "msg": "Hi"}))
        self.assertEqual(line(logging.INFO), "INFO Hi")
        self.assertEqual(line(logging.WARNING), "\033[33mWARNING Hi\033[0m")  # yellow
        self.assertEqual(line(logging.ERROR), "\033[31mERROR Hi\033[0m")  # red
        self.assertEqual(line(logging.ERROR, color=False), "ERROR Hi")


class RobotsTest(unittest.IsolatedAsyncioTestCase):
    async def test_reads_what_the_firmware_reports(self):
        reports = {
            STATUS: {"audio_speaker": {"volume": 70}, "screen": {"brightness": 80},
                     "battery": {"level": 78, "charging": True},
                     "network": {"type": "wifi", "ssid": "Home", "signal": "strong"}, "chip": {"temperature": 41.6}},
            INFO: {"mac_address": "7c:4f:ad:af:51:b0", "application": {"name": "xiaozhi", "version": "2.5.2"},
                   "board": {"name": "m5stack-stack-chan", "ip": "192.168.1.30", "rssi": -52}},
        }
        calls = []

        async def rpc(method, params, timeout=5):
            calls.append((method, params["name"]))
            return {"content": [{"type": "text", "text": json.dumps(reports[params["name"]])}], "isError": False}

        robots = Robots()
        device = Device(None, {"version": 3}, "http://bridge/xiaozhi/vision", device_id="7c:4f:ad:af:51:b0")
        device.rpc, device.tools = rpc, {STATUS, HEAD}
        robots.connected(device)
        watch = asyncio.create_task(robots.watch(device))
        await asyncio.sleep(0)
        self.assertEqual(calls, [])  # nothing is read before the robot's tools are known
        device.discovered.set()
        for _ in range(5):
            await asyncio.sleep(0)
        watch.cancel()
        self.assertEqual(calls, [("tools/call", INFO), ("tools/call", STATUS)])
        [robot] = robots.report()
        self.assertTrue(robot["connected"])
        self.assertEqual({key: robot[key] for key in ("id", "firmware", "board", "ip", "battery", "charging", "volume",
                                                     "wifi", "signal", "temperature", "tools", "reports")}, {
            "id": "7c:4f:ad:af:51:b0", "firmware": "2.5.2", "board": "m5stack-stack-chan", "ip": "192.168.1.30",
            "battery": 78, "charging": True, "volume": 70, "wifi": "Home", "signal": "strong", "temperature": 41.6,
            "tools": ["head"], "reports": True})

        robots.left(device)
        [robot] = robots.report()
        self.assertFalse(robot["connected"])
        self.assertEqual(robot["battery"], 78)  # the last reading stays for Home
        self.assertNotIn("session", robot)

    async def test_other_firmware_is_left_alone(self):
        robots = Robots()
        device = Device(None, {"version": 3}, "http://bridge/xiaozhi/vision")
        device.rpc = mock.AsyncMock()
        robots.connected(device)
        device.discovered.set()
        await robots.watch(device)  # returns at once: no self.get_device_status to call
        device.rpc.assert_not_called()
        self.assertEqual(robots.report()[0]["reports"], False)


if __name__ == "__main__":
    unittest.main()
