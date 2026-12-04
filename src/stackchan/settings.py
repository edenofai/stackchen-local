"""The settings people choose, read from settings.json and checked by pydantic before the bridge starts.

The file sits in the working folder unless STACKCHAN_SETTINGS names another one. Run this module to rewrite
settings.schema.json after changing the models: uv run python -m stackchan.settings
"""

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, ValidationError, field_validator


FILE = Path(os.environ.get("STACKCHAN_SETTINGS", "settings.json")).resolve()
SCHEMA_REF = "./settings.schema.json"
PATHS = {"prompts": "prompts", "models": "models", "memory": "memory.sqlite"}  # in the folder of settings.json

# What the console's dropdowns offer, also listed as examples in settings.schema.json so editors suggest them.
REALTIME_MODELS = ["gpt-realtime-2.1", "gpt-realtime-2.1-mini", "gpt-realtime-2"]
REALTIME_VOICES = ["marin", "cedar", "alloy", "ash", "ballad", "coral", "echo", "sage", "shimmer", "verse"]
ASR_MODELS = ["mlx-community/Qwen3-ASR-0.6B-8bit", "mlx-community/Qwen3-ASR-1.7B-8bit"]
TTS_MODELS = ["mlx-community/Kokoro-82M-bf16"]
# Kokoro's voices for the languages below. A voice's first letter is its language code: af_bella, zf_xiaobei.
KOKORO_VOICES = """
    af_alloy af_aoede af_bella af_heart af_jessica af_kore af_nicole af_nova af_river af_sarah af_sky
    am_adam am_echo am_eric am_fenrir am_liam am_michael am_onyx am_puck am_santa
    bf_alice bf_emma bf_isabella bf_lily bm_daniel bm_fable bm_george bm_lewis
    zf_xiaobei zf_xiaoni zf_xiaoxiao zf_xiaoyi zm_yunjian zm_yunxi zm_yunxia zm_yunyang
    ef_dora em_alex em_santa ff_siwis if_sara im_nicola pf_dora pm_alex pm_santa""".split()
CODES = {"english": "ab", "mandarin": "z", "spanish": "e", "french": "f", "italian": "i", "portuguese": "p"}


def kokoro(language):
    return [voice for voice in KOKORO_VOICES if voice[0] in CODES[language]]


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Server(Section):
    host: str = Field(title="Listen address", description="0.0.0.0 accepts the robot on every LAN interface.")
    port: int = Field(title="Port", ge=1, le=65535,
                      description="HTTP and WebSocket port. The robot's OTA URL must use the same one.")


class Realtime(Section):
    model: str = Field(title="Model", description="OpenAI Realtime model.", examples=REALTIME_MODELS)
    voice: str = Field(title="Voice", description="The voice StackChan speaks with.", examples=REALTIME_VOICES)


class Local(Section):
    model: str = Field(title="Model", description="An LM Studio model. Choose one with tool use, and a vision model "
                                                  "for camera questions.")
    reasoning: Literal["none", "low", "medium", "high"] = Field(
        "low", title="Reasoning", description="How much the model thinks before it replies. With low, Qwen3.8 27B calls "
                                       "its tools when asked, such as to nod, where with none it often only says it "
                                       "did; each reply starts about 2 s later. Higher levels think longer.")


class Voices(Section):
    english: str = Field(title="English", description="Also speaks every language without a row here.",
                         examples=kokoro("english"))
    mandarin: str = Field(title="Mandarin", description="Speaks every reply that contains Chinese characters.",
                          examples=kokoro("mandarin"))
    spanish: str = Field(title="Spanish", examples=kokoro("spanish"))
    french: str = Field(title="French", examples=kokoro("french"))
    italian: str = Field(title="Italian", examples=kokoro("italian"))
    portuguese: str = Field(title="Portuguese", examples=kokoro("portuguese"))

    @field_validator("*")
    @classmethod
    def speaks_the_language(cls, voice, info):
        if voice[:1] not in CODES[info.field_name]:
            raise ValueError(f"{voice} is not a {cls.model_fields[info.field_name].title} voice")
        return voice


class Speech(Section):
    asr: str = Field(title="Speech recognition (STT)", examples=ASR_MODELS,
                     description="Qwen3-ASR for MLX. 1.7B hears more accurately than 0.6B but takes longer. A new "
                                 "model downloads into models/ when the bridge starts.")
    tts: str = Field(title="Speech synthesis (TTS)", description="Kokoro for MLX.", examples=TTS_MODELS)
    show_speech_bubble: bool = Field(False, strict=True, title="Show speech bubble",
                                     description="Display sentences on the screen as Stackchan speaks.")
    voices: Voices = Field(title="Voice by language",
                           description="The Kokoro voice for each language Qwen3-ASR hears.")


