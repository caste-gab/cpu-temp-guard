#!/usr/bin/env python3
"""Monitor CPU temperature and switch power modes at configured thresholds."""

import argparse
import fcntl
import json
import logging
import math
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from logging.handlers import RotatingFileHandler

HIGH_TEMP = 78
LOW_TEMP = 65
MIN_SWITCH_INTERVAL = 10
POLL_SECONDS = 5
MACMON_ATTEMPTS = 3
MACMON_RETRY_SECONDS = 1
PMSET = "/usr/bin/pmset"
APP_SUPPORT_DIR = Path.home() / "Library/Application Support/cpu-temp-guard"
STATE_PATH = APP_SUPPORT_DIR / "original-modes.json"
SETTINGS_PATH = APP_SUPPORT_DIR / "settings.json"
LOCK_PATH = APP_SUPPORT_DIR / "instance.lock"
LOG_PATH = Path.home() / "Library/Logs/cpu-temp-guard.log"
LOGGER = logging.getLogger("cpu_temp_guard")
LOGGER.addHandler(logging.NullHandler())
LOGGER.propagate = False


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Monitor CPU temperature and adjust Low Power Mode."
    )
    parser.add_argument("--high-temp", type=float)
    parser.add_argument("--low-temp", type=float)
    parser.add_argument(
        "--min-switch-interval", type=float
    )
    parser.add_argument("--simulate", action="store_true")
    parser.add_argument("--menu", action="store_true")
    parser.add_argument(
        "--reset-settings",
        action="store_true",
        help="restore saved preferences to defaults and exit",
    )
    args = parser.parse_args(argv)

    args.explicit_options = frozenset(
        name
        for name in ("high_temp", "low_temp", "min_switch_interval")
        if getattr(args, name) is not None
    )
    if args.reset_settings and (args.explicit_options or args.simulate or args.menu):
        parser.error("--reset-settings cannot be combined with other options")
    if args.high_temp is None:
        args.high_temp = HIGH_TEMP
    if args.low_temp is None:
        args.low_temp = LOW_TEMP
    if args.min_switch_interval is None:
        args.min_switch_interval = MIN_SWITCH_INTERVAL

    if not math.isfinite(args.high_temp) or not math.isfinite(args.low_temp):
        parser.error("temperature thresholds must be finite numbers")
    if (
        not math.isfinite(args.min_switch_interval)
        or args.min_switch_interval < 0
    ):
        parser.error("--min-switch-interval must be a finite non-negative number")
    return args


def resolve_settings(saved_settings, args):
    settings = (
        {
            "high_temp": HIGH_TEMP,
            "low_temp": LOW_TEMP,
            "min_switch_interval": MIN_SWITCH_INTERVAL,
            "simulate": False,
        }
        if saved_settings is None
        else validate_settings(saved_settings)
    )
    for name in args.explicit_options:
        settings[name] = getattr(args, name)
    if args.simulate:
        settings["simulate"] = True
    return validate_settings(settings)


def parse_sample(output):
    data = json.loads(output)
    if not isinstance(data, dict) or not isinstance(data.get("temp"), dict):
        raise ValueError("macmon returned invalid temperature or power source data")
    temperature = data["temp"].get("cpu_temp_avg")
    plugged = data.get("battery_plugged")
    if (
        isinstance(temperature, bool)
        or not isinstance(temperature, (int, float))
        or not math.isfinite(temperature)
        or not isinstance(plugged, bool)
    ):
        raise ValueError("macmon returned invalid temperature or power source data")
    return float(temperature), plugged


def desired_mode(
    temperature, current_mode, high_temp=HIGH_TEMP, low_temp=LOW_TEMP
):
    if temperature >= high_temp:
        return 1
    if temperature <= low_temp:
        return 0
    return current_mode


def switch_allowed(now, last_change, min_switch_interval):
    return last_change is None or now - last_change >= min_switch_interval


def parse_power_modes(output):
    sources = {"Battery Power:": "-b", "AC Power:": "-c"}
    current_source = None
    modes = {}
    for line in output.splitlines():
        line = line.strip()
        if line in sources:
            current_source = sources[line]
        elif current_source and line.startswith("lowpowermode"):
            fields = line.split()
            if len(fields) == 2 and fields[1] in {"0", "1"}:
                modes[current_source] = int(fields[1])
    if set(modes) != {"-b", "-c"}:
        raise ValueError("Could not read Low Power Mode settings from pmset")
    return modes


