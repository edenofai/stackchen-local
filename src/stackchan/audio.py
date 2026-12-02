"""Translate XiaoZhi's mono Opus packets to OpenAI's 24 kHz PCM."""

import struct

import opuslib_next as opus


RATE = 24000
FRAME_MS = 60
SAMPLES = RATE * FRAME_MS // 1000
FRAME_BYTES = SAMPLES * 2


class Audio:
    def __init__(self, version):
        if version not in (1, 2, 3):
            raise ValueError("Unsupported XiaoZhi protocol version")
        self.version = version
        self.decoder = opus.Decoder(RATE, 1)
        self.encoder = opus.Encoder(RATE, 1, "voip")
        self.timestamp = 0

    def decode(self, packet):
        if self.version == 3:
            kind, _, size = struct.unpack("!BBH", packet[:4])
            packet = packet[4:]
        elif self.version == 2:
            version, kind, _, _, size = struct.unpack("!HHIII", packet[:16])
            if version != 2:
                raise ValueError("Unexpected audio version")
            packet = packet[16:]
        else:
            kind, size = 0, len(packet)
        if kind or not size or size != len(packet):
            raise ValueError("Invalid Opus packet")
        # Opus can decode a 16 kHz microphone stream directly at 24 kHz.
        return self.decoder.decode(packet, RATE * 120 // 1000)

    def encode(self, pcm):
        payload = self.encoder.encode(pcm, SAMPLES)
        if self.version == 3:
            return struct.pack("!BBH", 0, 0, len(payload)) + payload
        if self.version == 2:
            timestamp = self.timestamp
            self.timestamp = (timestamp + FRAME_MS) % (2**32)
            return struct.pack("!HHIII", 2, 0, 0, timestamp, len(payload)) + payload
        return payload
