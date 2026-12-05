"""XiaoZhi-compatible HTTP and WebSocket endpoints. A backend turns each device session into a conversation."""

import asyncio
import hmac
import logging

from aiohttp import ClientError, WSMsgType, web
from yarl import URL

from .audio import notification_ogg
from .battery import PREMISES
from .device import Device
from .status import Robots, announce


def make_app(token, backend, admin=None):
    """backend provides mic_rate, visemes (whether it sends lip-sync cues) and async start(), stop(),
    session(device) and describe(). admin adds /admin."""
    cameras = {}
    robots = Robots()
    active = {}
    previous_complaints = {}
    preparing = set()

    def authorized(request):
        return hmac.compare_digest(request.headers.get("Authorization", "").encode(), f"Bearer {token}".encode())

    async def battery(request):
        if not authorized(request):
            raise web.HTTPUnauthorized()
        robot = request.headers.get("Device-Id")
        level = request.match_info["level"]
        if not robot or not level.isascii() or not level.isdigit() or len(level) > 2 or int(level) > 20:
            raise web.HTTPBadRequest()
        level = int(level)
        played = request.query.get("played")
        if played is not None and (not played.isascii() or not played.isdigit() or len(played) > 10):
            raise web.HTTPBadRequest()
        device = active.get(robot)

        def busy():
            return device and (device.speaking or device.goodbye or device.turn_busy()
                               or asyncio.get_running_loop().time() - device.active_at < 3)

        if robot in preparing or busy():
            raise web.HTTPConflict()
        preparing.add(robot)
        activity = device.active_at if device else None
        try:
            backend.prompts.reload()
            band = 5 if level <= 5 else 10 if level <= 10 else 20
            last, last_band, previous, candidate = previous_complaints.get(robot, (-1, None, None, None))
            # Older firmware sends only the level. Keep its premise across retries in the same band.
            delivery = int(played) if played is not None else last + (band != last_band)
            if delivery != last:
                previous = candidate if delivery == last + 1 else None
            previous = previous or ("(first reminder)" if delivery == 0 else "(unavailable)")
            facts = (f"Previous line to retire: {previous}\nBattery: {level} percent.\n"
                     f"New premise: {PREMISES[delivery % len(PREMISES)]}")
            async with asyncio.timeout(45):
                line, pcm = await backend.battery_speech(backend.prompts["system/low-battery"], facts, level)
                audio = await asyncio.to_thread(notification_ogg, pcm)
            if active.get(robot) is not device or busy() or (device and device.active_at != activity):
                raise web.HTTPConflict()
            previous_complaints[robot] = (delivery, band, previous, line)
            logging.info("Battery reminder at %s%%: %s", level, line)
            return web.Response(body=audio, content_type="audio/ogg", headers={"Cache-Control": "no-store"})
        except web.HTTPException:
            raise
        except Exception:
            logging.exception("Could not prepare battery reminder")
            raise web.HTTPServiceUnavailable() from None
        finally:
            preparing.discard(robot)

    async def bootstrap(request):
        if not hmac.compare_digest(request.match_info["token"].encode(), token.encode()):
            raise web.HTTPNotFound()
        return web.json_response({"websocket": {
            "url": f"ws://{request.host}/xiaozhi/ws", "version": 3, "token": token,
        }})

    async def connect(request):
        if not authorized(request):
            raise web.HTTPUnauthorized()
        ws = web.WebSocketResponse(max_msg_size=1024 * 1024)
        await ws.prepare(request)
        device = None
        try:
            message = await ws.receive(timeout=10)
            if message.type != WSMsgType.TEXT:
                raise ValueError("Expected a XiaoZhi hello")
            hello = message.json()
            if (hello.get("type") != "hello" or hello.get("transport") != "websocket"
                    or hello.get("audio_params", {}).get("format") != "opus"
                    or hello["audio_params"].get("channels", 1) != 1):
                raise ValueError("Expected a WebSocket hello with mono Opus audio")
            # Some device WebSocket clients omit the nondefault port from Host.
            host, port, *_ = request.transport.get_extra_info("sockname")
            vision_url = URL.build(scheme="http", host=host, port=port, path="/xiaozhi/vision")
            device = Device(ws, hello, str(vision_url), backend.mic_rate, request.headers.get("Device-Id"),
                            backend.visemes)
            cameras[device.session_id] = device.camera
            active[device.id] = device
            robots.connected(device)
            await device.hello()
            # Hanging up closes the socket, which ends the backend session. The watcher reads battery and Wi-Fi.
            helpers = [asyncio.create_task(device.hang_up_when_quiet()), asyncio.create_task(robots.watch(device))]
            try:
                await backend.session(device)
            finally:
                for task in helpers:
                    task.cancel()
        except (TimeoutError, ValueError, KeyError, ClientError, RuntimeError, OSError) as exc:
            logging.warning("Voice session ended: %s", exc)
            await ws.close(code=1011, message=b"Voice session failed; check the bridge log")
        finally:
            if device is not None:
                cameras.pop(device.session_id, None)
                robots.left(device)
                if active.get(device.id) is device:
                    del active[device.id]
            await ws.close()
        return ws

    async def upload_photo(request):
        camera = cameras.get(request.match_info["session"])
        if camera is None:
            raise web.HTTPNotFound()
        try:
            return await camera.upload(request)
        except web.HTTPException as exc:
            logging.warning("Camera upload rejected (HTTP %d)", exc.status)
            raise
        except TimeoutError:
            logging.warning("Camera upload timed out after receiving %d bytes", request.content.total_bytes)
            raise web.HTTPRequestTimeout() from None
        except ConnectionResetError:
            logging.warning("Device disconnected during photo upload after %d bytes", request.content.total_bytes)
            raise web.HTTPBadRequest(text="Incomplete camera upload") from None
        except ValueError:
            raise web.HTTPBadRequest(text="Invalid multipart upload") from None

    async def start(app):
        await backend.start()
        for item in await backend.describe():  # one line per part, as Home's Bridge block shows it
            announce(item)

    async def stop(app):
        await backend.stop()

    app = web.Application()
    app.on_startup.append(start)
    app.on_cleanup.append(stop)
    for method in ("GET", "POST"):
        app.router.add_route(method, "/xiaozhi/ota/{token}", bootstrap)
    app.router.add_get("/xiaozhi/ws", connect)
    app.router.add_get("/xiaozhi/battery/{level}", battery, allow_head=False)
    app.router.add_post("/xiaozhi/vision/{session}", upload_photo)
    if admin:
        admin.register(app, token, backend, robots)
    return app
