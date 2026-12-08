# CPU Temperature Guard

A foreground script for Apple Silicon Macs that changes Low Power Mode based on
the average CPU temperature:

- At 80°C or above, it enables Low Power Mode.
- At 70°C or below, it restores normal mode.
- Between 70°C and 80°C, it keeps the current mode.

The script checks about every six seconds and adjusts only the active power
profile (battery or power adapter). It runs only while the process remains
open in Terminal.

## Requirements

- macOS on Apple Silicon
- Python 3
- [`macmon`](https://github.com/vladkens/macmon)

Install `macmon` with Homebrew:

```bash
brew install macmon
```

## Run

From Terminal, in this directory:

```bash
sudo -v
PYTHONDONTWRITEBYTECODE=1 python3 cpu_temp_guard.py
```

`sudo -v` authorizes the power-mode changes. The script restores the original
settings for any profiles it changed when stopped with `Ctrl+C` or a normal
terminal shutdown. A forced kill or system crash can prevent that restoration.

## Tests

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest -v test_cpu_temp_guard.py
```

The temperature is macmon's average CPU reading, not the battery temperature.
