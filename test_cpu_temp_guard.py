import unittest
import subprocess
from unittest.mock import patch

import cpu_temp_guard
from cpu_temp_guard import (
    desired_mode,
    format_status,
    format_startup_message,
    parse_power_modes,
    parse_sample,
)


class CpuTempGuardTests(unittest.TestCase):
    def test_parse_sample_reads_cpu_temperature_and_power_source(self):
        sample = '{"temp":{"cpu_temp_avg":81.5},"battery_plugged":true}'
        self.assertEqual(parse_sample(sample), (81.5, True))

    def test_hysteresis_changes_only_at_thresholds(self):
        self.assertEqual(desired_mode(78, 0), 1)
        self.assertEqual(desired_mode(65, 1), 0)
        self.assertEqual(desired_mode(70, 1), 1)
        self.assertEqual(desired_mode(70, 0), 0)

    def test_status_messages_are_in_english(self):
        self.assertEqual(
            format_status(82.4, 1, True),
            "82.4°C — Low Power Mode (power adapter)",
        )
        self.assertEqual(format_status(68, 0), "68.0°C — Normal mode")

    def test_startup_message_uses_current_thresholds(self):
        self.assertEqual(
            format_startup_message(),
            "Temperature monitoring active (78°C = Low Power Mode, "
            "65°C = Normal mode). Press Ctrl+C to stop.",
        )

    def test_parse_power_modes_preserves_battery_and_ac_settings(self):
        settings = """Battery Power:
 lowpowermode         0
AC Power:
 lowpowermode         1
"""
        self.assertEqual(parse_power_modes(settings), {"-b": 0, "-c": 1})

    def test_failed_mode_change_is_not_marked_for_restore(self):
        current_modes = {"-c": 1}
        changed_sources = set()
        failure = subprocess.CalledProcessError(1, ["sudo"])

        with patch("cpu_temp_guard.set_mode", side_effect=failure):
            with self.assertRaises(subprocess.CalledProcessError):
                cpu_temp_guard.update_mode(
                    "-c", 0, current_modes, changed_sources
                )

        self.assertEqual(current_modes["-c"], 1)
        self.assertEqual(changed_sources, set())


if __name__ == "__main__":
    unittest.main()
