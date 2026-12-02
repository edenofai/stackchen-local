"""Local StackChan voice bridge."""

import argparse
import hmac
import logging
import os
from functools import partial
from pathlib import Path

from aiohttp import ClientError, ClientSession, ClientTimeout, WSMsgType, web
from yarl import URL

from .agent import Conversation, INSTRUCTIONS, MODEL
from .search import web_search


def make_app(key, token, model, instructions, api_url="wss://api.openai.com/v1/realtime",
             responses_url="https://api.openai.com/v1/responses"):
    cameras = {}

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

    async def bootstrap(request):
        if not hmac.compare_digest(request.match_info["token"].encode(), token.encode()):
            raise web.HTTPNotFound()
        return web.json_response({"websocket": {
            "url": f"ws://{request.host}/xiaozhi/ws", "version": 3, "token": token,
        }})

    async def connect(request):
        auth = request.headers.get("Authorization", "")
        if not hmac.compare_digest(auth.encode(), f"Bearer {token}".encode()):
            raise web.HTTPUnauthorized()
        device = web.WebSocketResponse(max_msg_size=1024 * 1024)
        await device.prepare(request)
        conversation = None
        try:
            message = await device.receive(timeout=10)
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
            if request.url.port != port:
                logging.info("Using bridge port %d for camera uploads (device Host implied port %d)",
                             port, request.url.port)
            conversation = Conversation(device, hello, str(vision_url))
            cameras[conversation.session_id] = conversation.camera
            await conversation.hello()
            timeout = ClientTimeout(total=None, sock_connect=15)
            async with ClientSession(timeout=timeout) as client:
                async with client.ws_connect(api_url, params={"model": model},
                                             headers={"Authorization": f"Bearer {key}"}) as api:
                    logging.info("Device connected to %s", model)
                    await conversation.run(api, instructions, partial(web_search, client, responses_url, key))
        except (TimeoutError, ValueError, KeyError, ClientError, RuntimeError, OSError) as exc:
            logging.warning("Voice session ended: %s", exc)
            await device.close(code=1011, message=b"Voice session failed; check the bridge log")
        finally:
            if conversation is not None:
                cameras.pop(conversation.session_id, None)
            await device.close()
        return device

    app = web.Application()
    for method in ("GET", "POST"):
        app.router.add_route(method, "/xiaozhi/ota/{token}", bootstrap)
    app.router.add_get("/xiaozhi/ws", connect)
    app.router.add_post("/xiaozhi/vision/{session}", upload_photo)
    return app


def main():
    parser = argparse.ArgumentParser(description="Run the StackChan OpenAI Realtime bridge.")
    parser.add_argument("--host", default="0.0.0.0", help="listen address (default: all LAN interfaces)")
    parser.add_argument("--port", type=int, default=12800)
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--instructions-file", type=Path, help="UTF-8 personality and behavior prompt")
    args = parser.parse_args()
    key = os.environ.get("OPENAI_API_KEY")
    token = os.environ.get("STACKCHAN_TOKEN")
    if not key or not token:
        parser.error("Set OPENAI_API_KEY and STACKCHAN_TOKEN. See README.md for setup.")
    if not all(c.isascii() and (c.isalnum() or c in "-_") for c in token):
        parser.error("Use a URL-safe STACKCHAN_TOKEN (letters, digits, _ or -).")
    prompt = args.instructions_file.read_text(encoding="utf-8") if args.instructions_file else INSTRUCTIONS
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    web.run_app(make_app(key, token, args.model, prompt), host=args.host, port=args.port, access_log=None)
