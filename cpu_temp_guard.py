#!/usr/bin/env python3
"""Monitor CPU temperature and switch power modes at configured thresholds."""

import argparse
import json
import math
import shutil
import signal
import subprocess
import sys
import time

HIGH_TEMP = 78
LOW_TEMP = 65
MIN_SWITCH_INTERVAL = 300
POLL_SECONDS = 5
PMSET = "/usr/bin/pmset"


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Monitor CPU temperature and adjust Low Power Mode."
    )
    parser.add_argument("--high-temp", type=float, default=HIGH_TEMP)
    parser.add_argument("--low-temp", type=float, default=LOW_TEMP)
    parser.add_argument(
        "--min-switch-interval", type=float, default=MIN_SWITCH_INTERVAL
    )
    parser.add_argument("--simulate", action="store_true")
    args = parser.parse_args(argv)

    if not math.isfinite(args.high_temp) or not math.isfinite(args.low_temp):
        parser.error("temperature thresholds must be finite numbers")
    if args.low_temp >= args.high_temp:
        parser.error("--low-temp must be lower than --high-temp")
    if (
        not math.isfinite(args.min_switch_interval)
        or args.min_switch_interval < 0
    ):
        parser.error("--min-switch-interval must be a finite non-negative number")
    return args


def parse_sample(output):
    data = json.loads(output)
    temperature = data.get("temp", {}).get("cpu_temp_avg")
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


def format_status(temperature, mode, plugged=None, simulated=False):
    label = "Low Power Mode" if mode else "Normal mode"
    if plugged is not None:
        source = "power adapter" if plugged else "battery"
        if simulated:
            source = f"{source}, simulated"
        label = f"{label} ({source})"
    return f"{temperature:.1f}°C — {label}"


def format_startup_message(high_temp=HIGH_TEMP, low_temp=LOW_TEMP):
    return (
        f"Temperature monitoring active ({high_temp:g}°C = Low Power Mode, "
        f"{low_temp:g}°C = Normal mode). Press Ctrl+C to stop."
    )


def read_sample():
    result = subprocess.run(
        ["macmon", "pipe", "--samples", "1"],
        check=True,
        capture_output=True,
        text=True,
    )
    return parse_sample(result.stdout)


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
    set_mode(source, mode)
    current_modes[source] = mode
    changed_sources.add(source)


def apply_mode_change(source, mode, current_modes, changed_sources):
    update_mode(source, mode, current_modes, changed_sources)
    return time.monotonic()


def restore_modes(original_modes, changed_sources):
    for source in sorted(changed_sources):
        set_mode(source, original_modes[source])


def stop_on_signal(_signum, _frame):
    raise KeyboardInterrupt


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
        if desired != current_mode:
            if switch_allowed(elapsed, last_change, args.min_switch_interval):
                current_mode = desired
                last_change = elapsed
            else:
                print("Mode change blocked: minimum switch interval has not elapsed.")
        print(
            f"[SIMULATION +{elapsed:g}s] "
            f"{format_status(temperature, current_mode, True, simulated=True)}"
        )
    return 0


def main(argv=None):
    args = parse_args(argv)

    if args.simulate:
        return run_simulation(args)

    if shutil.which("macmon") is None:
        print("macmon not found: install it with `brew install macmon`.", file=sys.stderr)
        return 1

    try:
        authorize_sudo()
    except RuntimeError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1

    settings = subprocess.run(
        [PMSET, "-g", "custom"],
        check=True,
        capture_output=True,
        text=True,
    )
    original_modes = parse_power_modes(settings.stdout)
    current_modes = original_modes.copy()
    changed_sources = set()

    for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, stop_on_signal)

    print(format_startup_message(args.high_temp, args.low_temp))
    exit_code = 0
    last_change = None
    try:
        while True:
            temperature, plugged = read_sample()
            source = "-c" if plugged else "-b"
            mode = desired_mode(
                temperature, current_modes[source], args.high_temp, args.low_temp
            )
            now = time.monotonic()
            switched = mode != current_modes[source] and switch_allowed(
                now, last_change, args.min_switch_interval
            )
            if switched:
                last_change = apply_mode_change(
                    source, mode, current_modes, changed_sources
                )
            mode = current_modes[source]
            print(format_status(temperature, mode, plugged))
            time.sleep(POLL_SECONDS)
    except KeyboardInterrupt:
        print("\nMonitoring stopped.")
    except Exception as error:
        print(f"\nError: {error}", file=sys.stderr)
        exit_code = 1
    finally:
        try:
            restore_modes(original_modes, changed_sources)
            if changed_sources:
                print("Initial power-mode settings restored.")
        except Exception as error:
            print(f"Could not restore initial power-mode settings: {error}", file=sys.stderr)
            exit_code = 1
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