def format_status(
    temperature, mode, plugged=None, simulated=False, remaining_seconds=None
):
    label = "Low Power Mode" if mode else "Normal mode"
    if plugged is not None:
        source = "power adapter" if plugged else "battery"
        if simulated:
            source = f"{source}, simulated"
        label = f"{label} ({source})"
    if remaining_seconds is not None:
        label = (
            f"{label} — mode change cooldown: "
            f"{math.ceil(remaining_seconds)}s remaining"
        )
    return f"{temperature:.1f}°C — {label}"


def format_startup_message(high_temp=HIGH_TEMP, low_temp=LOW_TEMP):
    return (
        f"Temperature monitoring active ({high_temp:g}°C = Low Power Mode, "
        f"{low_temp:g}°C = Normal mode). Press Ctrl+C to stop."
    )


def configure_logging(log_path):
    log_path = Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    for handler in list(LOGGER.handlers):
        LOGGER.removeHandler(handler)
        handler.close()
    handler = RotatingFileHandler(
        log_path, maxBytes=5_000_000, backupCount=3, encoding="utf-8"
    )
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    )
    LOGGER.setLevel(logging.INFO)
    LOGGER.addHandler(handler)
    return LOGGER


def read_sample():
    for attempt in range(MACMON_ATTEMPTS):
        try:
            result = subprocess.run(
                ["macmon", "pipe", "--samples", "1"],
                check=True,
                capture_output=True,
                text=True,
            )
            return parse_sample(result.stdout)
        except (subprocess.CalledProcessError, ValueError) as error:
            LOGGER.warning(
                "macmon sample attempt %d/%d failed: %s",
                attempt + 1,
                MACMON_ATTEMPTS,
                error,
            )
            if attempt == MACMON_ATTEMPTS - 1:
                raise
            time.sleep(MACMON_RETRY_SECONDS)


def set_mode(source, mode):
    try:
        subprocess.run(
            ["sudo", PMSET, source, "lowpowermode", str(mode)],
            check=True,
        )
    except subprocess.CalledProcessError as error:
        if not sys.stdin.isatty():
            raise RuntimeError(
                "sudo could not change Low Power Mode without an interactive "
                "Terminal; run this script from Terminal and authorize with `sudo -v`."
            ) from error
        raise


def notify_mode_change(mode, temperature):
    label = "Low Power Mode" if mode else "Normal mode"
    script = (
        f'display notification "{label} set at {temperature:.1f}°C" '
        'with title "CPU Temperature Guard"'
    )
    try:
        subprocess.run(
            ["/usr/bin/osascript", "-e", script],
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError) as error:
        LOGGER.error(
            "Notification failed for %s at %.1f°C: %s", label, temperature, error
        )


def authorize_sudo():
    try:
        subprocess.run(["sudo", "-v"], check=True)
    except subprocess.CalledProcessError as error:
        if not sys.stdin.isatty():
            raise RuntimeError(
                "sudo authorization failed: no interactive Terminal is available. "
                "Run this script from Terminal or authorize with `sudo -v` there first."
            ) from error
        raise RuntimeError(
            "sudo authorization failed. Run `sudo -v` in Terminal and retry."
        ) from error


def update_mode(source, mode, current_modes, changed_sources):
    changed_sources.add(source)
    set_mode(source, mode)
    current_modes[source] = mode


def apply_mode_change(source, mode, current_modes, changed_sources, temperature):
    update_mode(source, mode, current_modes, changed_sources)
    changed_at = time.monotonic()
    label = "Low Power Mode" if mode else "Normal mode"
    LOGGER.info("%s enabled for %s at %.1f°C", label, source, temperature)
    notify_mode_change(mode, temperature)
    return changed_at


def restore_modes(original_modes, changed_sources):
    for source in sorted(changed_sources):
        set_mode(source, original_modes[source])


def validate_modes(modes):
    if (
        not isinstance(modes, dict)
        or set(modes) != {"-b", "-c"}
        or any(type(mode) is not int or mode not in {0, 1} for mode in modes.values())
    ):
        raise ValueError("Saved Low Power Mode settings are invalid")
    return modes


def validate_settings(settings):
    fields = {
        "high_temp",
        "low_temp",
        "min_switch_interval",
        "simulate",
    }
    if not isinstance(settings, dict) or set(settings) != fields:
        raise ValueError("Saved preferences have an invalid format")

    for name in ("high_temp", "low_temp", "min_switch_interval"):
        value = settings[name]
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise ValueError(f"{name} must be a finite number")
    if settings["low_temp"] >= settings["high_temp"]:
        raise ValueError("low_temp must be lower than high_temp")
    if settings["min_switch_interval"] < 0:
        raise ValueError("min_switch_interval must be non-negative")
    if type(settings["simulate"]) is not bool:
        raise ValueError("simulate must be a boolean")
    return settings.copy()


