"""Catch a stale replacement of the distributed patch, even if it drops its own tests."""

from pathlib import Path
import unittest


PATCH = Path(__file__).resolve().parents[1] / "patches/stackchan-v1.6.2-saga.patch"


def additions(path):
    section = PATCH.read_text().split(f"diff --git a/{path} b/{path}\n", 1)[1].split("\ndiff --git ", 1)[0]
    return "\n".join(line[1:].strip() for line in section.splitlines()
                     if line.startswith("+") and not line.startswith("+++ "))


class SagaReleaseTest(unittest.TestCase):
    def test_patch_preserves_speech_priority(self):
        vendor = additions("firmware/patches/xiaozhi-esp32.patch")
        self.assertRegex(vendor, r'(?m)^\+\s*"opus_codec",[^,]+, this, 4, &opus_codec_task_handle_\);$')

    def test_patch_asks_for_lip_sync_by_the_name_the_bridge_answers(self):
        self.assertIn('cJSON_AddBoolToObject(features, "saga_viseme_v1", true);',
                      additions("firmware/patches/xiaozhi-esp32.patch"))

    def test_patch_preserves_mouth_animation_for_plain_notifications(self):
        display = " ".join(additions("firmware/main/hal/board/stackchan_display.cc").split())
        self.assertIn("speaking && (Application::GetInstance().GetDeviceState() == kDeviceStateNotifying || "
                      "!lipsync::Visemes().enabled())", display)
        self.assertIn("else if (!animate_mouth && speaking_modifier_id_ >= 0) { "
                      "stackchan.removeModifier(speaking_modifier_id_); avatar.mouth().setWeight(0);", display)

    def test_only_completed_playback_consumes_a_battery_warning(self):
        vendor = additions("firmware/patches/xiaozhi-esp32.patch")
        self.assertRegex(vendor, r"if \(success\) \{\n\+\s*battery_warnings_\.spoken_stage = battery_warnings_\.stage;\n"
                                 r"\+\s*\+\+battery_reminders_played_;")
        self.assertEqual(vendor.count("battery_warnings_.spoken_stage ="), 1)

    def test_patch_bounds_servo_reads_before_touching_the_bus(self):
        servo = additions("firmware/main/stackchan/motion/servo.cpp")
        self.assertIn("else if (_auto_torque_release_enabled && now - _last_torque_check_tick >= 250) {\n"
                      "_last_torque_check_tick = now;\n"
                      "if (getTorqueEnabled() && !isMoving()) {", servo)
