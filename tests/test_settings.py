import json
import os
import subprocess
import sys
import unittest

from stackchan import settings as config
from stackchan.prompts import REGISTRY, Prompts, check
from stackchan.settings import Conflict, Invalid, SettingsError, SettingsFile, etag, load, schema, settings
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
        data = json.loads(file.read_text(encoding="utf-8"))
        data["paths"]["memory"] = "/tmp/elsewhere.sqlite"
        file.write_text(json.dumps(data), encoding="utf-8")
        loaded = load(file)
        self.assertEqual(loaded.path("prompts"), file.parent / "prompts")
        self.assertEqual(str(loaded.path("memory")), "/tmp/elsewhere.sqlite")

    def test_environment_names_the_file(self):
        file = copy_settings(self)
        found = subprocess.run([sys.executable, "-c", "from stackchan.settings import FILE; print(FILE)"],
                               env={**os.environ, "STACKCHAN_SETTINGS": str(file)}, capture_output=True, text=True,
                               check=True)
        self.assertEqual(found.stdout.strip(), str(file.resolve()))

    def test_bad_files_explain_themselves(self):
        folder = temp_folder(self)
        with self.assertRaisesRegex(SettingsError, "missing"):
            load(folder / "settings.json")
        (folder / "settings.json").write_text("{", encoding="utf-8")
        with self.assertRaisesRegex(SettingsError, "not valid JSON"):
            load(folder / "settings.json")
        data = json.loads((ROOT / "settings.json").read_text(encoding="utf-8"))
        data["realtime"]["web_search"]["timeout_s"] = 0
        (folder / "settings.json").write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(SettingsError, r"realtime\.web_search\.timeout_s: Input should be greater than 0"):
            load(folder / "settings.json")

    def test_validation_names_each_field(self):
        data = json.loads((ROOT / "settings.json").read_text(encoding="utf-8"))
        data["server"]["port"] = "twelve"
        data["local"]["summary"]["keep_messages"] = 1
        data["local"]["lmstudio_url"] = "http://127.0.0.1:1234/"
        data["speech"]["languages"]["german"] = "d"
        data["vad"] = {"aggressiveness": 2}  # robot constants live in code, not here
        with self.assertRaises(Invalid) as caught:
            config.validate(data)
        self.assertEqual({error["path"] for error in caught.exception.errors},
                         {"server.port", "local.summary.keep_messages", "local.lmstudio_url", "speech.voices", "vad"})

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
        self.assertEqual(prompts.format("local/memory-summary", messages="hi"), "Write {notes}:\nhi")

    def test_reload_keeps_a_deleted_prompt(self):
        prompts = make_prompts(self)
        prompts.file("system/camera").unlink()
        with self.assertLogs(level="WARNING"):
            prompts.reload()
        self.assertTrue(prompts["system/camera"])


if __name__ == "__main__":
    unittest.main()
