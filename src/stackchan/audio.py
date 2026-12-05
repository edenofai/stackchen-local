"""XiaoZhi Opus framing: mono microphone packets in, 24 kHz speaker frames out."""

import struct
import subprocess

import opuslib_next as opus


RATE = 24000  # speaker rate; OpenAI Realtime PCM and Kokoro both produce 24 kHz
# The device decodes whatever frame length the server's hello announces. It keeps two decoded
# frames ready for the speaker, so 120 ms frames give it 240 ms of cushion when its decoder
# (a low-priority task) is starved by the face animation, and half as many packets to receive.
FRAME_MS = 120
SAMPLES = RATE * FRAME_MS // 1000
FRAME_BYTES = SAMPLES * 2


def notification_ogg(pcm):
    """The firmware's notification player accepts mono Ogg Opus with 60 ms packets."""
    if not pcm:
        raise ValueError("Empty notification audio")
    return subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "s16le", "-ar", str(RATE), "-ac", "1",
         "-i", "pipe:0", "-c:a", "libopus", "-frame_duration", "60", "-f", "ogg", "pipe:1"],
        input=pcm, capture_output=True, check=True, timeout=10,
    ).stdout


class Audio:
    def __init__(self, version, mic_rate=RATE):
        if version not in (1, 2, 3):
            raise ValueError("Unsupported XiaoZhi protocol version")
        self.version = version
        # Opus decodes the 16 kHz microphone stream directly at whatever rate the backend wants.
        self.decoder = opus.Decoder(mic_rate, 1)
        self.max_samples = mic_rate * 120 // 1000  # room for Opus's longest (120 ms) packet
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
        return self.decoder.decode(packet, self.max_samples)

    def encode(self, pcm, cues=None):
        """One frame of PCM as a packet. cues is the frame's mouth word (see visemes.frame), sent ahead of the
        Opus data to a robot that asked for lip-sync."""
        payload = self.encoder.encode(pcm, SAMPLES)
        if cues is not None:
            payload = struct.pack("!H", cues) + payload
        if self.version == 3:
            return struct.pack("!BBH", 0, 0, len(payload)) + payload
        if self.version == 2:
            timestamp = self.timestamp
            self.timestamp = (timestamp + FRAME_MS) % (2**32)
            return struct.pack("!HHIII", 2, 0, 0, timestamp, len(payload)) + payload
        return payload
