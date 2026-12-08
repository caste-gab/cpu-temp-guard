#!/usr/bin/env python3
"""Use Low Power Mode above 80°C and restore normal mode below 70°C."""

import json
import math
import shutil
import signal
import subprocess
import sys
import time

HIGH_TEMP = 80
LOW_TEMP = 70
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
        raise ValueError("macmon non ha restituito temperatura o alimentazione valide")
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
        raise ValueError("Impossibile leggere le impostazioni Low Power Mode di pmset")
    return modes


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
        print("macmon non trovato: installalo con `brew install macmon`.", file=sys.stderr)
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

    print("Controllo temperatura attivo (80°C risparmio, 70°C normale). Ctrl+C per fermare.")
    exit_code = 0
    try:
        while True:
            temperature, plugged = read_sample()
            source = "-c" if plugged else "-b"
            mode = desired_mode(temperature, current_modes[source])
            if mode != current_modes[source]:
                update_mode(source, mode, current_modes, changed_sources)
                label = "risparmio" if mode else "normale"
                source_label = "alimentatore" if plugged else "batteria"
                print(
                    f"{temperature:.1f}°C — modalità {label} ({source_label})"
                )
            else:
                label = "risparmio" if mode else "normale"
                print(f"{temperature:.1f}°C — modalità {label}")
            time.sleep(POLL_SECONDS)
    except KeyboardInterrupt:
        print("\nMonitoraggio fermato.")
    except Exception as error:
        print(f"\nErrore: {error}", file=sys.stderr)
        exit_code = 1
    finally:
        try:
            restore_modes(original_modes, changed_sources)
            if changed_sources:
                print("Modalità energetiche iniziali ripristinate.")
        except Exception as error:
            print(f"Errore nel ripristino delle modalità iniziali: {error}", file=sys.stderr)
            exit_code = 1
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
