"""The /admin page: edit prompts and settings in a browser. Its API takes the robot's token as a bearer token."""

import hmac
import json
import os
import time
from pathlib import Path

from aiohttp import ClientError, web

from . import lmstudio
from .prompts import REGISTRY
from .settings import Conflict, Invalid, SettingsFile, schema, settings
from .status import Log, row
from .tools import NATIVE_GESTURES, Toolbox, system_prompt


WEB = Path(__file__).with_name("web")
# The README's banner, served from the project folder; the page hides it when it is missing.
BANNER = Path(__file__).resolve().parents[2] / "docs" / "banners" / "pocket-kaiju-hero.webp"
FILES = {"style.css": (WEB / "style.css", "text/css"), "app.js": (WEB / "app.js", "text/javascript"),
         "banner.webp": (BANNER, "image/webp")}


class Admin:
    def __init__(self, prompts, settings_file=None, lmstudio_url=lmstudio.URL, log=None):
        self.prompts = prompts
        self.settings_file = settings_file or SettingsFile()
        self.lmstudio_url = lmstudio_url
        self.log = log or Log()  # main() also hands it every log record
        self.started = time.time()
        self.backend = self.robots = None

    def register(self, app, token, backend=None, robots=None):
        self.backend, self.robots = backend, robots
        expected = f"Bearer {token}".encode()

        def authorize(handler):
            async def checked(request):
                if not hmac.compare_digest(request.headers.get("Authorization", "").encode(), expected):
                    raise web.HTTPUnauthorized(text=json.dumps({"error": "Wrong or missing token"}),
                                               content_type="application/json")
                return await handler(request)
            return checked

        app.router.add_get("/admin", self.page)
        app.router.add_get("/admin/", self.page)
        for name in FILES:
            app.router.add_get(f"/admin/{name}", self.asset)
        app.router.add_get("/admin/api/status", authorize(self.status))
        app.router.add_get("/admin/api/prompts", authorize(self.list_prompts))
        app.router.add_put("/admin/api/prompts/{name:.+}", authorize(self.save_prompt))
        app.router.add_get("/admin/api/preview", authorize(self.preview))
        app.router.add_get("/admin/api/settings", authorize(self.read_settings))
        app.router.add_put("/admin/api/settings", authorize(self.save_settings))
        app.router.add_get("/admin/api/models", authorize(self.models))

    async def page(self, request):
        return web.FileResponse(WEB / "index.html", headers={"Cache-Control": "no-cache"})

    async def asset(self, request):
        file, kind = FILES[request.path.rsplit("/", 1)[-1]]
        if not file.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(file, headers={"Content-Type": kind, "Cache-Control": "no-cache"})

    async def status(self, request):
        """Home: the running bridge, the robots it has seen, and the log lines numbered above ?after=."""
        try:
            after = int(request.query.get("after", "0"))
        except ValueError:
            return problem(400, "after must be a log line number")
        bridge = [*(await self.backend.describe() if self.backend else []), *self.settings_rows()]
        return web.json_response({"now": time.time(), "started": self.started, "bridge": bridge,
                                  "robots": self.robots.report() if self.robots else [],
                                  "log": self.log.since(after)})

    def settings_rows(self):
        """A warning row when settings.json differs from what the bridge runs with, else no row."""
        try:
            data, _ = self.settings_file.read()
        except (OSError, ValueError):
            return [row("settings.json", "Unreadable", "Fix it before the bridge next starts", problem=True)]
        if data != settings.model_dump(mode="json"):
            return [row("settings.json", "Changed since the bridge started", "Restart the bridge to apply it",
                        problem=True)]
        return []

    async def list_prompts(self, request):
        return web.json_response({"prompts": self.prompts.catalog()})

    async def save_prompt(self, request):
        name = request.match_info["name"]
        if name not in REGISTRY:
            raise web.HTTPNotFound(text=json.dumps({"error": f"No prompt named {name}"}),
                                   content_type="application/json")
        body = await json_body(request)
        if not isinstance(body.get("text"), str):
            return problem(400, "Send the prompt as {\"text\": ...}")
        return saved(lambda if_match: self.prompts.save(name, body["text"], if_match), request)

    async def preview(self, request):
        """The system prompt and tools a backend sends, from the saved prompts, for a robot with the Saga patch."""
        backend = request.query.get("backend", "local")
        if backend not in ("local", "realtime"):
            return problem(400, "backend must be local or realtime")
        has_search = backend == "realtime" or bool(os.environ.get("TAVILY_API_KEY"))
        search = request.query.get("search", "1" if has_search else "0") == "1"
        self.prompts.reload()
        return web.json_response({
            "backend": backend, "search": search, "search_available": has_search,
            "system": system_prompt(self.prompts, search, spoken=backend == "local"),
            "tools": Toolbox.tool_specs(search, head=True, camera=True, native_tools=NATIVE_GESTURES.values()),
        })

    async def read_settings(self, request):
        try:
            data, tag = self.settings_file.read()
        except (OSError, ValueError) as exc:
            return problem(500, f"Can't read settings.json ({exc}). Fix the file, then try again.")
        running = settings.model_dump(mode="json")
        return web.json_response({"data": data, "schema": schema(), "restart_needed": data != running},
                                 headers={"ETag": tag})

    async def save_settings(self, request):
        body = await json_body(request)
        if not isinstance(body.get("data"), dict):
            return problem(400, "Send the settings as {\"data\": {...}}")
        return saved(lambda if_match: self.settings_file.save(body["data"], if_match), request)

    async def models(self, request):
        """LM Studio's chat models, for the local model dropdown."""
        try:
            listed = await lmstudio.models(self.lmstudio_url, timeout=3)
        except (ClientError, TimeoutError, ValueError, KeyError):
            return web.json_response({"models": [], "error": f"LM Studio is not answering at {self.lmstudio_url}. "
                                                            "Start its server, then reload this page."})
        return web.json_response({"models": lmstudio.catalog(listed)})


async def json_body(request):
    try:
        body = await request.json()
    except ValueError:
        raise web.HTTPBadRequest(text=json.dumps({"error": "Send JSON"}), content_type="application/json") from None
    return body if isinstance(body, dict) else {}


def problem(status, error, **fields):
    return web.json_response({"error": error, **fields}, status=status)


def saved(save, request):
    """Run save(if_match) under HTTP's optimistic concurrency: 428 without If-Match, 412 if the file moved on."""
    if_match = request.headers.get("If-Match")
    if not if_match:
        return problem(428, "Send If-Match with the ETag you last read")
    try:
        tag = save(if_match)
    except Invalid as exc:
        return problem(400, "Not saved: fix the highlighted fields", errors=exc.errors)
    except Conflict:
        return problem(412, "The file changed since you opened it")
    return web.json_response({"etag": tag}, headers={"ETag": tag})
