# CPU Temperature Guard

A foreground script for Apple Silicon Macs that changes Low Power Mode based on
the average CPU temperature:

- At 78°C or above, it enables Low Power Mode.
- At 65°C or below, it restores normal mode.
- Above 65°C and below 78°C, it keeps the current mode.
- After a successful change, it waits at least 10 seconds before changing
  modes again. The first decision is immediate.

The 13°C gap between thresholds helps prevent frequent switching near a
single temperature. The script checks about every five seconds and prints the
temperature, power source, and current mode on each reading.
If a requested mode change is blocked by the cooldown, the status line also
shows the remaining seconds.
In an interactive Terminal, the live status refreshes on the same line;
redirected output and the log keep one entry per sample.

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

On first launch, an interactive settings menu is required. Use `1`, `2`, or `3`
to edit the high-temperature threshold, low-temperature threshold, or cooldown;
`4` toggles simulation. Then:

- `q` exits without saving.
- `w` saves the settings and exits.
- `e` saves the settings and starts the monitor.

Settings are stored at
`~/Library/Application Support/cpu-temp-guard/settings.json`, separately from
the recovery snapshot. Later launches start with the saved settings. Use
`--menu` to open the menu again; it requires an interactive Terminal:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 cpu_temp_guard.py --menu
```

Reset saved preferences to the defaults and exit without starting the monitor:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 cpu_temp_guard.py --reset-settings
```

The defaults are 78°C high, 65°C low, a 10-second minimum interval, and
simulation off. This replaces a corrupt settings file and cannot be combined
with `--menu`, `--simulate`, or value overrides.

The script requests `sudo` authorization when monitoring starts. If
authorization cannot be requested, it explains how to authorize with `sudo -v`.

If a temperature sample fails, the script retries up to three times, one
second apart. If all attempts fail, it stops and restores settings it changed.

Override the thresholds or minimum interval (in seconds) with CLI options:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 cpu_temp_guard.py \
  --high-temp 80 --low-temp 66 --min-switch-interval 300
```

Without `--menu`, explicit CLI values override saved settings for that launch
only and are not saved. With `--menu`, they prefill the corresponding values
and are saved if you choose `w` or `e`. On first launch, the menu is still
required even when CLI values are supplied. Values that are not valid, such as
`low-temp` greater than or equal to `high-temp`, are rejected before startup.

| Option | Meaning | Default |
| --- | --- | --- |
| `--high-temp` | Enable Low Power Mode at this temperature (°C) or above | 78 |
| `--low-temp` | Restore normal mode at this temperature (°C) or below | 65 |
| `--min-switch-interval` | Seconds to wait after a successful mode change | 10 |
| `--simulate` | Run the synthetic sequence without sensors or system changes | off |
| `--menu` | Open the interactive settings menu | off |
| `--reset-settings` | Save defaults and exit | off |

Try the built-in simulation without reading sensors or changing system
settings:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 cpu_temp_guard.py --simulate
```

It prints a short synthetic temperature sequence, including a change blocked by
the cooldown with its remaining time and a later allowed change. Simulation
uses virtual time and does not need `macmon`, `sudo`, a Terminal password
prompt, or the real 10-second waiting period.

The script restores original settings for any profiles it changed when stopped
with `Ctrl+C` or a normal terminal shutdown. A forced kill or system crash can
prevent that immediate restoration. Before changing power settings, it saves
the originals to
`~/Library/Application Support/cpu-temp-guard/original-modes.json`; the next
start restores a pending snapshot before monitoring. A failed restore leaves the
snapshot in place for another attempt.

The script also holds a system lock so a second copy cannot run at the same
time.

Every real temperature sample and operational error is written to
`~/Library/Logs/cpu-temp-guard.log`. The log rotates at 5 MB and keeps three
backups. After a successful mode change, the script sends a macOS Notification
Center notification; notification failures are recorded in the log and do not
stop monitoring.

## Tests

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest -v test_cpu_temp_guard.py
```

The temperature is macmon's average CPU reading, not the battery temperature.
