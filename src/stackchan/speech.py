"""On-device speech with mlx-audio: Qwen3-ASR transcribes, Kokoro speaks."""

import asyncio
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from . import visemes
from .sentences import HAN
from .settings import settings
from .vad import RATE as MIC_RATE


ASR, TTS = settings.speech.asr, settings.speech.tts
VOICES = settings.speech.voices.model_dump()  # language name -> Kokoro voice


def local_model(repo, root):
    """Return models/<name>, downloading the Hugging Face repo there on first use."""
    path = root / repo.rsplit("/", 1)[-1]
    if not (path / "config.json").exists() or not any(path.glob("*.safetensors")):
        from huggingface_hub import snapshot_download
        logging.info("Downloading %s to %s", repo, path)
        snapshot_download(repo, local_dir=path, ignore_patterns=["samples/*", "*.pt", "*.wav", "*.md"])
    return path


def kokoro_voice(text, language):
    """Pick the voice, and with it Kokoro's G2P, from the reply text, else the language the user spoke, else English."""
    return VOICES["mandarin"] if HAN.search(text) else VOICES.get(language, VOICES["english"])


def loudness(audio):
    """Mouth cues from volume alone, for audio whose phoneme timing does not add up: open wherever it is loud."""
    slots = [audio[start:start + visemes.SLOT] for start in range(0, len(audio), visemes.SLOT)]
    return [(visemes.SCHWA if np.sqrt(np.mean(slot ** 2)) > 0.02 else visemes.REST, len(slot)) for slot in slots]


class Speech:
    def __init__(self, root):
        self.root = Path(root)
        # MLX streams belong to the thread that made them, so every model call runs on one thread.
        self.pool = ThreadPoolExecutor(1, thread_name_prefix="mlx")
        self.ready = {}  # "asr" and "tts": seconds each took to load and warm up

    async def run(self, fn, *args):
        return await asyncio.get_running_loop().run_in_executor(self.pool, fn, *args)

    async def load(self):
        await self.run(self._load)

    async def transcribe(self, pcm):
        """16 kHz int16 PCM -> (text, lowercase language name)."""
        return await self.run(self._transcribe, pcm)

    async def synthesize(self, text, language, *, mouth_cues=True):
        """Return 24 kHz PCM and, when requested, mouth cues as (pose, samples) runs."""
        return await self.run(self._synthesize, text, language, mouth_cues)

    def _load(self):
        import jieba
        from mlx_audio.stt import load as load_asr
        from mlx_audio.tts import load as load_tts

        # Kokoro's espeak fallback logs a note per unknown word and resets its level, so detach it instead.
        logging.getLogger("phonemizer").propagate = False
        jieba.setLogLevel(logging.WARNING)  # Kokoro's Mandarin G2P prints its dictionary loading twice otherwise
        asr, tts = local_model(ASR, self.root), local_model(TTS, self.root)  # downloaded on first use
        # Each model is warmed up as it loads, compiling kernels and Kokoro's English and Mandarin G2P, so the first
        # turn is fast.
        started = time.perf_counter()
        self.asr = load_asr(str(asr))
        self._transcribe(bytes(MIC_RATE))
        self.ready["asr"] = time.perf_counter() - started
        started = time.perf_counter()
        self.tts = load_tts(str(tts))
        self._synthesize("Hello.", "english")
        self._synthesize("你好。", "chinese")
        self.ready["tts"] = time.perf_counter() - started

    def _transcribe(self, pcm):
        audio = np.frombuffer(pcm, "<i2").astype(np.float32) / 32768
        result = self.asr.generate(audio)
        # Qwen3-ASR reports one language per audio chunk, None where it heard no speech.
        languages = result.language if isinstance(result.language, list) else [result.language]
        return result.text.strip(), next((lang for lang in languages if lang), "").lower()

    def _synthesize(self, text, language, mouth_cues=True):
        import mlx.core as mx

        voice = kokoro_voice(text, language)
        audio, cues = [], []
        try:
            # tts.generate() runs this same pipeline but drops the durations lip-sync needs.
            for part in self.tts._get_pipeline(voice[0])(text, voice=voice):
                sound = np.clip(np.asarray(part.audio[0], np.float32), -1, 1)
                audio.append(sound)
                if mouth_cues:
                    timed = visemes.spans(getattr(part, "phonemes", None), getattr(part, "pred_dur", None),
                                          self.tts.vocab, len(sound))
                    if timed is None:
                        logging.warning("Kokoro timing unavailable for %r; moving the mouth by volume", text)
                        timed = loudness(sound)
                    cues.extend(timed)
                mx.clear_cache()
        except Exception:  # one unpronounceable sentence must not end the reply
            logging.exception("Kokoro could not voice %r", text)
            return b"", []
        pcm = np.concatenate(audio) if audio else np.zeros(0, np.float32)
        return (pcm * 32767).astype("<i2").tobytes(), cues
