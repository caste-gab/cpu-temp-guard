from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import logging
import os
from pathlib import Path
import stat
import tempfile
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
    read_sample,
)


class InteractiveInput(StringIO):
    def isatty(self):
        return True


class InteractiveOutput(StringIO):
    def isatty(self):
        return True


class CpuTempGuardTests(unittest.TestCase):
    def tearDown(self):
        logger = getattr(cpu_temp_guard, "LOGGER", None)
        if logger is not None:
            for handler in list(logger.handlers):
                logger.removeHandler(handler)
                handler.close()
            logger.addHandler(logging.NullHandler())

    def write_test_settings(self, path, **overrides):
        settings = {
            "high_temp": 78,
            "low_temp": 65,
            "min_switch_interval": 10,
            "simulate": False,
        }
        settings.update(overrides)
        path.write_text(json.dumps(settings))
        return settings

    def test_parse_args_defaults_and_custom_values(self):
        parse_args = getattr(cpu_temp_guard, "parse_args", None)
        self.assertTrue(callable(parse_args), "parse_args is not implemented")
        if not callable(parse_args):
            return

        defaults = parse_args([])
        self.assertEqual(defaults.high_temp, 78)
        self.assertEqual(defaults.low_temp, 65)
        self.assertEqual(defaults.min_switch_interval, 10)
        self.assertFalse(defaults.simulate)
        self.assertTrue(hasattr(defaults, "explicit_options"))
        self.assertEqual(defaults.explicit_options, frozenset())
        self.assertTrue(hasattr(defaults, "menu"))
        self.assertFalse(defaults.menu)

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
        self.assertEqual(
            custom.explicit_options,
            frozenset({"high_temp", "low_temp", "min_switch_interval"}),
        )

    def test_parse_args_tracks_menu_and_simulation(self):
        try:
            args = cpu_temp_guard.parse_args(["--menu", "--simulate"])
        except SystemExit as error:
            self.fail(f"parse_args does not accept --menu: {error}")

        self.assertTrue(args.menu)
        self.assertTrue(args.simulate)

    def test_parse_args_tracks_reset_settings(self):
        try:
            args = cpu_temp_guard.parse_args(["--reset-settings"])
        except SystemExit as error:
            self.fail(f"parse_args does not accept --reset-settings: {error}")

        self.assertTrue(args.reset_settings)

    def test_parse_args_rejects_reset_with_other_options(self):
        for options in (
            ["--menu"],
            ["--simulate"],
            ["--high-temp", "80"],
            ["--low-temp", "60"],
            ["--min-switch-interval", "5"],
        ):
            with self.subTest(options=options):
                errors = StringIO()
                with redirect_stderr(errors), self.assertRaises(SystemExit):
                    cpu_temp_guard.parse_args(["--reset-settings", *options])

                self.assertIn("--reset-settings cannot be combined", errors.getvalue())

    def test_settings_round_trip_and_are_private(self):
        save_settings = getattr(cpu_temp_guard, "save_settings", None)
        load_settings = getattr(cpu_temp_guard, "load_settings", None)
        self.assertTrue(callable(save_settings), "save_settings is not implemented")
        self.assertTrue(callable(load_settings), "load_settings is not implemented")
        if not callable(save_settings) or not callable(load_settings):
            return

        settings = {
            "high_temp": 82.0,
            "low_temp": 62.0,
            "min_switch_interval": 25.0,
            "simulate": True,
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            save_settings(path, settings)

            self.assertEqual(load_settings(path), settings)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_missing_settings_load_as_none(self):
        load_settings = getattr(cpu_temp_guard, "load_settings", None)
        self.assertTrue(callable(load_settings), "load_settings is not implemented")
        if not callable(load_settings):
            return

        with tempfile.TemporaryDirectory() as directory:
            self.assertIsNone(load_settings(Path(directory) / "missing.json"))

    def test_validate_settings_rejects_invalid_values_and_schema(self):
        validate_settings = getattr(cpu_temp_guard, "validate_settings", None)
        self.assertTrue(
            callable(validate_settings), "validate_settings is not implemented"
        )
        if not callable(validate_settings):
            return

        valid = {
            "high_temp": 78,
            "low_temp": 65,
            "min_switch_interval": 10,
            "simulate": False,
        }
        invalid_settings = (
            {**valid, "high_temp": float("nan")},
            {**valid, "low_temp": float("inf")},
            {**valid, "low_temp": 78},
            {**valid, "min_switch_interval": -1},
            {**valid, "min_switch_interval": float("nan")},
            {**valid, "simulate": 1},
            {**valid, "extra": True},
            {key: value for key, value in valid.items() if key != "low_temp"},
        )
        for settings in invalid_settings:
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                validate_settings(settings)

    def test_load_settings_rejects_malformed_json(self):
        load_settings = getattr(cpu_temp_guard, "load_settings", None)
        self.assertTrue(callable(load_settings), "load_settings is not implemented")
        if not callable(load_settings):
            return

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            path.write_text("{")

            with self.assertRaises(ValueError):
                load_settings(path)

    def test_failed_settings_replace_preserves_previous_file(self):
        save_settings = getattr(cpu_temp_guard, "save_settings", None)
        load_settings = getattr(cpu_temp_guard, "load_settings", None)
        self.assertTrue(callable(save_settings), "save_settings is not implemented")
        self.assertTrue(callable(load_settings), "load_settings is not implemented")
        if not callable(save_settings) or not callable(load_settings):
            return

        original = {
            "high_temp": 78,
            "low_temp": 65,
            "min_switch_interval": 10,
            "simulate": False,
        }
        changed = {**original, "high_temp": 82}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            save_settings(path, original)
            with patch("cpu_temp_guard.os.replace", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    save_settings(path, changed)

            self.assertEqual(load_settings(path), original)
            self.assertEqual(list(Path(directory).glob(".settings.json.*")), [])

    def test_resolve_settings_applies_only_explicit_cli_overrides(self):
        resolve_settings = getattr(cpu_temp_guard, "resolve_settings", None)
        self.assertTrue(
            callable(resolve_settings), "resolve_settings is not implemented"
        )
        if not callable(resolve_settings):
            return

        saved = {
            "high_temp": 80,
            "low_temp": 60,
            "min_switch_interval": 30,
            "simulate": True,
        }
        args = cpu_temp_guard.parse_args(
            ["--high-temp", "82", "--min-switch-interval", "12"]
        )

        self.assertEqual(
            resolve_settings(saved, args),
            {
                "high_temp": 82,
                "low_temp": 60,
                "min_switch_interval": 12,
                "simulate": True,
            },
        )
        self.assertEqual(
            saved,
            {
                "high_temp": 80,
                "low_temp": 60,
                "min_switch_interval": 30,
                "simulate": True,
            },
        )

    def test_resolve_settings_cli_simulate_enables_saved_preference(self):
        resolve_settings = getattr(cpu_temp_guard, "resolve_settings", None)
        self.assertTrue(
            callable(resolve_settings), "resolve_settings is not implemented"
        )
        if not callable(resolve_settings):
            return

        saved = {
            "high_temp": 78,
            "low_temp": 65,
            "min_switch_interval": 10,
            "simulate": False,
        }

        self.assertTrue(
            resolve_settings(saved, cpu_temp_guard.parse_args(["--simulate"]))[
                "simulate"
            ]
        )

    def test_cli_values_override_saved_settings_without_persisting(self):
        output = StringIO()
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / "settings.json"
            original = self.write_test_settings(
                settings_path,
                high_temp=80,
                low_temp=60,
                min_switch_interval=30,
                simulate=True,
            )
            with patch("cpu_temp_guard.SETTINGS_PATH", settings_path), \
                    redirect_stdout(output):
                self.assertEqual(
                    cpu_temp_guard.main(
                        [
                            "--high-temp", "85",
                            "--low-temp", "62",
                            "--min-switch-interval", "15",
                        ]
                    ),
                    0,
                )

            self.assertIn("[SIMULATION +20s]", output.getvalue())
            self.assertIn("85.0°C", output.getvalue())
            self.assertIn("62.0°C", output.getvalue())
            self.assertEqual(cpu_temp_guard.load_settings(settings_path), original)

    def test_cli_low_threshold_uses_saved_high_threshold(self):
        output = StringIO()
        errors = StringIO()
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / "settings.json"
            original = self.write_test_settings(
                settings_path,
                high_temp=100,
                low_temp=70,
                simulate=True,
            )
            with patch("cpu_temp_guard.SETTINGS_PATH", settings_path), \
                    redirect_stdout(output), redirect_stderr(errors):
                try:
                    result = cpu_temp_guard.main(["--low-temp", "85"])
                except SystemExit as error:
                    self.fail(
                        "a valid override against saved preferences was rejected: "
                        f"{error}"
                    )

            self.assertEqual(result, 0)
            self.assertIn("100.0°C", output.getvalue())
            self.assertIn("85.0°C", output.getvalue())
            self.assertEqual(cpu_temp_guard.load_settings(settings_path), original)

    def test_menu_seeds_cli_override_against_saved_thresholds(self):
        output = StringIO()
        errors = StringIO()
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / "settings.json"
            original = self.write_test_settings(
                settings_path,
                high_temp=100,
                low_temp=70,
            )
            with (
                patch("cpu_temp_guard.SETTINGS_PATH", settings_path),
                patch("cpu_temp_guard.sys.stdin", InteractiveInput()),
                patch("builtins.input", return_value="q") as read_input,
                redirect_stdout(output),
                redirect_stderr(errors),
            ):
                try:
                    result = cpu_temp_guard.main(["--menu", "--low-temp", "85"])
                except SystemExit as error:
                    self.fail(
                        "the menu rejected a valid override against saved "
                        f"preferences: {error}"
                    )

            self.assertEqual(result, 0)
            self.assertIn("High temperature: 100", output.getvalue())
            self.assertIn("Low temperature: 85", output.getvalue())
            read_input.assert_called_once()
            self.assertEqual(cpu_temp_guard.load_settings(settings_path), original)

    def test_first_run_without_tty_fails_before_system_access(self):
        errors = StringIO()
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / "settings.json"
            state_path = Path(directory) / "state.json"
            lock_path = Path(directory) / "guard.lock"
            log_path = Path(directory) / "guard.log"
            with (
                patch("cpu_temp_guard.SETTINGS_PATH", settings_path),
                patch("cpu_temp_guard.STATE_PATH", state_path),
                patch("cpu_temp_guard.LOCK_PATH", lock_path),
                patch("cpu_temp_guard.LOG_PATH", log_path),
                patch("cpu_temp_guard.sys.stdin", StringIO()),
                patch("cpu_temp_guard.shutil.which") as which,
                patch("cpu_temp_guard.subprocess.run") as run,
                patch("cpu_temp_guard.authorize_sudo") as authorize,
                patch("cpu_temp_guard.read_sample") as read_sample,
                redirect_stderr(errors),
            ):
                result = cpu_temp_guard.main(["--simulate"])

            self.assertEqual(result, 1)
            self.assertIn("interactive", errors.getvalue().lower())
            which.assert_not_called()
            run.assert_not_called()
            authorize.assert_not_called()
            read_sample.assert_not_called()
            self.assertFalse(lock_path.exists())
            self.assertFalse(log_path.exists())

    def test_first_run_requires_menu_even_with_cli_flags(self):
        output = StringIO()
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / "settings.json"
            with (
                patch("cpu_temp_guard.SETTINGS_PATH", settings_path),
                patch("cpu_temp_guard.sys.stdin", InteractiveInput()),
                patch("builtins.input", return_value="q") as read_input,
                patch("cpu_temp_guard.run_simulation") as run_simulation,
                redirect_stdout(output),
            ):
                self.assertEqual(cpu_temp_guard.main(["--simulate"]), 0)

            read_input.assert_called_once()
            run_simulation.assert_not_called()
            self.assertIn("High temperature", output.getvalue())
            self.assertFalse(settings_path.exists())

    def test_menu_requires_tty_when_preferences_exist(self):
        errors = StringIO()
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / "settings.json"
            state_path = Path(directory) / "state.json"
            lock_path = Path(directory) / "guard.lock"
            log_path = Path(directory) / "guard.log"
            self.write_test_settings(settings_path)
            with (
                patch("cpu_temp_guard.SETTINGS_PATH", settings_path),
                patch("cpu_temp_guard.STATE_PATH", state_path),
                patch("cpu_temp_guard.LOCK_PATH", lock_path),
                patch("cpu_temp_guard.LOG_PATH", log_path),
                patch("cpu_temp_guard.sys.stdin", StringIO()),
                patch("cpu_temp_guard.acquire_instance_lock") as acquire_lock,
                patch("cpu_temp_guard.configure_logging") as configure_logging,
                patch("cpu_temp_guard.shutil.which") as which,
                patch("cpu_temp_guard.authorize_sudo") as authorize,
                patch("cpu_temp_guard.subprocess.run") as run,
                patch("cpu_temp_guard.read_sample") as read_sample,
                redirect_stderr(errors),
            ):
                self.assertEqual(cpu_temp_guard.main(["--menu"]), 1)

            self.assertIn("interactive", errors.getvalue().lower())
            acquire_lock.assert_not_called()
            configure_logging.assert_not_called()
            which.assert_not_called()
            authorize.assert_not_called()
            run.assert_not_called()
            read_sample.assert_not_called()

    def test_corrupt_settings_are_not_overwritten(self):
        errors = StringIO()
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / "settings.json"
            state_path = Path(directory) / "state.json"
            lock_path = Path(directory) / "guard.lock"
            log_path = Path(directory) / "guard.log"
            settings_path.write_text("{broken")
            original = settings_path.read_bytes()
            with (
                patch("cpu_temp_guard.SETTINGS_PATH", settings_path),
                patch("cpu_temp_guard.STATE_PATH", state_path),
                patch("cpu_temp_guard.LOCK_PATH", lock_path),
                patch("cpu_temp_guard.LOG_PATH", log_path),
                patch("cpu_temp_guard.acquire_instance_lock") as acquire_lock,
                patch("cpu_temp_guard.configure_logging") as configure_logging,
                patch("cpu_temp_guard.shutil.which") as which,
                patch("cpu_temp_guard.authorize_sudo") as authorize,
                patch("cpu_temp_guard.subprocess.run") as run,
                patch("cpu_temp_guard.read_sample") as read_sample,
                redirect_stderr(errors),
            ):
                self.assertEqual(cpu_temp_guard.main([]), 1)

            self.assertIn("preferences", errors.getvalue().lower())
            self.assertEqual(settings_path.read_bytes(), original)
            acquire_lock.assert_not_called()
            configure_logging.assert_not_called()
            which.assert_not_called()
            authorize.assert_not_called()
            run.assert_not_called()
            read_sample.assert_not_called()

    def test_reset_settings_restores_defaults_without_starting(self):
        expected = {
            "high_temp": 78,
            "low_temp": 65,
            "min_switch_interval": 10,
            "simulate": False,
        }
        initial_contents = (
            "{broken",
            json.dumps(
                {
                    "high_temp": 90,
                    "low_temp": 70,
                    "min_switch_interval": 30,
                    "simulate": True,
                }
            ),
        )
        for initial_content in initial_contents:
            with self.subTest(initial_content=initial_content):
                output = StringIO()
                errors = StringIO()
                with tempfile.TemporaryDirectory() as directory:
                    settings_path = Path(directory) / "settings.json"
                    state_path = Path(directory) / "state.json"
                    lock_path = Path(directory) / "guard.lock"
                    log_path = Path(directory) / "guard.log"
                    settings_path.write_text(initial_content)
                    with (
                        patch("cpu_temp_guard.SETTINGS_PATH", settings_path),
                        patch("cpu_temp_guard.STATE_PATH", state_path),
                        patch("cpu_temp_guard.LOCK_PATH", lock_path),
                        patch("cpu_temp_guard.LOG_PATH", log_path),
                        patch("cpu_temp_guard.run_settings_menu") as run_menu,
                        patch("cpu_temp_guard.run_simulation") as run_simulation,
                        patch("cpu_temp_guard.acquire_instance_lock") as acquire_lock,
                        patch("cpu_temp_guard.configure_logging") as configure_logging,
                        patch("cpu_temp_guard.authorize_sudo") as authorize,
                        patch("cpu_temp_guard.shutil.which") as which,
                        patch("cpu_temp_guard.subprocess.run") as run,
                        patch("cpu_temp_guard.read_sample") as read_sample,
                        redirect_stdout(output),
                        redirect_stderr(errors),
                    ):
                        try:
                            result = cpu_temp_guard.main(["--reset-settings"])
                        except SystemExit as error:
                            self.fail(
                                "main does not accept --reset-settings: "
                                f"{error}"
                            )

                    self.assertEqual(result, 0)
                    self.assertEqual(
                        cpu_temp_guard.load_settings(settings_path), expected
                    )
                    self.assertIn("reset", output.getvalue().lower())
                    self.assertEqual(errors.getvalue(), "")
                    run_menu.assert_not_called()
                    run_simulation.assert_not_called()
                    acquire_lock.assert_not_called()
                    configure_logging.assert_not_called()
                    authorize.assert_not_called()
                    which.assert_not_called()
                    run.assert_not_called()
                    read_sample.assert_not_called()

    def test_reset_settings_reports_save_error(self):
        errors = StringIO()
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / "settings.json"
            with (
                patch("cpu_temp_guard.SETTINGS_PATH", settings_path),
                patch(
                    "cpu_temp_guard.save_settings",
                    side_effect=OSError("disk full"),
                ),
                redirect_stderr(errors),
            ):
                try:
                    result = cpu_temp_guard.main(["--reset-settings"])
                except SystemExit as error:
                    self.fail(f"main does not accept --reset-settings: {error}")

        self.assertEqual(result, 1)
        self.assertIn("could not reset preferences", errors.getvalue().lower())
        self.assertIn("disk full", errors.getvalue())

    def test_settings_menu_q_discards_changes_and_cli_values(self):
        output = StringIO()
        real_settings = subprocess.CompletedProcess(
            [], 0, stdout="Battery Power:\n lowpowermode 0\n"
            "AC Power:\n lowpowermode 0\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / "settings.json"
            state_path = Path(directory) / "state.json"
            log_path = Path(directory) / "guard.log"
            original = self.write_test_settings(settings_path)
            with (
                patch("cpu_temp_guard.SETTINGS_PATH", settings_path),
                patch("cpu_temp_guard.STATE_PATH", state_path),
                patch("cpu_temp_guard.LOG_PATH", log_path),
                patch("cpu_temp_guard.sys.stdin", InteractiveInput()),
                patch("builtins.input", side_effect=["1", "88", "q"]) as read_input,
                patch("cpu_temp_guard.acquire_instance_lock") as acquire_lock,
                patch("cpu_temp_guard.configure_logging") as configure_logging,
                patch("cpu_temp_guard.shutil.which") as which,
                patch("cpu_temp_guard.authorize_sudo") as authorize,
                patch("cpu_temp_guard.subprocess.run", return_value=real_settings) as run,
                patch("cpu_temp_guard.read_sample") as read_sample,
                redirect_stdout(output),
            ):
                self.assertEqual(
                    cpu_temp_guard.main(["--menu", "--high-temp", "84"]), 0
                )

            self.assertIn("High temperature: 84", output.getvalue())
            self.assertEqual(read_input.call_count, 3)
            self.assertEqual(cpu_temp_guard.load_settings(settings_path), original)
            acquire_lock.assert_not_called()
            configure_logging.assert_not_called()
            which.assert_not_called()
            authorize.assert_not_called()
            run.assert_not_called()
            read_sample.assert_not_called()

    def test_settings_menu_w_saves_without_starting(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / "settings.json"
            state_path = Path(directory) / "state.json"
            log_path = Path(directory) / "guard.log"
            self.write_test_settings(settings_path, simulate=True)
            with (
                patch("cpu_temp_guard.SETTINGS_PATH", settings_path),
                patch("cpu_temp_guard.STATE_PATH", state_path),
                patch("cpu_temp_guard.LOG_PATH", log_path),
                patch("cpu_temp_guard.sys.stdin", InteractiveInput()),
                patch("builtins.input", side_effect=["4", "1", "82", "w"]),
                patch("cpu_temp_guard.acquire_instance_lock") as acquire_lock,
                patch("cpu_temp_guard.configure_logging") as configure_logging,
                patch("cpu_temp_guard.shutil.which") as which,
                patch("cpu_temp_guard.authorize_sudo") as authorize,
                patch("cpu_temp_guard.subprocess.run") as run,
                patch("cpu_temp_guard.read_sample") as read_sample,
                redirect_stdout(StringIO()),
            ):
                self.assertEqual(cpu_temp_guard.main(["--menu"]), 0)

            self.assertEqual(
                cpu_temp_guard.load_settings(settings_path)["high_temp"], 82
            )
            self.assertFalse(cpu_temp_guard.load_settings(settings_path)["simulate"])
            acquire_lock.assert_not_called()
            configure_logging.assert_not_called()
            which.assert_not_called()
            authorize.assert_not_called()
            run.assert_not_called()
            read_sample.assert_not_called()

    def test_settings_menu_e_saves_and_starts(self):
        output = StringIO()
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / "settings.json"
            state_path = Path(directory) / "state.json"
            log_path = Path(directory) / "guard.log"
            self.write_test_settings(settings_path)
            with (
                patch("cpu_temp_guard.SETTINGS_PATH", settings_path),
                patch("cpu_temp_guard.STATE_PATH", state_path),
                patch("cpu_temp_guard.LOG_PATH", log_path),
                patch("cpu_temp_guard.sys.stdin", InteractiveInput()),
                patch("builtins.input", side_effect=["4", "e"]),
                patch("cpu_temp_guard.acquire_instance_lock") as acquire_lock,
                patch("cpu_temp_guard.configure_logging") as configure_logging,
                patch("cpu_temp_guard.shutil.which") as which,
                patch("cpu_temp_guard.subprocess.run") as run,
                patch("cpu_temp_guard.read_sample") as read_sample,
                redirect_stdout(output),
            ):
                self.assertEqual(cpu_temp_guard.main(["--menu"]), 0)

            self.assertTrue(cpu_temp_guard.load_settings(settings_path)["simulate"])
            self.assertIn("Simulation only", output.getvalue())
            self.assertIn("[SIMULATION +15s]", output.getvalue())
            acquire_lock.assert_not_called()
            configure_logging.assert_not_called()
            which.assert_not_called()
            run.assert_not_called()
            read_sample.assert_not_called()

    def test_settings_menu_rejects_invalid_values_until_corrected(self):
        run_settings_menu = getattr(cpu_temp_guard, "run_settings_menu", None)
        self.assertTrue(
            callable(run_settings_menu), "run_settings_menu is not implemented"
        )
        if not callable(run_settings_menu):
            return

        output = StringIO()
        settings = {
            "high_temp": 78,
            "low_temp": 65,
            "min_switch_interval": 10,
            "simulate": False,
        }
        with patch("builtins.input", side_effect=["2", "80", "e", "2", "60", "e"]), \
                redirect_stdout(output):
            action, updated = run_settings_menu(settings)

        self.assertEqual(action, "start")
        self.assertEqual(updated["low_temp"], 60)
        self.assertIn("low_temp must be lower than high_temp", output.getvalue())

    def test_settings_menu_eof_at_edit_prompt_exits_without_saving(self):
        run_settings_menu = cpu_temp_guard.run_settings_menu
        settings = {
            "high_temp": 78,
            "low_temp": 65,
            "min_switch_interval": 10,
            "simulate": False,
        }
        with patch("builtins.input", side_effect=["1", EOFError]), \
                redirect_stdout(StringIO()):
            try:
                action, updated = run_settings_menu(settings)
            except EOFError:
                self.fail("end-of-input at an edit prompt should exit the menu")

        self.assertEqual(action, "quit")
        self.assertEqual(updated, settings)

    def test_settings_menu_redraws_in_place_when_stdout_is_tty(self):
        output = InteractiveOutput()
        settings = {
            "high_temp": 78,
            "low_temp": 65,
            "min_switch_interval": 10,
            "simulate": False,
        }
        with patch("cpu_temp_guard.sys.stdout", output), \
                patch("builtins.input", side_effect=["4", "1", "82", "q"]):
            action, updated = cpu_temp_guard.run_settings_menu(settings)

        self.assertEqual(action, "quit")
        self.assertTrue(updated["simulate"])
        self.assertEqual(updated["high_temp"], 82)
        text = output.getvalue()
        menu = "CPU Temperature Guard settings"
        first_menu = text.index(menu)
        first_refresh = text.index("\x1b[u\x1b[J")
        second_menu = text.index(menu, first_menu + 1)
        second_refresh = text.index("\x1b[u\x1b[J", first_refresh + 1)
        third_menu = text.index(menu, second_menu + 1)
        self.assertEqual(text.count("\x1b[s"), 1)
        self.assertEqual(text.count("\x1b[u\x1b[J"), 2)
        self.assertLess(text.index("\x1b[s"), first_menu)
        self.assertLess(first_menu, first_refresh)
        self.assertLess(first_refresh, second_menu)
        self.assertLess(second_menu, second_refresh)
        self.assertLess(second_refresh, third_menu)

    def test_settings_menu_keeps_line_output_when_stdout_is_redirected(self):
        output = StringIO()
        settings = {
            "high_temp": 78,
            "low_temp": 65,
            "min_switch_interval": 10,
            "simulate": False,
        }
        with patch("cpu_temp_guard.sys.stdout", output), \
                patch("builtins.input", side_effect=["4", "q"]):
            action, updated = cpu_temp_guard.run_settings_menu(settings)

        self.assertEqual(action, "quit")
        self.assertTrue(updated["simulate"])
        self.assertEqual(
            output.getvalue().count("CPU Temperature Guard settings"), 2
        )
        self.assertNotIn("\x1b[", output.getvalue())

    def test_parse_args_rejects_invalid_values(self):
        parse_args = getattr(cpu_temp_guard, "parse_args", None)
        self.assertTrue(callable(parse_args), "parse_args is not implemented")
        if not callable(parse_args):
            return

        invalid_options = (
            ["--high-temp", "nan"],
            ["--low-temp", "inf"],
            ["--min-switch-interval", "-1"],
            ["--min-switch-interval", "nan"],
        )
        for options in invalid_options:
            with self.subTest(options=options), redirect_stderr(
                StringIO()
            ), self.assertRaises(SystemExit):
                parse_args(options)

    def test_resolve_settings_rejects_invalid_threshold_relationship(self):
        try:
            args = cpu_temp_guard.parse_args(
                ["--high-temp", "65", "--low-temp", "65"]
            )
        except SystemExit as error:
            self.fail(f"cross-field validation ran before settings resolution: {error}")

        with self.assertRaises(ValueError):
            cpu_temp_guard.resolve_settings(None, args)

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
            with patch("cpu_temp_guard.notify_mode_change", create=True) as notify:
                with patch("cpu_temp_guard.time.monotonic", return_value=450):
                    last_change = apply_mode_change(
                        "-c", 0, current_modes, changed_sources, 80
                    )

        set_mode.assert_called_once_with("-c", 0)
        notify.assert_called_once_with(0, 80)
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
                with patch("cpu_temp_guard.notify_mode_change") as notify:
                    with self.assertRaises(subprocess.CalledProcessError):
                        apply_mode_change(
                            "-c", 0, current_modes, changed_sources, 80
                        )

        monotonic.assert_not_called()
        notify.assert_not_called()
        self.assertEqual(current_modes["-c"], 1)
        self.assertEqual(changed_sources, {"-c"})

    def test_simulation_runs_without_system_commands(self):
        output = StringIO()
        errors = StringIO()
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / "settings.json"
            self.write_test_settings(settings_path)
            with patch("cpu_temp_guard.SETTINGS_PATH", settings_path), \
                    patch("cpu_temp_guard.shutil.which", return_value=None) as which, \
                    patch("cpu_temp_guard.subprocess.run") as run, \
                    patch("cpu_temp_guard.read_sample") as read_sample, \
                    patch("cpu_temp_guard.configure_logging") as configure_logging, \
                    patch("cpu_temp_guard.acquire_instance_lock") as acquire_lock, \
                    patch("cpu_temp_guard.notify_mode_change") as notify, \
                    patch("cpu_temp_guard.time.sleep") as sleep, \
                    redirect_stdout(output), redirect_stderr(errors):
                result = cpu_temp_guard.main(["--simulate"])

        self.assertEqual(result, 0)
        self.assertIn("[SIMULATION +5s]", output.getvalue())
        self.assertIn("power adapter, simulated", output.getvalue())
        self.assertIn("mode change cooldown: 5s remaining", output.getvalue())
        self.assertIn("[SIMULATION +15s]", output.getvalue())
        which.assert_not_called()
        run.assert_not_called()
        read_sample.assert_not_called()
        configure_logging.assert_not_called()
        acquire_lock.assert_not_called()
        notify.assert_not_called()
        sleep.assert_not_called()

    def test_simulation_shows_remaining_cooldown(self):
        output = StringIO()
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / "settings.json"
            self.write_test_settings(settings_path)
            with patch("cpu_temp_guard.SETTINGS_PATH", settings_path), \
                    redirect_stdout(output):
                self.assertEqual(cpu_temp_guard.main(["--simulate"]), 0)

        blocked_line = next(
            line
            for line in output.getvalue().splitlines()
            if line.startswith("[SIMULATION +10s]")
        )
        self.assertEqual(
            blocked_line,
            "[SIMULATION +10s] 65.0°C — Low Power Mode "
            "(power adapter, simulated) — mode change cooldown: 5s remaining",
        )

    def test_main_reports_sudo_failure_without_interactive_terminal(self):
        authorize_sudo = getattr(cpu_temp_guard, "authorize_sudo", None)
        self.assertTrue(
            callable(authorize_sudo), "authorize_sudo is not implemented"
        )
        if not callable(authorize_sudo):
            return

        errors = StringIO()
        failure = subprocess.CalledProcessError(1, ["sudo", "-v"])
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / "settings.json"
            state_path = Path(directory) / "state.json"
            lock_path = Path(directory) / "guard.lock"
            log_path = Path(directory) / "guard.log"
            self.write_test_settings(settings_path)
            with patch("cpu_temp_guard.LOG_PATH", log_path, create=True), \
                    patch("cpu_temp_guard.SETTINGS_PATH", settings_path), \
                    patch("cpu_temp_guard.STATE_PATH", state_path), \
                    patch("cpu_temp_guard.LOCK_PATH", lock_path), \
                    patch("cpu_temp_guard.shutil.which", return_value="/usr/bin/macmon"), \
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
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / "settings.json"
            self.write_test_settings(settings_path)
            with patch("cpu_temp_guard.SETTINGS_PATH", settings_path), \
                    patch("cpu_temp_guard.STATE_PATH", Path(directory) / "state.json"), \
                    patch("cpu_temp_guard.LOCK_PATH", Path(directory) / "guard.lock"), \
                    patch("cpu_temp_guard.LOG_PATH", Path(directory) / "guard.log", create=True), \
                    patch("cpu_temp_guard.shutil.which", return_value="/usr/bin/macmon"), \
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

    def test_real_status_updates_in_place_when_stdout_is_tty(self):
        class TerminalOutput(StringIO):
            def isatty(self):
                return True

        settings = subprocess.CompletedProcess(
            [], 0, stdout="Battery Power:\n lowpowermode 0\n"
            "AC Power:\n lowpowermode 0\n"
        )
        output = TerminalOutput()
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / "settings.json"
            self.write_test_settings(settings_path)
            with (
                patch("cpu_temp_guard.SETTINGS_PATH", settings_path),
                patch("cpu_temp_guard.STATE_PATH", Path(directory) / "state.json"),
                patch("cpu_temp_guard.LOCK_PATH", Path(directory) / "guard.lock"),
                patch("cpu_temp_guard.LOG_PATH", Path(directory) / "guard.log"),
                patch("cpu_temp_guard.shutil.which", return_value="/usr/bin/macmon"),
                patch("cpu_temp_guard.authorize_sudo"),
                patch("cpu_temp_guard.subprocess.run", return_value=settings),
                patch("cpu_temp_guard.set_mode"),
                patch("cpu_temp_guard.notify_mode_change"),
                patch("cpu_temp_guard.read_sample", side_effect=[(80, True), (65, False)]),
                patch("cpu_temp_guard.time.monotonic", side_effect=[0, 0, 1]),
                patch("cpu_temp_guard.time.sleep", side_effect=[None, KeyboardInterrupt]),
                patch("cpu_temp_guard.signal.signal"),
                patch("cpu_temp_guard.sys.stdout", output),
            ):
                self.assertEqual(cpu_temp_guard.main([]), 0)

        text = output.getvalue()
        self.assertEqual(text.count("\r\x1b[K"), 2)
        self.assertIn(
            "\r\x1b[K80.0°C — Low Power Mode (power adapter)", text
        )
        self.assertIn("\r\x1b[K65.0°C — Normal mode (battery)", text)
        self.assertIn("\r\nMonitoring stopped.\n", text)
        self.assertTrue(text.endswith("Initial power-mode settings restored.\n"))

    def test_status_messages_are_in_english(self):
        self.assertEqual(
            format_status(82.4, 1, True),
            "82.4°C — Low Power Mode (power adapter)",
        )
        self.assertEqual(format_status(68, 0), "68.0°C — Normal mode")

    def test_status_reports_rounded_cooldown_remaining(self):
        self.assertEqual(
            format_status(70, 1, True, remaining_seconds=1.2),
            "70.0°C — Low Power Mode (power adapter) — "
            "mode change cooldown: 2s remaining",
        )
        self.assertEqual(format_status(70, 1, True), "70.0°C — Low Power Mode (power adapter)")

    def test_real_loop_shows_remaining_cooldown_only_when_mode_change_is_blocked(self):
        settings = subprocess.CompletedProcess(
            [], 0, stdout="Battery Power:\n lowpowermode 0\n"
            "AC Power:\n lowpowermode 0\n"
        )
        output = StringIO()
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / "settings.json"
            self.write_test_settings(settings_path)
            with patch("cpu_temp_guard.SETTINGS_PATH", settings_path), \
                    patch("cpu_temp_guard.STATE_PATH", Path(directory) / "state.json"), \
                    patch("cpu_temp_guard.LOCK_PATH", Path(directory) / "guard.lock"), \
                    patch("cpu_temp_guard.LOG_PATH", Path(directory) / "guard.log", create=True), \
                    patch("cpu_temp_guard.shutil.which", return_value="/usr/bin/macmon"), \
                    patch("cpu_temp_guard.subprocess.run", return_value=settings), \
                    patch("cpu_temp_guard.read_sample", side_effect=[(80, True), (60, True)]), \
                    patch("cpu_temp_guard.time.monotonic", side_effect=[10, 10, 12]), \
                    patch("cpu_temp_guard.time.sleep", side_effect=[None, KeyboardInterrupt]), \
                    patch("cpu_temp_guard.signal.signal"), redirect_stdout(output):
                self.assertEqual(cpu_temp_guard.main([]), 0)

        status_lines = [
            line for line in output.getvalue().splitlines() if "°C —" in line
        ]
        self.assertEqual(
            status_lines,
            [
                "80.0°C — Low Power Mode (power adapter)",
                "60.0°C — Low Power Mode (power adapter) — "
                "mode change cooldown: 8s remaining",
            ],
        )

    def test_read_sample_retries_transient_failure(self):
        sample = subprocess.CompletedProcess(
            [], 0, stdout='{"temp":{"cpu_temp_avg":81.5},"battery_plugged":true}'
        )
        failure = subprocess.CalledProcessError(1, ["macmon"])
        with patch(
            "cpu_temp_guard.subprocess.run", side_effect=[failure, sample]
        ) as run, patch("cpu_temp_guard.time.sleep") as sleep:
            self.assertEqual(read_sample(), (81.5, True))

        self.assertEqual(run.call_count, 2)
        sleep.assert_called_once_with(1)

    def test_read_sample_retries_invalid_json(self):
        sample = subprocess.CompletedProcess(
            [], 0, stdout='{"temp":{"cpu_temp_avg":70},"battery_plugged":false}'
        )
        malformed = subprocess.CompletedProcess([], 0, stdout="{")
        with patch(
            "cpu_temp_guard.subprocess.run", side_effect=[malformed, sample]
        ) as run, patch("cpu_temp_guard.time.sleep") as sleep:
            self.assertEqual(read_sample(), (70.0, False))

        self.assertEqual(run.call_count, 2)
        sleep.assert_called_once_with(1)

    def test_read_sample_retries_invalid_json_shape(self):
        sample = subprocess.CompletedProcess(
            [], 0, stdout='{"temp":{"cpu_temp_avg":70},"battery_plugged":false}'
        )
        malformed = subprocess.CompletedProcess([], 0, stdout="null")
        with patch(
            "cpu_temp_guard.subprocess.run", side_effect=[malformed, sample]
        ) as run, patch("cpu_temp_guard.time.sleep") as sleep:
            try:
                result = read_sample()
            except AttributeError as error:
                self.fail(f"invalid JSON shape was not retried: {error}")

        self.assertEqual(result, (70.0, False))
        self.assertEqual(run.call_count, 2)
        sleep.assert_called_once_with(1)

    def test_read_sample_waits_between_retries(self):
        sample = subprocess.CompletedProcess(
            [], 0, stdout='{"temp":{"cpu_temp_avg":70},"battery_plugged":false}'
        )
        failure = subprocess.CalledProcessError(1, ["macmon"])
        with patch(
            "cpu_temp_guard.subprocess.run",
            side_effect=[failure, failure, sample],
        ), patch("cpu_temp_guard.time.sleep") as sleep:
            self.assertEqual(read_sample(), (70.0, False))

        self.assertEqual(sleep.call_args_list, [unittest.mock.call(1)] * 2)

    def test_read_sample_gives_up_after_three_attempts(self):
        failures = [
            subprocess.CalledProcessError(1, ["macmon", str(attempt)])
            for attempt in range(3)
        ]
        with patch(
            "cpu_temp_guard.subprocess.run", side_effect=failures
        ) as run, patch("cpu_temp_guard.time.sleep") as sleep:
            with self.assertRaises(subprocess.CalledProcessError) as raised:
                read_sample()

        self.assertIs(raised.exception, failures[-1])
        self.assertEqual(run.call_count, 3)
        self.assertEqual(sleep.call_args_list, [unittest.mock.call(1)] * 2)

    def test_configure_logging_rotates_at_size_limit(self):
        configure_logging = getattr(cpu_temp_guard, "configure_logging", None)
        self.assertTrue(callable(configure_logging), "configure_logging is not implemented")
        if not callable(configure_logging):
            return

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "guard.log"
            logger = configure_logging(path)
            logger.info("first-%s", "A" * 4_800_000)
            logger.info("second-%s", "B" * 300_000)
            for handler in logger.handlers:
                handler.flush()

            backup = Path(f"{path}.1")
            self.assertTrue(backup.exists())
            self.assertIn("first-", backup.read_text())
            self.assertIn("second-", path.read_text())

    def test_real_samples_are_written_to_log(self):
        settings = subprocess.CompletedProcess(
            [], 0, stdout="Battery Power:\n lowpowermode 0\n"
            "AC Power:\n lowpowermode 0\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            log_path = Path(directory) / "guard.log"
            settings_path = Path(directory) / "settings.json"
            self.write_test_settings(settings_path)
            with (
                patch("cpu_temp_guard.SETTINGS_PATH", settings_path),
                patch("cpu_temp_guard.STATE_PATH", Path(directory) / "state.json"),
                patch("cpu_temp_guard.LOCK_PATH", Path(directory) / "guard.lock"),
                patch("cpu_temp_guard.LOG_PATH", log_path, create=True),
                patch("cpu_temp_guard.shutil.which", return_value="/usr/bin/macmon"),
                patch("cpu_temp_guard.subprocess.run", return_value=settings),
                patch("cpu_temp_guard.read_sample", side_effect=[(68, True), (68, False)]),
                patch("cpu_temp_guard.time.sleep", side_effect=[None, KeyboardInterrupt]),
                patch("cpu_temp_guard.signal.signal"),
                redirect_stdout(StringIO()),
            ):
                self.assertEqual(cpu_temp_guard.main([]), 0)

            log = log_path.read_text()
            self.assertEqual(log.count("68.0°C — Normal mode"), 2)

    def test_sample_is_logged_even_if_stdout_write_fails(self):
        class BrokenStatusOutput(StringIO):
            def isatty(self):
                return False

            def write(self, text):
                if "°C —" in text:
                    raise BrokenPipeError("closed pipe")
                return super().write(text)

        settings = subprocess.CompletedProcess(
            [], 0, stdout="Battery Power:\n lowpowermode 0\n"
            "AC Power:\n lowpowermode 0\n"
        )
        errors = StringIO()
        with tempfile.TemporaryDirectory() as directory:
            log_path = Path(directory) / "guard.log"
            settings_path = Path(directory) / "settings.json"
            self.write_test_settings(settings_path)
            with (
                patch("cpu_temp_guard.SETTINGS_PATH", settings_path),
                patch("cpu_temp_guard.STATE_PATH", Path(directory) / "state.json"),
                patch("cpu_temp_guard.LOCK_PATH", Path(directory) / "guard.lock"),
                patch("cpu_temp_guard.LOG_PATH", log_path),
                patch("cpu_temp_guard.shutil.which", return_value="/usr/bin/macmon"),
                patch("cpu_temp_guard.authorize_sudo"),
                patch("cpu_temp_guard.subprocess.run", return_value=settings),
                patch("cpu_temp_guard.read_sample", return_value=(68, True)),
                patch("cpu_temp_guard.signal.signal"),
                patch("cpu_temp_guard.sys.stdout", BrokenStatusOutput()),
                redirect_stderr(errors),
            ):
                self.assertEqual(cpu_temp_guard.main([]), 1)

            self.assertIn("68.0°C — Normal mode (power adapter)", log_path.read_text())

    def test_successful_mode_change_sends_notification(self):
        events = []

        def fake_set_mode(source, mode):
            events.append(("pmset", source, mode))

        def fake_run(command, **_kwargs):
            events.append(("notification", command))
            return subprocess.CompletedProcess(command, 0)

        with (
            patch("cpu_temp_guard.set_mode", side_effect=fake_set_mode),
            patch("cpu_temp_guard.subprocess.run", side_effect=fake_run),
            patch("cpu_temp_guard.time.monotonic", return_value=120),
        ):
            cpu_temp_guard.apply_mode_change("-c", 1, {"-c": 0}, set(), 81.5)

        self.assertEqual(events[0], ("pmset", "-c", 1))
        self.assertEqual(events[1][0], "notification")
        self.assertEqual(events[1][1][0:2], ["/usr/bin/osascript", "-e"])
        self.assertIn("Low Power Mode", events[1][1][2])
        self.assertIn("81.5°C", events[1][1][2])

    def test_notification_failure_is_logged_without_stopping_monitor(self):
        configure_logging = getattr(cpu_temp_guard, "configure_logging", None)
        self.assertTrue(callable(configure_logging), "configure_logging is not implemented")
        if not callable(configure_logging):
            return

        with tempfile.TemporaryDirectory() as directory:
            log_path = Path(directory) / "guard.log"
            configure_logging(log_path)
            failure = subprocess.CalledProcessError(
                1, ["/usr/bin/osascript", "-e"]
            )
            current_modes = {"-c": 0}
            changed_sources = set()
            with (
                patch("cpu_temp_guard.set_mode"),
                patch("cpu_temp_guard.subprocess.run", side_effect=failure),
                patch("cpu_temp_guard.time.monotonic", return_value=90),
            ):
                last_change = cpu_temp_guard.apply_mode_change(
                    "-c", 1, current_modes, changed_sources, 81.5
                )

            log = log_path.read_text()
            self.assertIn("notification failed", log.lower())
            self.assertIn("81.5", log)
            self.assertEqual(last_change, 90)
            self.assertEqual(current_modes, {"-c": 1})
            self.assertEqual(changed_sources, {"-c"})

    def test_saved_modes_round_trip_and_are_private(self):
        save_modes = getattr(cpu_temp_guard, "save_modes", None)
        load_modes = getattr(cpu_temp_guard, "load_modes", None)
        self.assertTrue(callable(save_modes), "save_modes is not implemented")
        self.assertTrue(callable(load_modes), "load_modes is not implemented")
        if not callable(save_modes) or not callable(load_modes):
            return

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "original-modes.json"
            save_modes(path, {"-b": 1, "-c": 0})

            self.assertEqual(load_modes(path), {"-b": 1, "-c": 0})
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

            invalid_modes = (
                {"-b": 2, "-c": 0},
                {"-b": True, "-c": 0},
                {"-b": 0},
                {"-b": 0, "-c": 1, "other": 1},
            )
            for modes in invalid_modes:
                with self.subTest(modes=modes), self.assertRaises(ValueError):
                    save_modes(path, modes)

    def test_save_modes_syncs_parent_directory_after_replace(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "original-modes.json"
            operations = []
            real_fsync = os.fsync
            real_replace = os.replace

            def fsync(descriptor):
                kind = "directory" if stat.S_ISDIR(os.fstat(descriptor).st_mode) else "file"
                operations.append(f"fsync {kind}")
                return real_fsync(descriptor)

            def replace(source, destination):
                operations.append("replace")
                return real_replace(source, destination)

            with (
                patch("cpu_temp_guard.os.fsync", side_effect=fsync),
                patch("cpu_temp_guard.os.replace", side_effect=replace),
            ):
                cpu_temp_guard.save_modes(path, {"-b": 1, "-c": 0})

            self.assertEqual(
                operations, ["fsync file", "replace", "fsync directory"]
            )

    def test_recover_saved_modes_removes_snapshot_after_success(self):
        recover_saved_modes = getattr(cpu_temp_guard, "recover_saved_modes", None)
        self.assertTrue(
            callable(recover_saved_modes), "recover_saved_modes is not implemented"
        )
        if not callable(recover_saved_modes):
            return

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "original-modes.json"
            path.write_text(json.dumps({"-b": 1, "-c": 0}))
            with patch("cpu_temp_guard.set_mode") as set_mode:
                self.assertTrue(recover_saved_modes(path))

            self.assertEqual(
                set_mode.call_args_list,
                [
                    unittest.mock.call("-b", 1),
                    unittest.mock.call("-c", 0),
                ],
            )
            self.assertFalse(path.exists())

    def test_recover_saved_modes_keeps_snapshot_after_failure(self):
        recover_saved_modes = getattr(cpu_temp_guard, "recover_saved_modes", None)
        self.assertTrue(
            callable(recover_saved_modes), "recover_saved_modes is not implemented"
        )
        if not callable(recover_saved_modes):
            return

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "original-modes.json"
            path.write_text(json.dumps({"-b": 1, "-c": 0}))
            failure = subprocess.CalledProcessError(1, ["sudo", "pmset"])
            with patch("cpu_temp_guard.set_mode", side_effect=failure):
                with self.assertRaises(subprocess.CalledProcessError):
                    recover_saved_modes(path)

            self.assertTrue(path.exists())
            self.assertEqual(json.loads(path.read_text()), {"-b": 1, "-c": 0})

    def test_instance_lock_rejects_second_owner_and_releases_on_close(self):
        acquire_instance_lock = getattr(cpu_temp_guard, "acquire_instance_lock", None)
        self.assertTrue(
            callable(acquire_instance_lock), "acquire_instance_lock is not implemented"
        )
        if not callable(acquire_instance_lock):
            return

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "guard.lock"
            first = acquire_instance_lock(path)
            try:
                with self.assertRaises(RuntimeError):
                    acquire_instance_lock(path)
            finally:
                first.close()

            second = acquire_instance_lock(path)
            second.close()

    def test_main_refuses_second_instance_before_sudo_or_pmset(self):
        acquire_instance_lock = getattr(cpu_temp_guard, "acquire_instance_lock", None)
        self.assertTrue(
            callable(acquire_instance_lock), "acquire_instance_lock is not implemented"
        )
        if not callable(acquire_instance_lock):
            return

        with tempfile.TemporaryDirectory() as directory:
            lock_path = Path(directory) / "guard.lock"
            log_path = Path(directory) / "guard.log"
            settings_path = Path(directory) / "settings.json"
            self.write_test_settings(settings_path)
            lock = acquire_instance_lock(lock_path)
            errors = StringIO()
            try:
                with (
                    patch("cpu_temp_guard.LOCK_PATH", lock_path, create=True),
                    patch("cpu_temp_guard.STATE_PATH", Path(directory) / "state.json"),
                    patch("cpu_temp_guard.SETTINGS_PATH", settings_path),
                    patch("cpu_temp_guard.LOG_PATH", log_path, create=True),
                    patch("cpu_temp_guard.shutil.which", return_value="/usr/bin/macmon"),
                    patch("cpu_temp_guard.authorize_sudo") as authorize,
                    patch("cpu_temp_guard.subprocess.run") as run,
                    redirect_stderr(errors),
                ):
                    self.assertEqual(cpu_temp_guard.main([]), 1)
            finally:
                lock.close()

        self.assertIn("already running", errors.getvalue().lower())
        authorize.assert_not_called()
        run.assert_not_called()

    def test_main_recovers_snapshot_before_reading_current_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "original-modes.json"
            lock_path = Path(directory) / "guard.lock"
            log_path = Path(directory) / "guard.log"
            settings_path = Path(directory) / "settings.json"
            state_path.write_text(json.dumps({"-b": 1, "-c": 1}))
            self.write_test_settings(settings_path)
            events = []
            settings = subprocess.CompletedProcess(
                [],
                0,
                stdout="Battery Power:\n lowpowermode 0\n"
                "AC Power:\n lowpowermode 0\n",
            )

            def set_mode(source, mode):
                events.append(("restore", source, mode))

            def read_settings(*args, **_kwargs):
                events.append(("read-settings", args[0]))
                self.assertFalse(state_path.exists())
                return settings

            def stop_before_sampling():
                self.assertTrue(state_path.exists())
                raise KeyboardInterrupt

            output = StringIO()
            with (
                patch("cpu_temp_guard.STATE_PATH", state_path, create=True),
                patch("cpu_temp_guard.SETTINGS_PATH", settings_path),
                patch("cpu_temp_guard.LOCK_PATH", lock_path, create=True),
                patch("cpu_temp_guard.LOG_PATH", log_path, create=True),
                patch("cpu_temp_guard.shutil.which", return_value="/usr/bin/macmon"),
                patch("cpu_temp_guard.authorize_sudo"),
                patch("cpu_temp_guard.subprocess.run", side_effect=read_settings),
                patch("cpu_temp_guard.set_mode", side_effect=set_mode),
                patch("cpu_temp_guard.read_sample", side_effect=stop_before_sampling),
                patch("cpu_temp_guard.signal.signal"),
                redirect_stdout(output),
            ):
                self.assertEqual(cpu_temp_guard.main([]), 0)

            self.assertEqual(
                events,
                [
                    ("restore", "-b", 1),
                    ("restore", "-c", 1),
                    ("read-settings", [cpu_temp_guard.PMSET, "-g", "custom"]),
                ],
            )
            self.assertFalse(state_path.exists())

    def test_main_restores_mode_if_set_is_interrupted(self):
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "original-modes.json"
            lock_path = Path(directory) / "guard.lock"
            log_path = Path(directory) / "guard.log"
            settings_path = Path(directory) / "settings.json"
            self.write_test_settings(settings_path)
            settings = subprocess.CompletedProcess(
                [],
                0,
                stdout="Battery Power:\n lowpowermode 0\n"
                "AC Power:\n lowpowermode 0\n",
            )
            changes = []

            def set_mode(source, mode):
                changes.append((source, mode))
                if mode == 1:
                    raise KeyboardInterrupt

            with (
                patch("cpu_temp_guard.SETTINGS_PATH", settings_path),
                patch("cpu_temp_guard.STATE_PATH", state_path),
                patch("cpu_temp_guard.LOCK_PATH", lock_path),
                patch("cpu_temp_guard.LOG_PATH", log_path, create=True),
                patch("cpu_temp_guard.shutil.which", return_value="/usr/bin/macmon"),
                patch("cpu_temp_guard.authorize_sudo"),
                patch("cpu_temp_guard.subprocess.run", return_value=settings),
                patch("cpu_temp_guard.set_mode", side_effect=set_mode),
                patch("cpu_temp_guard.read_sample", return_value=(80, True)),
                patch("cpu_temp_guard.signal.signal"),
                redirect_stdout(StringIO()),
            ):
                self.assertEqual(cpu_temp_guard.main([]), 0)

            self.assertEqual(changes, [("-c", 1), ("-c", 0)])
            self.assertFalse(state_path.exists())

    def test_main_recovers_saved_modes_even_if_macmon_is_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "original-modes.json"
            lock_path = Path(directory) / "guard.lock"
            log_path = Path(directory) / "guard.log"
            settings_path = Path(directory) / "settings.json"
            state_path.write_text(json.dumps({"-b": 1, "-c": 0}))
            self.write_test_settings(settings_path)
            errors = StringIO()
            with (
                patch("cpu_temp_guard.SETTINGS_PATH", settings_path),
                patch("cpu_temp_guard.STATE_PATH", state_path),
                patch("cpu_temp_guard.LOCK_PATH", lock_path),
                patch("cpu_temp_guard.LOG_PATH", log_path, create=True),
                patch("cpu_temp_guard.shutil.which", return_value=None),
                patch("cpu_temp_guard.authorize_sudo") as authorize,
                patch("cpu_temp_guard.set_mode") as set_mode,
                redirect_stderr(errors),
            ):
                self.assertEqual(cpu_temp_guard.main([]), 1)

            authorize.assert_called_once_with()
            self.assertEqual(
                set_mode.call_args_list,
                [
                    unittest.mock.call("-b", 1),
                    unittest.mock.call("-c", 0),
                ],
            )
            self.assertFalse(state_path.exists())
            self.assertIn("macmon not found", errors.getvalue())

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

    def test_failed_mode_change_is_marked_for_restore(self):
        current_modes = {"-c": 1}
        changed_sources = set()
        failure = subprocess.CalledProcessError(1, ["sudo"])

        with patch("cpu_temp_guard.set_mode", side_effect=failure):
            with self.assertRaises(subprocess.CalledProcessError):
                cpu_temp_guard.update_mode(
                    "-c", 0, current_modes, changed_sources
                )

        self.assertEqual(current_modes["-c"], 1)
        self.assertEqual(changed_sources, {"-c"})


if __name__ == "__main__":
    unittest.main()
