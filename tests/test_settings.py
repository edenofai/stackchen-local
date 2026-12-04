import json
import os
import subprocess
import sys
import unittest

from stackchan import settings as config
from stackchan.prompts import REGISTRY, PromptError, Prompts, check
from stackchan.settings import (ASR_MODELS, REALTIME_MODELS, REALTIME_VOICES, TTS_MODELS, Conflict, Invalid,
                                SettingsError, SettingsFile, etag, kokoro, load, schema, settings)
from support import ROOT, copy_settings, make_prompts, temp_folder


class SettingsTest(unittest.TestCase):
    def test_shipped_settings_load(self):
        self.assertEqual(load(ROOT / "settings.json"), settings)
        self.assertEqual(settings.path("memory"), ROOT / "memory.sqlite")

    def test_schema_file_is_current(self):
        """Regenerate with: uv run python -m stackchan.settings"""
        self.assertEqual(json.loads((ROOT / "settings.schema.json").read_text(encoding="utf-8")), schema())

    def test_shipped_file_is_canonical(self):
        """The admin page rewrites settings.json in this form, so its saves leave no unrelated diff."""
        file = copy_settings(self)
        data, tag = SettingsFile(file).read()
        before = file.read_text(encoding="utf-8")
        SettingsFile(file).save(data, tag)
        self.assertEqual(file.read_text(encoding="utf-8"), before)

    def test_paths_resolve_against_the_settings_folder(self):
        file = copy_settings(self)
        loaded = load(file)
        self.assertEqual(loaded.path("prompts"), file.parent / "prompts")
        self.assertEqual(loaded.path("memory"), file.parent / "memory.sqlite")

    def test_dropdowns_offer_the_shipped_values(self):
        """The console preselects each shipped value from its list, not as an unlisted extra."""
        self.assertIn(settings.realtime.model, REALTIME_MODELS)
        self.assertIn(settings.realtime.voice, REALTIME_VOICES)
        self.assertIn(settings.speech.asr, ASR_MODELS)
        self.assertIn(settings.speech.tts, TTS_MODELS)
        for language, voice in settings.speech.voices:
            self.assertIn(voice, kokoro(language))
            for option in kokoro(language):  # and validation accepts every voice the dropdown offers
                config.Voices.model_validate({**settings.speech.voices.model_dump(), language: option})

    def test_environment_names_the_file(self):
        file = copy_settings(self)
        found = subprocess.run([sys.executable, "-c", "from stackchan.settings import FILE; print(FILE)"],
                               env={**os.environ, "STACKCHAN_SETTINGS": str(file)}, capture_output=True, text=True,
                               check=True)
        self.assertEqual(found.stdout.strip(), str(file.resolve()))

    def test_reasoning_defaults_to_low(self):
        """A settings.json from before the reasoning setting still loads, thinking a little before each reply."""
        data = json.loads((ROOT / "settings.json").read_text(encoding="utf-8"))
        del data["local"]["reasoning"]
        self.assertEqual(config.validate(data).local.reasoning, "low")
        with self.assertRaises(Invalid):
            config.validate({**data, "local": {**data["local"], "reasoning": "maximum"}})

    def test_bad_files_explain_themselves(self):
        folder = temp_folder(self)
        with self.assertRaisesRegex(SettingsError, "missing"):
            load(folder / "settings.json")
        (folder / "settings.json").write_text("{", encoding="utf-8")
        with self.assertRaisesRegex(SettingsError, "not valid JSON"):
            load(folder / "settings.json")
        data = json.loads((ROOT / "settings.json").read_text(encoding="utf-8"))
        data["server"]["port"] = 0
        (folder / "settings.json").write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(SettingsError, r"server\.port: Input should be greater than or equal to 1"):
            load(folder / "settings.json")

    def test_validation_names_each_field(self):
        data = json.loads((ROOT / "settings.json").read_text(encoding="utf-8"))
        data["server"]["port"] = "twelve"
        data["server"]["log_level"] = "DEBUG"  # fixed in code now
        data["speech"]["voices"]["spanish"] = "ff_siwis"
        data["speech"]["voices"]["german"] = "af_bella"  # one row per supported language
        data["vad"] = {"aggressiveness": 2}  # robot constants live in code, not here
        with self.assertRaises(Invalid) as caught:
            config.validate(data)
        errors = {error["path"]: error["message"] for error in caught.exception.errors}
        self.assertEqual(set(errors), {"server.port", "server.log_level", "speech.voices.spanish",
                                       "speech.voices.german", "vad"})
        self.assertEqual(errors["speech.voices.spanish"], "ff_siwis is not a Spanish voice")

    def test_save_checks_the_etag_and_keeps_the_schema_link(self):
        file = copy_settings(self)
        store = SettingsFile(file)
        data, tag = store.read()
        data["server"]["port"] = 12801
        with self.assertRaises(Conflict):
            store.save(data, etag("something older"))
        new_tag = store.save(data, tag)
        saved = json.loads(file.read_text(encoding="utf-8"))
        self.assertEqual((saved["$schema"], saved["server"]["port"]), ("./settings.schema.json", 12801))
        self.assertEqual(new_tag, etag(file.read_text(encoding="utf-8")))


