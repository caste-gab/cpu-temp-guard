from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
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
    def test_parse_args_defaults_and_custom_values(self):
        parse_args = getattr(cpu_temp_guard, "parse_args", None)
        self.assertTrue(callable(parse_args), "parse_args is not implemented")
        if not callable(parse_args):
            return

        defaults = parse_args([])
        self.assertEqual(defaults.high_temp, 78)
        self.assertEqual(defaults.low_temp, 65)
        self.assertEqual(defaults.min_switch_interval, 300)
        self.assertFalse(defaults.simulate)

        custom = parse_args(
            [
                "--high-temp",
                "82",
                "--low-temp",
                "64",
                "--min-switch-interval",
                "45",
            ]
        )
        self.assertEqual(custom.high_temp, 82)
        self.assertEqual(custom.low_temp, 64)
        self.assertEqual(custom.min_switch_interval, 45)

    def test_parse_args_rejects_invalid_values(self):
        parse_args = getattr(cpu_temp_guard, "parse_args", None)
        self.assertTrue(callable(parse_args), "parse_args is not implemented")
        if not callable(parse_args):
            return

        invalid_options = (
            ["--high-temp", "nan"],
            ["--low-temp", "inf"],
            ["--high-temp", "65", "--low-temp", "65"],
            ["--min-switch-interval", "-1"],
            ["--min-switch-interval", "nan"],
        )
        for options in invalid_options:
            with self.subTest(options=options), redirect_stderr(
                StringIO()
            ), self.assertRaises(SystemExit):
                parse_args(options)

    def test_parse_sample_reads_cpu_temperature_and_power_source(self):
        sample = '{"temp":{"cpu_temp_avg":81.5},"battery_plugged":true}'
        self.assertEqual(parse_sample(sample), (81.5, True))

    def test_hysteresis_changes_only_at_thresholds(self):
        self.assertEqual(desired_mode(78, 0), 1)
        self.assertEqual(desired_mode(65, 1), 0)
        self.assertEqual(desired_mode(70, 1), 1)
        self.assertEqual(desired_mode(70, 0), 0)

    def test_desired_mode_uses_custom_thresholds(self):
        try:
            hot_mode = desired_mode(76, 0, high_temp=75, low_temp=60)
            cool_mode = desired_mode(59, 1, high_temp=75, low_temp=60)
        except TypeError:
            self.fail("desired_mode does not accept configured thresholds")

        self.assertEqual(hot_mode, 1)
        self.assertEqual(cool_mode, 0)

    def test_switch_allowed_respects_cooldown(self):
        switch_allowed = getattr(cpu_temp_guard, "switch_allowed", None)
        self.assertTrue(callable(switch_allowed), "switch_allowed is not implemented")
        if not callable(switch_allowed):
            return

        self.assertTrue(switch_allowed(100, None, 300))
        self.assertFalse(switch_allowed(399, 100, 300))
        self.assertTrue(switch_allowed(400, 100, 300))
        self.assertTrue(switch_allowed(100, 100, 0))

    def test_apply_mode_change_starts_cooldown_after_success(self):
        apply_mode_change = getattr(cpu_temp_guard, "apply_mode_change", None)
        self.assertTrue(
            callable(apply_mode_change), "apply_mode_change is not implemented"
        )
        if not callable(apply_mode_change):
            return

        current_modes = {"-c": 1}
        changed_sources = set()
        with patch("cpu_temp_guard.set_mode") as set_mode:
            with patch("cpu_temp_guard.time.monotonic", return_value=450):
                last_change = apply_mode_change(
                    "-c", 0, current_modes, changed_sources
                )

        set_mode.assert_called_once_with("-c", 0)
        self.assertEqual(last_change, 450)
        self.assertEqual(current_modes["-c"], 0)
        self.assertEqual(changed_sources, {"-c"})

    def test_failed_mode_change_does_not_start_cooldown(self):
        apply_mode_change = getattr(cpu_temp_guard, "apply_mode_change", None)
        self.assertTrue(
            callable(apply_mode_change), "apply_mode_change is not implemented"
        )
        if not callable(apply_mode_change):
            return

        current_modes = {"-c": 1}
        changed_sources = set()
        failure = subprocess.CalledProcessError(1, ["sudo"])
        with patch("cpu_temp_guard.set_mode", side_effect=failure):
            with patch("cpu_temp_guard.time.monotonic") as monotonic:
                with self.assertRaises(subprocess.CalledProcessError):
                    apply_mode_change("-c", 0, current_modes, changed_sources)

        monotonic.assert_not_called()
        self.assertEqual(current_modes["-c"], 1)
        self.assertEqual(changed_sources, set())

    def test_simulation_runs_without_system_commands(self):
        output = StringIO()
        errors = StringIO()
        with patch("cpu_temp_guard.shutil.which", return_value=None) as which, \
                patch("cpu_temp_guard.subprocess.run") as run, \
                patch("cpu_temp_guard.read_sample") as read_sample, \
                patch("cpu_temp_guard.time.sleep") as sleep, \
                redirect_stdout(output), redirect_stderr(errors):
            result = cpu_temp_guard.main(["--simulate"])

        self.assertEqual(result, 0)
        self.assertIn("[SIMULATION +5s]", output.getvalue())
        self.assertIn("power adapter, simulated", output.getvalue())
        self.assertIn(
            "minimum switch interval has not elapsed", output.getvalue()
        )
        self.assertIn("[SIMULATION +305s]", output.getvalue())
        which.assert_not_called()
        run.assert_not_called()
        read_sample.assert_not_called()
        sleep.assert_not_called()

    def test_main_reports_sudo_failure_without_interactive_terminal(self):
        authorize_sudo = getattr(cpu_temp_guard, "authorize_sudo", None)
        self.assertTrue(
            callable(authorize_sudo), "authorize_sudo is not implemented"
        )
        if not callable(authorize_sudo):
            return

        errors = StringIO()
        failure = subprocess.CalledProcessError(1, ["sudo", "-v"])
        with patch("cpu_temp_guard.shutil.which", return_value="/usr/bin/macmon"), \
                patch("cpu_temp_guard.subprocess.run", side_effect=failure) as run, \
                patch("cpu_temp_guard.sys.stdin", StringIO()), \
                patch("cpu_temp_guard.signal.signal"), redirect_stderr(errors):
            result = cpu_temp_guard.main([])

        self.assertEqual(result, 1)
        self.assertIn("interactive Terminal", errors.getvalue())
        self.assertIn("sudo -v", errors.getvalue())
        run.assert_called_once_with(["sudo", "-v"], check=True)

    def test_set_mode_reports_failure_without_interactive_terminal(self):
        failure = subprocess.CalledProcessError(1, ["sudo", "pmset"])
        with patch("cpu_temp_guard.subprocess.run", side_effect=failure):
            with patch("cpu_temp_guard.sys.stdin", StringIO()):
                try:
                    cpu_temp_guard.set_mode("-c", 1)
                except RuntimeError as error:
                    self.assertIn("interactive Terminal", str(error))
                except subprocess.CalledProcessError:
                    self.fail("set_mode did not explain the missing terminal")
                else:
                    self.fail("set_mode did not report the failed sudo command")

    def test_real_status_lines_always_show_power_source(self):
        settings = subprocess.CompletedProcess(
            [], 0, stdout="Battery Power:\n lowpowermode 0\n"
            "AC Power:\n lowpowermode 0\n"
        )
        output = StringIO()
        with patch("cpu_temp_guard.shutil.which", return_value="/usr/bin/macmon"), \
                patch("cpu_temp_guard.subprocess.run", return_value=settings), \
                patch("cpu_temp_guard.read_sample", side_effect=[(68, True), (68, False)]), \
                patch("cpu_temp_guard.time.sleep", side_effect=[None, KeyboardInterrupt]), \
                patch("cpu_temp_guard.signal.signal"), redirect_stdout(output):
            self.assertEqual(cpu_temp_guard.main([]), 0)

        status_lines = [
            line for line in output.getvalue().splitlines() if "°C —" in line
        ]
        self.assertEqual(
            status_lines,
            [
                "68.0°C — Normal mode (power adapter)",
                "68.0°C — Normal mode (battery)",
            ],
        )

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

    def test_startup_message_uses_custom_thresholds(self):
        try:
            message = format_startup_message(82, 64)
        except TypeError:
            self.fail("format_startup_message does not accept configured thresholds")

        self.assertIn("82°C = Low Power Mode", message)
        self.assertIn("64°C = Normal mode", message)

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
