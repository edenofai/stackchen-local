"""Regression checks against the firmware that ESP-IDF compiles and the patch shipped from it."""

import json
from pathlib import Path
import subprocess
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
BOARD = ROOT / "firmware/main"
XIAOZHI = ROOT / "firmware/xiaozhi-esp32/main"


class SagaReleaseTest(unittest.TestCase):
    def test_distributed_patch_matches_firmware(self):
        subprocess.run([sys.executable, ROOT / "tools/generate_saga_patch.py", "--check"], check=True)

    def test_dependency_fetch_keeps_the_vendored_xiaozhi(self):
        repos = json.loads((ROOT / "firmware/repos.json").read_text())
        self.assertNotIn("xiaozhi-esp32", [repo["path"] for repo in repos])

    def test_preserves_speech_priority(self):
        audio = (XIAOZHI / "audio/audio_service.cc").read_text()
        self.assertRegex(audio, r'"opus_codec",[^,]+, this, 4, &opus_codec_task_handle_\);')

    def test_negotiates_lip_sync_by_the_name_the_bridge_answers(self):
        protocol = (XIAOZHI / "protocols/websocket_protocol.cc").read_text()
        self.assertIn('cJSON_AddBoolToObject(features, "saga_viseme_v1", true);', protocol)

    def test_preserves_mouth_animation_for_plain_notifications(self):
        display = " ".join((BOARD / "hal/board/stackchan_display.cc").read_text().split())
        self.assertIn("speaking && (Application::GetInstance().GetDeviceState() == kDeviceStateNotifying || "
                      "!lipsync::Visemes().enabled())", display)
        self.assertIn("else if (!animate_mouth && speaking_modifier_id_ >= 0) { "
                      "stackchan.removeModifier(speaking_modifier_id_); avatar.mouth().setWeight(0);", display)

    def test_only_completed_playback_consumes_a_battery_warning(self):
        app = " ".join((XIAOZHI / "application.cc").read_text().split())
        self.assertIn("if (success) { battery_warnings_.spoken_stage = battery_warnings_.stage; "
                      "++battery_reminders_played_;", app)
        self.assertEqual(app.count("battery_warnings_.spoken_stage ="), 1)

    def test_bounds_servo_reads_before_touching_the_bus(self):
        servo = " ".join((BOARD / "stackchan/motion/servo.cpp").read_text().split())
        self.assertIn("else if (_auto_torque_release_enabled && now - _last_torque_check_tick >= 250) { "
                      "_last_torque_check_tick = now; if (getTorqueEnabled() && !isMoving()) {", servo)

    def test_startup_skips_login_message_and_automatic_upgrade(self):
        app = (XIAOZHI / "application.cc").read_text()
        startup = app.split("void Application::CheckNewVersion() {", 1)[1].split("\n}", 1)[0]
        protocol = app.split("void Application::InitializeProtocol() {", 1)[1].split("\n}", 1)[0]
        self.assertNotIn("LOADING_PROTOCOL", protocol)
        self.assertNotIn("UpgradeFirmware(", startup)
        self.assertIn("ota_->CheckVersion()", startup)
        self.assertIn("ota_->MarkCurrentVersionValid()", startup)