def save_settings(path, settings):
    path = Path(path)
    settings = validate_settings(settings)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, temporary_path = tempfile.mkstemp(
        prefix=f".{path.name}.", dir=path.parent
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as saved_file:
            os.fchmod(saved_file.fileno(), 0o600)
            json.dump(settings, saved_file)
            saved_file.flush()
            os.fsync(saved_file.fileno())
        os.replace(temporary_path, path)
        directory_descriptor = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_descriptor)
        finally:
            os.close(directory_descriptor)
    except Exception:
        try:
            os.unlink(temporary_path)
        except FileNotFoundError:
            pass
        raise


def load_settings(path):
    try:
        with Path(path).open(encoding="utf-8") as saved_file:
            settings = json.load(saved_file)
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Could not read saved preferences: {error}") from error
    return validate_settings(settings)


def save_modes(path, modes):
    path = Path(path)
    modes = validate_modes(modes)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, temporary_path = tempfile.mkstemp(
        prefix=f".{path.name}.", dir=path.parent
    )
    try:
        with os.fdopen(descriptor, "w") as saved_file:
            os.fchmod(saved_file.fileno(), 0o600)
            json.dump(modes, saved_file)
            saved_file.flush()
            os.fsync(saved_file.fileno())
        os.replace(temporary_path, path)
        directory_descriptor = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_descriptor)
        finally:
            os.close(directory_descriptor)
    except Exception:
        try:
            os.unlink(temporary_path)
        except FileNotFoundError:
            pass
        raise


def load_modes(path):
    try:
        with Path(path).open() as saved_file:
            return validate_modes(json.load(saved_file))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Could not read saved power-mode settings: {error}") from error


def recover_saved_modes(path):
    path = Path(path)
    if not path.exists():
        return False
    saved_modes = load_modes(path)
    restore_modes(saved_modes, set(saved_modes))
    path.unlink()
    LOGGER.warning("Restored power settings saved by a previous interrupted run.")
    return True


