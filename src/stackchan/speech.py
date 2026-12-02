"""On-device speech with mlx-audio: Qwen3-ASR transcribes, Kokoro speaks."""

import asyncio
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np


MODELS = Path("models")
ASR = "mlx-community/Qwen3-ASR-0.6B-8bit"
TTS = "mlx-community/Kokoro-82M-bf16"
# Kokoro language code for each language Qwen3-ASR reports, and the voice for each code.
LANGUAGES = {"english": "a", "chinese": "z", "cantonese": "z", "spanish": "e", "french": "f",
             "italian": "i", "portuguese": "p"}
VOICES = {"a": "af_heart", "b": "bf_emma", "z": "zf_xiaobei", "e": "ef_dora", "f": "ff_siwis",
          "i": "if_sara", "p": "pf_dora", "h": "hf_alpha"}
HAN = re.compile(r"[㐀-鿿豈-﫿]")


def local_model(repo, root=MODELS):
    """Return models/<name>, downloading the Hugging Face repo there on first use."""
    path = root / repo.rsplit("/", 1)[-1]
    if not (path / "config.json").exists() or not any(path.glob("*.safetensors")):
        from huggingface_hub import snapshot_download
        logging.info("Downloading %s to %s", repo, path)
        snapshot_download(repo, local_dir=path, ignore_patterns=["samples/*", "*.pt", "*.wav", "*.md"])
    return path


def kokoro_language(text, language):
    """Pick Kokoro's G2P from the reply text, falling back on the language the user spoke."""
    if HAN.search(text):
        return "z"
    code = LANGUAGES.get(language, "a")
    return "a" if code == "z" else code


class Speech:
    mic_rate = 16000

    def __init__(self, root=MODELS, asr=ASR, tts=TTS, voice=None):
        self.root, self.asr_repo, self.tts_repo = Path(root), asr, tts
        self.voices = {**VOICES, **({voice[0]: voice} if voice else {})}
        # MLX streams belong to the thread that made them, so every model call runs on one thread.
        self.pool = ThreadPoolExecutor(1, thread_name_prefix="mlx")

    async def run(self, fn, *args):
        return await asyncio.get_running_loop().run_in_executor(self.pool, fn, *args)

    async def load(self):
        await self.run(self._load)

    async def transcribe(self, pcm):
        """16 kHz int16 PCM -> (text, lowercase language name)."""
        return await self.run(self._transcribe, pcm)

    async def synthesize(self, text, language):
        """Text -> 24 kHz int16 PCM in a voice matching the language."""
        return await self.run(self._synthesize, text, language)

    def _load(self):
        from mlx_audio.stt import load as load_asr
        from mlx_audio.tts import load as load_tts

        started = time.perf_counter()
        # Kokoro's espeak fallback logs a note per unknown word and resets its level, so detach it instead.
        logging.getLogger("phonemizer").propagate = False
        self.asr = load_asr(str(local_model(self.asr_repo, self.root)))
        self.tts = load_tts(str(local_model(self.tts_repo, self.root)))
        # Compile kernels and load the English and Mandarin G2P now so the first turn is fast.
        self._transcribe(bytes(self.mic_rate))
        self._synthesize("Hello.", "english")
        self._synthesize("你好。", "chinese")
        logging.info("Speech models ready in %.1fs", time.perf_counter() - started)

    def _transcribe(self, pcm):
        audio = np.frombuffer(pcm, "<i2").astype(np.float32) / 32768
        result = self.asr.generate(audio)
        # Qwen3-ASR reports one language per audio chunk, None where it heard no speech.
        languages = result.language if isinstance(result.language, list) else [result.language]
        return result.text.strip(), next((lang for lang in languages if lang), "").lower()

    def _synthesize(self, text, language):
        code = kokoro_language(text, language)
        try:
            audio = [np.asarray(part.audio, np.float32) for part in
                     self.tts.generate(text, voice=self.voices[code], lang_code=code)]
        except Exception:  # one unpronounceable sentence must not end the reply
            logging.exception("Kokoro could not voice %r", text)
            return b""
        pcm = np.clip(np.concatenate(audio), -1, 1) if audio else np.zeros(0, np.float32)
        return (pcm * 32767).astype("<i2").tobytes()
