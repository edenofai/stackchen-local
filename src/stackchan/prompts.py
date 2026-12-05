"""The prompts editable from /admin, one Markdown file each in the prompts folder."""

import logging
from dataclasses import asdict, dataclass
from pathlib import Path

from .settings import Conflict, Invalid, etag, write_atomic


@dataclass(frozen=True)
class Prompt:
    name: str  # also its path in the prompts folder, without .md
    title: str
    used_by: tuple[str, ...]  # "local", "realtime"
    description: str
    placeholders: tuple[str, ...] = ()  # filled in with str.format, so other braces must be doubled


BOTH, LOCAL = ("local", "realtime"), ("local",)
REGISTRY = {prompt.name: prompt for prompt in [
    Prompt("personality", "Personality", BOTH,
           "Who StackChan is and how it behaves. It opens the system prompt in both modes."),
    Prompt("system/spoken", "Spoken replies", LOCAL,
           "Closes the local system prompt. Kokoro reads every character aloud, so this asks for plain sentences. "
           "Realtime speaks natively and doesn't get it."),
    Prompt("local/memory-summary", "Memory summary", LOCAL,
           "Rewrites older turns as a summary once a conversation grows long. {messages} is replaced by the "
           "turns to summarize.", ("messages",)),
    Prompt("system/low-battery", "Low battery", BOTH,
           "The spoken complaint when StackChan needs charging. Gets the battery percentage and previous line."),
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