def acquire_instance_lock(lock_path):
    lock_path = Path(lock_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    handle = os.fdopen(descriptor, "r+")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as error:
        handle.close()
        raise RuntimeError(
            "CPU Temperature Guard is already running."
        ) from error
    return handle


def stop_on_signal(_signum, _frame):
    raise KeyboardInterrupt


def run_settings_menu(settings):
    settings = validate_settings(settings)
    tty_output = sys.stdout.isatty()
    first_render = True
    fields = {
        "1": ("high_temp", "High temperature (°C)"),
        "2": ("low_temp", "Low temperature (°C)"),
        "3": ("min_switch_interval", "Minimum switch interval (seconds)"),
    }
    while True:
        if tty_output:
            if first_render:
                print("\x1b[s", end="", flush=True)
                first_render = False
            else:
                print("\x1b[u\x1b[J", end="", flush=True)
        print("\nCPU Temperature Guard settings")
        print(f"1. High temperature: {settings['high_temp']:g}°C")
        print(f"2. Low temperature: {settings['low_temp']:g}°C")
        print(f"3. Minimum switch interval: {settings['min_switch_interval']:g}s")
        print(f"4. Simulation: {'on' if settings['simulate'] else 'off'}")
        print("Q. Exit without saving   W. Save and exit   E. Save and start")
        try:
            choice = input("Choose an option: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\nSettings menu closed without saving.")
            return "quit", settings

        if choice == "q":
            return "quit", settings
        if choice in {"w", "e"}:
            try:
                settings = validate_settings(settings)
            except ValueError as error:
                print(f"Invalid settings: {error}")
                continue
            return ("save" if choice == "w" else "start"), settings
        if choice == "4":
            settings["simulate"] = not settings["simulate"]
            continue
        if choice in fields:
            name, prompt = fields[choice]
            try:
                value = input(f"{prompt}: ")
            except (EOFError, KeyboardInterrupt):
                print("\nSettings menu closed without saving.")
                return "quit", settings
            try:
                settings[name] = float(value)
            except ValueError:
                print("Enter a number.")
            continue
        print("Choose 1, 2, 3, 4, Q, W, or E.")


def run_simulation(args):
    print("Simulation only: no sensors or system settings will be accessed.")
    current_mode = 0
    last_change = None
    samples = [
        (0, args.low_temp),
        (POLL_SECONDS, args.high_temp),
        (POLL_SECONDS * 2, args.low_temp),
    ]
    final_sample_time = max(
        POLL_SECONDS * 2, POLL_SECONDS + args.min_switch_interval
    )
    if final_sample_time > POLL_SECONDS * 2:
        samples.append((final_sample_time, args.low_temp))

    for elapsed, temperature in samples:
        desired = desired_mode(
            temperature, current_mode, args.high_temp, args.low_temp
        )
        remaining_seconds = None
        if desired != current_mode:
            if switch_allowed(elapsed, last_change, args.min_switch_interval):
                current_mode = desired
                last_change = elapsed
            else:
                remaining_seconds = (
                    args.min_switch_interval - (elapsed - last_change)
                )
        print(
            f"[SIMULATION +{elapsed:g}s] "
            f"{format_status(temperature, current_mode, True, simulated=True, remaining_seconds=remaining_seconds)}"
        )
    return 0


def main(argv=None):
    args = parse_args(argv)

    if args.reset_settings:
        settings = resolve_settings(None, args)
        try:
            save_settings(SETTINGS_PATH, settings)
        except (OSError, ValueError) as error:
            print(f"Error: could not reset preferences: {error}", file=sys.stderr)
            return 1
        print("Settings reset to defaults.")
        return 0

    try:
        saved_settings = load_settings(SETTINGS_PATH)
        settings = resolve_settings(saved_settings, args)
    except ValueError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1

    if args.menu or saved_settings is None:
        if not sys.stdin.isatty():
            if saved_settings is None:
                message = (
                    "First-run settings require an interactive Terminal; "
                    "open Terminal and run this script to configure them."
                )
            else:
                message = "The settings menu requires an interactive Terminal."
            print(f"Error: {message}", file=sys.stderr)
            return 1

        action, settings = run_settings_menu(settings)
        if action == "quit":
            return 0
        try:
            save_settings(SETTINGS_PATH, settings)
        except (OSError, ValueError) as error:
            print(f"Error: could not save preferences: {error}", file=sys.stderr)
            return 1
        if action == "save":
            return 0

    args.high_temp = settings["high_temp"]
    args.low_temp = settings["low_temp"]
    args.min_switch_interval = settings["min_switch_interval"]
    args.simulate = settings["simulate"]
    if args.simulate:
        return run_simulation(args)

    try:
        lock_handle = acquire_instance_lock(LOCK_PATH)
    except RuntimeError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1

    original_modes = None
    changed_sources = set()
    exit_code = 0
    interactive_output = False
    try:
        configure_logging(LOG_PATH)
        LOGGER.info("Starting CPU temperature monitoring.")
        authorized = False
        if Path(STATE_PATH).exists():
            authorize_sudo()
            recover_saved_modes(STATE_PATH)
            authorized = True

        if shutil.which("macmon") is None:
            message = "macmon not found: install it with `brew install macmon`."
            print(message, file=sys.stderr)
            LOGGER.error(message)
            return 1

        if not authorized:
            authorize_sudo()

        settings = subprocess.run(
            [PMSET, "-g", "custom"],
            check=True,
            capture_output=True,
            text=True,
        )
        original_modes = parse_power_modes(settings.stdout)
        save_modes(STATE_PATH, original_modes)
        current_modes = original_modes.copy()

        for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(signum, stop_on_signal)

        interactive_output = sys.stdout.isatty()
        print(format_startup_message(args.high_temp, args.low_temp))
        last_change = None
        while True:
            temperature, plugged = read_sample()
            source = "-c" if plugged else "-b"
            mode = desired_mode(
                temperature, current_modes[source], args.high_temp, args.low_temp
            )
            now = time.monotonic()
            remaining_seconds = None
            switched = mode != current_modes[source]
            if switched:
                if switch_allowed(now, last_change, args.min_switch_interval):
                    last_change = apply_mode_change(
                        source, mode, current_modes, changed_sources, temperature
                    )
                else:
                    remaining_seconds = (
                        args.min_switch_interval - (now - last_change)
                    )
            mode = current_modes[source]
            status = format_status(
                temperature,
                mode,
                plugged,
                remaining_seconds=remaining_seconds,
            )
            LOGGER.info("%s", status)
            if interactive_output:
                print(f"\r\x1b[K{status}", end="\r", flush=True)
            else:
                print(status)
            time.sleep(POLL_SECONDS)
    except KeyboardInterrupt:
        print("\nMonitoring stopped.")
        LOGGER.info("Monitoring stopped.")
    except Exception as error:
        print(f"\nError: {error}", file=sys.stderr)
        LOGGER.error("Monitoring stopped after error: %s", error)
        exit_code = 1
    finally:
        try:
            if original_modes is not None:
                restore_modes(original_modes, changed_sources)
                Path(STATE_PATH).unlink(missing_ok=True)
                if changed_sources:
                    print("Initial power-mode settings restored.")
                    LOGGER.info("Initial power-mode settings restored.")
        except Exception as error:
            print(f"Could not restore initial power-mode settings: {error}", file=sys.stderr)
            LOGGER.error("Could not restore initial power-mode settings: %s", error)
            exit_code = 1
        finally:
            lock_handle.close()
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