class Settings(Section):
    """StackChan bridge settings. Secrets stay in .env."""

    model_config = ConfigDict(extra="forbid", title="StackChan settings",
                              json_schema_extra=lambda schema: schema["properties"].update(
                                  {"$schema": {"type": "string"}}))

    server: Server = Field(title="Server")
    realtime: Realtime = Field(title="OpenAI Realtime", description="Used without --local.")
    local: Local = Field(title="Local agent", description="Used with --local: an LM Studio model.")
    speech: Speech = Field(title="Local speech", description="Used with --local: Qwen3-ASR listens, Kokoro speaks.")
    _root: Path = PrivateAttr(default_factory=Path.cwd)

    def path(self, name):
        """prompts, models or memory, in the folder of settings.json."""
        return self._root / PATHS[name]


class SettingsError(Exception):
    pass


class Invalid(Exception):
    """A rejected edit; errors are [{"path": "server.port", "message": ...}]."""

    def __init__(self, errors):
        super().__init__("; ".join(f"{e['path']}: {e['message']}" if e["path"] else e["message"] for e in errors))
        self.errors = errors


class Conflict(Exception):
    """The file changed since the editor read it."""


def etag(text):
    return '"' + hashlib.sha1(text.encode("utf-8")).hexdigest() + '"'


def write_atomic(file, text):
    """Replace file in one step, so a crash never leaves half a file."""
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=file.parent, prefix=f".{file.name}.",
                                     delete=False) as temp:
        temp.write(text)
    os.replace(temp.name, file)


def problems(error):
    return [{"path": ".".join(str(part) for part in item["loc"]), "message": item["msg"].removeprefix("Value error, ")}
            for item in error.errors()]


def validate(data):
    data = {key: value for key, value in data.items() if key != "$schema"} if isinstance(data, dict) else data
    try:
        return Settings.model_validate(data)
    except ValidationError as exc:
        raise Invalid(problems(exc)) from None


def load(file=FILE):
    file = Path(file)
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SettingsError(f"{file} is missing. Run the bridge from the project folder, or set STACKCHAN_SETTINGS.")
    except json.JSONDecodeError as exc:
        raise SettingsError(f"{file} is not valid JSON: {exc}") from None
    try:
        settings = validate(data)
    except Invalid as exc:
        raise SettingsError(f"{file} has invalid settings: {exc}") from None
    settings._root = file.parent
    return settings


def dumps(value, depth=0):
    """JSON with two-space indents, keeping lists and empty objects on one line."""
    if isinstance(value, dict) and value:
        pad = "  " * (depth + 1)
        items = (f"{pad}{json.dumps(key, ensure_ascii=False)}: {dumps(item, depth + 1)}" for key, item in value.items())
        return "{\n" + ",\n".join(items) + "\n" + "  " * depth + "}"
    return json.dumps(value, ensure_ascii=False, separators=(", ", ": "))


def schema():
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", **Settings.model_json_schema()}


class SettingsFile:
    """settings.json as the admin page edits it: checked by the models, guarded by an ETag, replaced atomically."""

    def __init__(self, file=FILE):
        self.file = Path(file)

    def read(self):
        """Return (settings without $schema, ETag)."""
        text = self.file.read_text(encoding="utf-8")
        data = json.loads(text)
        data.pop("$schema", None)
        try:
            data = validate(data).model_dump(mode="json")  # include defaults when editing an older file
        except Invalid:
            pass  # keep invalid values visible so they can be corrected in the console
        return data, etag(text)

    def save(self, data, if_match):
        """Validate and write data in canonical form; return the new ETag."""
        settings = validate(data)
        text = self.file.read_text(encoding="utf-8")
        if if_match != etag(text):
            raise Conflict()
        try:
            ref = json.loads(text).get("$schema", SCHEMA_REF)
        except (json.JSONDecodeError, AttributeError):
            ref = SCHEMA_REF
        text = dumps({"$schema": ref, **settings.model_dump(mode="json")}) + "\n"
        write_atomic(self.file, text)
        return etag(text)


if __name__ == "__main__":
    target = FILE.with_name("settings.schema.json")
    target.write_text(json.dumps(schema(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote {target}")
else:
    try:
        settings = load()
    except SettingsError as exc:
        raise SystemExit(f"stackchan: {exc}") from None
