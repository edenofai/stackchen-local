"""Check a StackChan application image before flashing. Run with ESP-IDF's Python."""

import argparse
import hashlib
import struct
from pathlib import Path

from esptool.bin_image import LoadFirmwareImage


# The first robot-tested build with both voice fixes predates the embedded profile.
TESTED_IMAGE = "fc3c3d5ce3d5c06e5ea975e2a2f8d5fd7278d3af21e873b8657c31ba2fb232b7"
VOICE_PROFILE = b"stackchan-saga-voice-v1\0"


def verify(path):
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if digest == TESTED_IMAGE:
        return digest

    try:
        image = LoadFirmwareImage("esp32s3", data)
        # esp_app_desc_t starts with the magic word and has a 32-byte project_name at offset 48.
        magic, project = struct.unpack_from("<I44x32s", image.segments[0].data)
    except (IndexError, RuntimeError, struct.error, TypeError) as exc:
        raise ValueError("Invalid or truncated ESP32-S3 image") from exc
    if (image.chip_id != image.ROM_LOADER.IMAGE_CHIP_ID
            or magic != 0xABCD5432 or project.rstrip(b"\0") != b"stack-chan"):
        raise ValueError("Expected the StackChan application for ESP32-S3")
    if (not image.append_digest or image.stored_digest != image.calc_digest
            or image.checksum != image.calculate_checksum()):
        raise ValueError("Firmware image failed its integrity check")
    if not any(VOICE_PROFILE in segment.data for segment in image.segments):
        raise ValueError("Unrecognized Saga voice build. Rebuild from firmware/ before flashing.")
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
