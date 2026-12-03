"""Shared test helpers: temp copies of the shipped prompts and settings, so tests never edit the real ones."""

import shutil
import tempfile
from pathlib import Path

from stackchan.prompts import Prompts


ROOT = Path(__file__).resolve().parents[1]


def temp_folder(test):
    return Path(test.enterContext(tempfile.TemporaryDirectory()))


def make_prompts(test, personality="Test prompt"):
    """A Prompts store over a temp copy of prompts/, with a stand-in personality."""
    folder = temp_folder(test) / "prompts"
    shutil.copytree(ROOT / "prompts", folder)
    (folder / "personality.md").write_text(personality + "\n", encoding="utf-8")
    return Prompts(folder)


def copy_settings(test):
    """A temp copy of settings.json."""
    file = temp_folder(test) / "settings.json"
    shutil.copy(ROOT / "settings.json", file)
    return file
