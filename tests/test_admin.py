import json
import os
import unittest
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

from stackchan.admin import Admin
from stackchan.prompts import REGISTRY
from stackchan.server import make_app
from stackchan.settings import SettingsFile
from support import copy_settings, make_prompts


class Backend:
    mic_rate = 16000

    async def start(self):
        pass

    async def stop(self):
        pass

    async def session(self, device):
        pass


class AdminTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.prompts = make_prompts(self)
        self.settings_file = copy_settings(self)
        self.client = TestClient(TestServer(make_app("robot-secret", Backend(),
                                                     Admin(self.prompts, SettingsFile(self.settings_file)))))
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
        for method, path in [("GET", "/admin/api/prompts"), ("PUT", "/admin/api/prompts/personality"),
                             ("GET", "/admin/api/preview"), ("GET", "/admin/api/settings"),
                             ("PUT", "/admin/api/settings")]:
            for token in ("", "wrong"):
                self.assertEqual((await self.api(method, path, {}, token=token))[0], 401, (method, path, token))

    async def test_edit_a_prompt(self):
        status, body, _ = await self.api("GET", "/admin/api/prompts")
        self.assertEqual(status, 200)
        catalog = {entry["name"]: entry for entry in body["prompts"]}
        self.assertEqual(list(catalog), list(REGISTRY))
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
        self.assertEqual((await self.api("PUT", "/admin/api/prompts/nope", {"text": "x"}, '"x"'))[0], 404)
        self.assertEqual((await self.api("PUT", path, {"words": "x"}, etag))[0], 400)

    async def test_preview_matches_each_backend(self):
        with mock.patch.dict(os.environ, {"TAVILY_API_KEY": ""}):
            status, local, _ = await self.api("GET", "/admin/api/preview?backend=local")
        self.assertEqual(status, 200)
        self.assertEqual((local["search"], local["search_available"]), (False, False))
        self.assertTrue(local["system"].startswith("Test prompt\n\n"))
        self.assertTrue(local["system"].endswith(self.prompts["system/spoken"]))
        self.assertNotIn(self.prompts["system/search"], local["system"])
        self.assertEqual([tool["name"] for tool in local["tools"]],
                         ["show_emotion", "end_conversation", "look", "take_photo"])

        _, realtime, _ = await self.api("GET", "/admin/api/preview?backend=realtime")
        self.assertTrue(realtime["search"])
        self.assertIn(self.prompts["system/search"], realtime["system"])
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
        data["realtime"]["web_search"]["timeout_s"] = -1
        data["local"]["summary"]["keep_messages"] = 1
        status, body, _ = await self.api("PUT", "/admin/api/settings", {"data": data}, etag)
        self.assertEqual(status, 400)
        self.assertEqual({error["path"] for error in body["errors"]},
                         {"realtime.web_search.timeout_s", "local.summary.keep_messages"})

        data["realtime"]["web_search"]["timeout_s"] = 30
        data["local"]["summary"]["keep_messages"] = 20
        status, body, new_etag = await self.api("PUT", "/admin/api/settings", {"data": data}, etag)
        self.assertEqual((status, body["etag"]), (200, new_etag))
        saved = json.loads(self.settings_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["$schema"], "./settings.schema.json")
        self.assertEqual((saved["server"]["port"], saved["realtime"]["web_search"]["timeout_s"]), (12801, 30.0))
        _, body, _ = await self.api("GET", "/admin/api/settings")
        self.assertTrue(body["restart_needed"])  # the running bridge still has the old values
        self.assertEqual((await self.api("PUT", "/admin/api/settings", {"data": data}, etag))[0], 412)


if __name__ == "__main__":
    unittest.main()
