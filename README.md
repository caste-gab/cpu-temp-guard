# CPU Temperature Guard

A foreground script for Apple Silicon Macs that changes Low Power Mode based on
the average CPU temperature:

- At 78°C or above, it enables Low Power Mode.
- At 65°C or below, it restores normal mode.
- Above 65°C and below 78°C, it keeps the current mode.
- After a successful change, it waits at least five minutes before changing
  modes again. The first decision is immediate.

The 13°C gap between thresholds helps prevent frequent switching near a
single temperature. The script checks about every five seconds and prints the
temperature, power source, and current mode on each reading.

It adjusts only the active power profile (battery or power adapter) and runs
only while the process remains open in Terminal.

## Requirements

- macOS on Apple Silicon
- Python 3
- [`macmon`](https://github.com/vladkens/macmon) for real temperature readings

Install `macmon` with Homebrew:

```bash
brew install macmon
```

## Run

From Terminal, in this directory:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 cpu_temp_guard.py
```

The script requests `sudo` authorization at startup. Run it in an interactive
Terminal; if authorization cannot be requested, it explains how to authorize
with `sudo -v`.

Override the thresholds or minimum interval (in seconds) with CLI options:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 cpu_temp_guard.py \
  --high-temp 80 --low-temp 66 --min-switch-interval 300
```

Try the built-in simulation without reading sensors or changing system
settings:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 cpu_temp_guard.py --simulate
```

It prints a short synthetic temperature sequence, including a change blocked by
the cooldown and a later allowed change. Simulation does not need `macmon`,
`sudo`, or a Terminal password prompt.

The script restores original settings for any profiles it changed when stopped
with `Ctrl+C` or a normal terminal shutdown. A forced kill or system crash can
prevent that restoration.

## Tests

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest -v test_cpu_temp_guard.py
```

The temperature is macmon's average CPU reading, not the battery temperature.
