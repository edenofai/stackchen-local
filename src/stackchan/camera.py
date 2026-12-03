"""Receive the single JPEG uploaded by a factory camera tool call."""

import asyncio
import hmac
import logging
import secrets
from dataclasses import dataclass, field

from aiohttp import BodyPartReader, web


CAMERA = "self.camera.take_photo"
MAX_JPEG = 1024 * 1024


@dataclass
class Capture:
    # The firmware echoes its "question" in the multipart upload. An opaque ID
    # pairs late uploads with the right call without sending speech to the robot.
    id: str = field(default_factory=lambda: secrets.token_hex(16))
    jpeg: bytes | None = None


class Camera:
    CAPTURE_TIMEOUT = 35  # seconds for the robot to take and upload one photo
    UPLOAD_TIMEOUT = 25  # seconds for the upload itself

    def __init__(self, url):
        self.capability = {"url": url, "token": secrets.token_urlsafe(32)}
        self.pending = None

    async def take_photo(self, rpc):
        capture = Capture()
        self.pending = capture
        try:
            logging.info("Requesting one photo from the device camera")
            result = await rpc("tools/call", {"name": CAMERA, "arguments": {"question": capture.id}},
                               timeout=self.CAPTURE_TIMEOUT)
            if result.get("isError") or capture.jpeg is None or self.pending is not capture:
                logging.warning("The camera call finished without an available photo")
                raise ValueError("The robot did not deliver a camera image.")
            return capture.jpeg
        except TimeoutError:
            logging.warning("Timed out waiting for the device camera")
            raise
        except ValueError as exc:
            # Firmware errors are short, but third-party RPC replies may contain
            # credentials. Report only recognized factory diagnostics.
            for reason in ("Failed to capture photo", "Failed to connect to explain URL",
                           "Image explain URL or token is not set", "Failed to encode image to JPEG",
                           "Failed to upload photo", "Not enough memory to start the JPEG encoder",
                           "No camera frame captured", "Empty image service response"):
                if reason in str(exc):
                    logging.warning("Camera firmware reported: %s", reason)
                    break
            raise
        finally:
            self.pending = None

    async def upload(self, request):
        auth = request.headers.get("Authorization", "").encode()
        if not hmac.compare_digest(auth, f"Bearer {self.capability['token']}".encode()):
            raise web.HTTPUnauthorized()
        capture = self.pending
        if capture is None or capture.jpeg is not None:
            raise web.HTTPConflict(text="No outstanding capture")
        if request.content_type != "multipart/form-data":
            raise web.HTTPUnsupportedMediaType()

        logging.info("Device opened the camera upload")
        async with asyncio.timeout(self.UPLOAD_TIMEOUT):
            reader = await request.multipart()
            parts = {}
            async for part in reader:
                if not isinstance(part, BodyPartReader) or part.name not in ("question", "file") or part.name in parts:
                    raise web.HTTPBadRequest(text="Expected question and file")
                data = bytearray()
                limit = MAX_JPEG if part.name == "file" else 128
                while chunk := await part.read_chunk():
                    data.extend(chunk)
                    if len(data) > limit:
                        raise web.HTTPRequestEntityTooLarge(max_size=limit, actual_size=len(data))
                parts[part.name] = bytes(data)

        if parts.get("question") != capture.id.encode() or self.pending is not capture or capture.jpeg is not None:
            raise web.HTTPConflict(text="Capture no longer pending")
        jpeg = parts.get("file", b"")
        if not jpeg.startswith(b"\xff\xd8\xff") or not jpeg.endswith(b"\xff\xd9"):
            raise web.HTTPBadRequest(text="Expected JPEG")
        capture.jpeg = jpeg
        logging.info("Received device JPEG (%d bytes)", len(jpeg))
        return web.json_response({"success": True})
