"""Every tunable value, read from settings.json and checked by pydantic before the bridge starts.

The file sits in the working folder unless STACKCHAN_SETTINGS names another one. Run this module to rewrite
settings.schema.json after changing the models: uv run python -m stackchan.settings
"""

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, PrivateAttr, ValidationError, field_validator


FILE = Path(os.environ.get("STACKCHAN_SETTINGS", "settings.json")).resolve()
SCHEMA_REF = "./settings.schema.json"
Effort = Literal["none", "minimal", "low", "medium", "high", "xhigh"]


def address(*schemes):
    """A URL with one of schemes and no trailing slash, since the bridge appends paths to it."""
    starts = " or ".join(f"{scheme}://" for scheme in schemes)

    def check(value):
        if not re.fullmatch(rf"(?:{'|'.join(schemes)})://\S+", value) or value.endswith("/"):
            raise ValueError(f"Use an address starting with {starts}, without a trailing slash")
        return value
    return AfterValidator(check)


HttpUrl = Annotated[str, address("http", "https")]
WsUrl = Annotated[str, address("wss", "ws")]


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Server(Section):
    host: str = Field(title="Listen address", description="0.0.0.0 accepts the robot on every LAN interface.")
    port: int = Field(title="Port", ge=1, le=65535,
                      description="HTTP and WebSocket port. The robot's OTA URL must use the same one.")
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = Field(title="Log level")


class Paths(Section):
    prompts: str = Field(title="Prompts folder", description="Relative paths start at the folder of settings.json.")
    models: str = Field(title="Speech models folder",
                        description="Local mode. Missing speech models download here on first start.")
    memory: str = Field(title="Memory database", description="Local mode. SQLite file of past conversations.")


class WebSearch(Section):
    url: HttpUrl = Field(title="Responses API URL")
    model: str = Field(title="Search model", description="The OpenAI model that runs search_web.")
    reasoning_effort: Effort = Field(title="Reasoning effort")
    timeout_s: float = Field(title="Timeout (s)", gt=0, le=120, description="How long to wait for a sourced answer.")


class Realtime(Section):
    model: str = Field(title="Model", description="OpenAI Realtime model.")
    voice: str = Field(title="Voice", description="Realtime voice, such as marin or cedar.")
    url: WsUrl = Field(title="Realtime URL")
    vad_silence_ms: int = Field(title="End-of-turn silence (ms)", ge=100, le=3000,
                                description="Silence that ends the user's turn, measured by OpenAI's server VAD.")
    push_to_talk_tail_ms: int = Field(
        title="Push-to-talk tail (ms)", ge=0, le=3000,
        description="Silence added when push-to-talk stops, so server VAD can close a turn that was cut off.")
    web_search: WebSearch = Field(title="Web search", description="search_web in Realtime mode uses OpenAI's "
                                                                  "Responses API with its web search tool.")


class Summary(Section):
    trigger_tokens: int = Field(title="Summarize after (tokens)", ge=500,
                                description="Old turns fold into a summary once the conversation outgrows a fast "
                                            "prompt.")
    keep_messages: int = Field(title="Messages kept", ge=2, description="Recent messages kept word for word.")


class Local(Section):
    lmstudio_url: HttpUrl = Field(title="LM Studio URL")
    model: str = Field(title="Model", description="Matched against LM Studio's model ids, so -mlx and qwen/ variants "
                                                  "both work. Choose a tool-capable model, and a vision model for "
                                                  "camera questions.")
    reasoning_effort: Effort = Field(title="Reasoning effort",
                                     description="Spoken replies cannot wait for a hidden chain of thought.")
    max_graph_steps: int = Field(title="Steps per reply", ge=3, le=100,
                                 description="Agent graph steps per reply. 12 allows about five model calls with "
                                             "tool rounds between them.")
    summary: Summary = Field(title="Memory summary")


class Speech(Section):
    asr: str = Field(title="Speech recognition model", description="Hugging Face repo of Qwen3-ASR for MLX.")
    tts: str = Field(title="Speech synthesis model", description="Hugging Face repo of Kokoro for MLX.")
    languages: dict[str, str] = Field(
        title="Kokoro language by spoken language",
        description="Kokoro language code for each non-English language Qwen3-ASR reports. Mandarin is chosen "
                    "from the reply text instead, and other languages use American English (a).")
    voices: dict[str, str] = Field(
        title="Kokoro voice by language code",
        description="A voice's first letter is its language code, as in af_bella or zf_xiaobei. "
                    "See the Kokoro voice catalog.")

    @field_validator("voices")
    @classmethod
    def voices_match_codes(cls, voices, info):
        for code, voice in voices.items():
            if not voice.startswith(code):
                raise ValueError(f"{voice} is not a voice for language code {code!r}")
        needed = {"a", "z", *info.data.get("languages", {}).values()}  # English and Mandarin are always possible
        if missing := sorted(needed - voices.keys()):
            raise ValueError(f"Add a voice for language code {', '.join(missing)}")
        return voices


class Settings(Section):
    """StackChan bridge settings. Secrets stay in .env."""

    model_config = ConfigDict(extra="forbid", title="StackChan settings",
                              json_schema_extra=lambda schema: schema["properties"].update(
                                  {"$schema": {"type": "string"}}))

    server: Server = Field(title="Server")
    paths: Paths = Field(title="Files")
    realtime: Realtime = Field(title="OpenAI Realtime", description="Used without --local.")
    local: Local = Field(title="Local agent", description="Used with --local: an LM Studio model.")
    speech: Speech = Field(title="Local speech", description="Used with --local: Qwen3-ASR listens, Kokoro speaks.")
    _root: Path = PrivateAttr(default_factory=Path.cwd)

    def path(self, name):
        """A file or folder from paths, resolved against the folder of settings.json."""
        return self._root / getattr(self.paths, name)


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
