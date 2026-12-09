#!/usr/bin/env python3
"""Monitor CPU temperature and switch power modes at configured thresholds."""

import json
import math
import shutil
import signal
import subprocess
import sys
import time

HIGH_TEMP = 78
LOW_TEMP = 65
POLL_SECONDS = 5
PMSET = "/usr/bin/pmset"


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


def desired_mode(temperature, current_mode):
    if temperature >= HIGH_TEMP:
        return 1
    if temperature <= LOW_TEMP:
        return 0
    return current_mode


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


def format_status(temperature, mode, plugged=None):
    label = "Low Power Mode" if mode else "Normal mode"
    if plugged is not None:
        source = "power adapter" if plugged else "battery"
        label = f"{label} ({source})"
    return f"{temperature:.1f}°C — {label}"


def format_startup_message():
    return (
        f"Temperature monitoring active ({HIGH_TEMP}°C = Low Power Mode, "
        f"{LOW_TEMP}°C = Normal mode). Press Ctrl+C to stop."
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
    subprocess.run(
        ["sudo", PMSET, source, "lowpowermode", str(mode)],
        check=True,
    )


def update_mode(source, mode, current_modes, changed_sources):
    set_mode(source, mode)
    current_modes[source] = mode
    changed_sources.add(source)


def restore_modes(original_modes, changed_sources):
    for source in sorted(changed_sources):
        set_mode(source, original_modes[source])


def stop_on_signal(_signum, _frame):
    raise KeyboardInterrupt


def main():
    if shutil.which("macmon") is None:
        print("macmon not found: install it with `brew install macmon`.", file=sys.stderr)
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

    print(format_startup_message())
    exit_code = 0
    try:
        while True:
            temperature, plugged = read_sample()
            source = "-c" if plugged else "-b"
            mode = desired_mode(temperature, current_modes[source])
            if mode != current_modes[source]:
                update_mode(source, mode, current_modes, changed_sources)
                print(format_status(temperature, mode, plugged))
            else:
                print(format_status(temperature, mode))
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