class PromptsTest(unittest.TestCase):
    def test_shipped_prompts_are_valid(self):
        prompts = Prompts(ROOT / "prompts")
        for name, prompt in REGISTRY.items():
            self.assertEqual(check(prompt, prompts[name]), [], name)
        files = {path.relative_to(ROOT / "prompts").with_suffix("").as_posix()
                 for path in (ROOT / "prompts").rglob("*.md")}
        self.assertEqual(files, set(REGISTRY))  # no stray prompt files that nothing reads

    def test_save_validates_and_checks_the_etag(self):
        prompts = make_prompts(self)
        summary = prompts["local/memory-summary"]
        with self.assertRaisesRegex(Invalid, r"Keep \{messages\}"):
            prompts.save("local/memory-summary", "Summarize.", etag(summary))
        with self.assertRaisesRegex(Invalid, "literal brace"):
            prompts.save("local/memory-summary", "Use {braces} here.\n{messages}", etag(summary))
        with self.assertRaisesRegex(Invalid, "Write something"):
            prompts.save("personality", "  \n", etag(prompts["personality"]))
        with self.assertRaises(Conflict):
            prompts.save("personality", "New.", etag("stale"))
        # Braces are only special in prompts with placeholders.
        prompts.save("personality", "Say {hi} like this.\r\n", etag(prompts["personality"]))
        self.assertEqual(prompts.file("personality").read_text(encoding="utf-8"), "Say {hi} like this.\n")
        self.assertEqual(prompts["personality"], "Say {hi} like this.")
        prompts.save("local/memory-summary", "Write {{notes}}:\n{messages}", etag(summary))
        self.assertEqual(prompts["local/memory-summary"].format(messages="hi"), "Write {notes}:\nhi")

    def test_reload_keeps_a_deleted_prompt(self):
        prompts = make_prompts(self)
        prompts.file("system/spoken").unlink()
        with self.assertLogs(level="WARNING"):
            prompts.reload()
        self.assertTrue(prompts["system/spoken"])

    def test_hand_edits_meet_the_same_checks(self):
        prompts = make_prompts(self)
        name, before = "local/memory-summary", prompts["local/memory-summary"]
        prompts.file(name).write_text(before.replace("{messages}", "{turns}"), encoding="utf-8")
        with self.assertLogs(level="WARNING") as logs:
            prompts.reload()
        self.assertIn("memory-summary.md. Keep {messages}", logs.output[0])
        self.assertEqual(prompts[name], before)
        with self.assertRaisesRegex(PromptError, r"memory-summary\.md\. Keep \{messages\}"):
            Prompts(prompts.folder)  # and the bridge refuses to start on it
        # The page shows the text in use, and saving over the broken file works.
        prompts.save(name, before, etag(prompts[name]))
        self.assertEqual(prompts.file(name).read_text(encoding="utf-8"), before + "\n")


if __name__ == "__main__":
    unittest.main()
