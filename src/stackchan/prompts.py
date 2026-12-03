"""Every prompt the models see: one Markdown file each in the prompts folder, editable from /admin."""

import logging
from dataclasses import asdict, dataclass
from pathlib import Path

from .settings import Conflict, Invalid, etag, write_atomic


@dataclass(frozen=True)
class Prompt:
    name: str  # also its path in the prompts folder, without .md
    title: str
    group: str
    used_by: tuple[str, ...]  # "local", "realtime"
    description: str
    placeholders: tuple[str, ...] = ()  # filled in with str.format, so other braces must be doubled


BOTH, LOCAL, REALTIME = ("local", "realtime"), ("local",), ("realtime",)
REGISTRY = {prompt.name: prompt for prompt in [
    Prompt("personality", "Personality", "Personality", BOTH,
           "Who StackChan is and how it behaves. It opens the system prompt in both modes."),
    Prompt("system/search", "Web search", "System prompt", BOTH,
           "Follows the personality when web search is on: always in Realtime mode, and in local mode when "
           "TAVILY_API_KEY is set."),
    Prompt("system/camera", "Camera", "System prompt", BOTH, "When to take a photo and how to answer from it."),
    Prompt("system/goodbye", "Goodbye", "System prompt", BOTH,
           "When to end the conversation. The bridge then closes the session so the robot can sleep."),
    Prompt("system/spoken", "Spoken replies", "System prompt", LOCAL,
           "Closes the local system prompt. Kokoro reads every character aloud, so this asks for plain sentences. "
           "Realtime speaks natively and doesn't get it."),
    Prompt("local/memory-summary", "Memory summary", "Local agent", LOCAL,
           "Rewrites older turns as a summary once a conversation grows long. {messages} is replaced by the "
           "turns to summarize.", ("messages",)),
    Prompt("local/search-note", "Search answer note", "Local agent", LOCAL,
           "Sent with every Tavily result. On qwen3.6-35b-a3b it cut spoken weather answers from about 63 words "
           "to 27."),
    Prompt("realtime/web-search", "Web search instructions", "Realtime", REALTIME,
           "Instructions for the OpenAI model that runs search_web. {today} is replaced by the bridge's date.",
           ("today",)),
    Prompt("tools/show_emotion", "show_emotion", "Tools", BOTH, "How the model sees the expression tool."),
    Prompt("tools/look", "look", "Tools", BOTH, "How the model sees the head tool. Offered when the robot has one."),
    Prompt("tools/take_photo", "take_photo", "Tools", BOTH,
           "How the model sees the camera tool. Offered when the robot has one."),
    Prompt("tools/take_photo-result", "take_photo result", "Tools", BOTH, "Returned to the model with the photo."),
    Prompt("tools/end_conversation", "end_conversation", "Tools", BOTH, "How the model sees the goodbye tool."),
    Prompt("tools/end_conversation-result", "end_conversation result", "Tools", BOTH,
           "Returned to the model when it ends the conversation, before it says goodbye."),
    Prompt("tools/search_web", "search_web", "Tools", BOTH, "How the model sees the web search tool."),
    Prompt("tools/search_web-query", "search_web query", "Tools", BOTH,
           "How the model sees search_web's one argument."),
]}


class PromptError(Exception):
    pass


def check(prompt, text):
    """Return the reasons text cannot replace prompt, if any."""
    if not text.strip():
        return ["Write something. An empty prompt would quietly change how StackChan behaves."]
    missing = [name for name in prompt.placeholders if "{" + name + "}" not in text]
    if missing:
        return [f"Keep {{{name}}}: StackChan fills it in." for name in missing]
    if prompt.placeholders:
        try:
            text.format(**dict.fromkeys(prompt.placeholders, ""))
        except (KeyError, IndexError, ValueError):
            return ["Braces mark placeholders here. Write {{ and }} for a literal brace."]
    return []


class Prompts:
    """The prompts as StackChan uses them. reload() picks up files edited by hand; save() is the page's edit."""

    def __init__(self, folder):
        self.folder = Path(folder)
        self.texts = {name: self.read(name) for name in REGISTRY}

    def file(self, name):
        return self.folder / f"{name}.md"

    def read(self, name):
        """The file's text, held to the same checks as the page's edits."""
        try:
            text = self.file(name).read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise PromptError(f"Cannot read prompt {self.file(name)}: {exc.strerror}.") from None
        if errors := check(REGISTRY[name], text):
            raise PromptError(f"Cannot use prompt {self.file(name)}. {' '.join(errors)}")
        return text

    def reload(self):
        """Read every file again; a file that is missing or fails the checks keeps its last text."""
        for name in REGISTRY:
            try:
                self.texts[name] = self.read(name)
            except PromptError as exc:
                logging.warning("%s Keeping the previous text.", exc)

    def __getitem__(self, name):
        return self.texts[name]

    def format(self, name, **values):
        return self.texts[name].format(**values)

    def catalog(self):
        self.reload()
        return [{**asdict(prompt), "file": f"{name}.md", "text": self.texts[name], "etag": etag(self.texts[name])}
                for name, prompt in REGISTRY.items()]

    def save(self, name, text, if_match):
        """Replace a prompt if it still matches if_match, the ETag the editor read; return the new ETag."""
        prompt = REGISTRY[name]
        text = text.replace("\r\n", "\n").strip()
        if errors := check(prompt, text):
            raise Invalid([{"path": name, "message": error} for error in errors])
        try:
            current = self.read(name)
        except PromptError:  # the page shows the text in use, so that is what it may replace
            current = self.texts[name]
        if if_match != etag(current):
            raise Conflict()
        write_atomic(self.file(name), text + "\n")
        self.texts[name] = text
        return etag(text)
