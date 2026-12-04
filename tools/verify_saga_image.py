"""Check a StackChan application image before flashing. Run with ESP-IDF's Python."""

import argparse
import hashlib
import struct
from pathlib import Path

from esptool.bin_image import LoadFirmwareImage
from esptool.util import FatalError


# The first robot-tested build with both voice fixes predates the embedded profile.
TESTED_IMAGE = "fc3c3d5ce3d5c06e5ea975e2a2f8d5fd7278d3af21e873b8657c31ba2fb232b7"
VOICE_PROFILE = b"stackchan-saga-voice-v1\0"


def verify(path):
    data = path.read_bytes()
    try:
        image = LoadFirmwareImage("esp32s3", data)
    except (FatalError, struct.error, TypeError) as exc:
        raise ValueError("Invalid or truncated ESP32-S3 image") from exc
    if image.chip_id != image.ROM_LOADER.IMAGE_CHIP_ID or not image.segments:
        raise ValueError("Expected an ESP32-S3 application image")
    desc = image.segments[0].data
    if desc[:4] != bytes.fromhex("3254cdab") or desc[48:80].rstrip(b"\0") != b"stack-chan":
        raise ValueError("Expected the StackChan application")
    if (not image.append_digest or image.stored_digest != image.calc_digest
            or image.checksum != image.calculate_checksum()):
        raise ValueError("Firmware image failed its integrity check")
    digest = hashlib.sha256(data).hexdigest()
    if digest != TESTED_IMAGE and not any(VOICE_PROFILE in segment.data for segment in image.segments):
        raise ValueError("Unrecognized Saga voice build. Rebuild from the current Saga patch before flashing.")
    return digest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    args = parser.parse_args()
    try:
        digest = verify(args.image)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{args.image}: {exc}\n")
    print(f"Verified Saga voice firmware  {digest}  {args.image}")
