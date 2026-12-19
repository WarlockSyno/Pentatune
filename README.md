<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="src/tsmec/app/assets/pentatune-wordmark-light.svg">
    <img src="src/tsmec/app/assets/pentatune-wordmark.svg" width="420" alt="Pentatune">
  </picture>
</p>

<p align="center">
  <img src="src/tsmec/app/assets/pentatune.svg" width="96" alt="Pentatune pentagon gauge logo">
</p>

Pentatune is a desktop tuning suite for the Dodge SMEC (T-SMEC) turbo ECU, for Windows and Linux. Open a tune, see every table as a heat map or 3D surface, build a BIN, and log and tune live.

<p align="center">
  <a href="https://github.com/WarlockSyno/Pentatune/releases/latest"><img src="https://img.shields.io/github/v/release/WarlockSyno/Pentatune?style=for-the-badge&label=Download%20for%20Windows&logo=windows&color=0078D6" alt="Download for Windows"></a>
  <a href="https://github.com/WarlockSyno/Pentatune/releases/latest"><img src="https://img.shields.io/github/v/release/WarlockSyno/Pentatune?style=for-the-badge&label=Download%20for%20Linux&logo=linux&color=771910" alt="Download for Linux"></a>
</p>

<p align="center">
  <a href="https://github.com/WarlockSyno/Pentatune/releases/latest"><img src="https://img.shields.io/github/v/release/WarlockSyno/Pentatune?label=latest&style=flat-square" alt="Latest release"></a>
  <a href="https://github.com/WarlockSyno/Pentatune/releases"><img src="https://img.shields.io/github/downloads/WarlockSyno/Pentatune/total?label=downloads&style=flat-square" alt="Downloads"></a>
  <a href="https://github.com/WarlockSyno/Pentatune/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/WarlockSyno/Pentatune/ci.yml?branch=main&label=CI&style=flat-square" alt="CI status"></a>
  <a href="docs/user-guide.md"><img src="https://img.shields.io/badge/docs-user%20guide-2ea44f?style=flat-square" alt="User guide"></a>
  <img src="https://img.shields.io/badge/platforms-Windows%20%7C%20Linux-blue?style=flat-square" alt="Platforms">
</p>

<p align="center">
  <img src="docs/images/screenshot.png" width="900" alt="Pentatune showing the full-throttle total timing surface in 3D">
</p>

<p align="center">
  <img src="docs/images/screenshot-dark.png" width="900" alt="Pentatune in dark mode, editing the part-throttle fuel table as a curve and a heat-coloured table">
</p>

## Features

Pentatune is built around T-SMEC itself. It reads the firmware to explain your tune, instead of just showing you numbers.

### Understand your tune
- **Every table explained.** A plain-language name and description for each of the 520 tables, written from what the firmware actually does with it (518 traced). Tables the firmware never reads are greyed out, and a help pane shows the firmware lines behind each one.
- **Computed views.** See the real total timing at full and part throttle as a heat map or a 3D surface you can rotate. Edit a cell and Pentatune works the change back into the source curves, showing every affected cell before anything is written.
- **Safety checks with one-click fixes.** Flags an overboost cut below the boost target, bad fan hysteresis, mismatched curve slopes, and more. Standard fixes apply as a single undo step.
- **Key-cycle warnings.** Marks the few tables the ECU only reads at start-up, so you are not left wondering why a live edit did nothing.

### Edit with confidence
- **Always know what you changed.** Changed tables and cells are marked, and Save shows a review of every difference, with revert per table.
- **Never lose a version.** Snapshots on every save, build and write. Mark a tune as known good and put it back with one click.
- **Know where each edit lives.** Each table shows whether it is saved to the file, loaded in the Ostrich, or in the last BIN you built.
- **Fast table tools.** Cell maths (`*1.05`, `+10`, `-5%`), ramps, smoothing, paste special, lockable cells, notes on any table, and a command palette (Ctrl+K) that finds any table or menu item.

### Log, learn, and improve
- **Live logging and replay.** Gauges, charts, markers, a rolling 10-minute buffer, and a full-throttle trigger that saves the pull for you.
- **Follow the ECU.** The editor opens whichever table the ECU is reading, with a live cursor and a trail showing where it is on the curve.
- **Suggestions from your logs.** Auto tune for fuel, wastegate duty, and knock timing, with guards against sensor lag, noisy cells, and engine conditions that should not count. Everything applies as one undo step, and the change per pass is capped.
- **Deeper analysis.** Histograms on any channel, filter expressions, log comparison, and a virtual dyno for comparing pulls.

### Tune live, safely
- **Ostrich 2.0 and One ROM support.** Live edits send only the changed bytes and read each one back to check it.
- **Panic button.** With an Ostrich connected, F12 switches the car to a safe bank instantly. Optional alarms for overboost, lean under boost, and knock can do it on their own.
- **Checks before you write.** A pre-flight summary before any build or BIN write, bank checks on connect, and a step-by-step hardware check for the first connection.
- **Responsive hardware communication.** Ostrich and One ROM transfers run in the background with live progress, so the window stays responsive and PANIC stays ready even during bulk reads and writes.

### Build and verify
- **Built-in assembler.** Builds your firmware and tune into a BIN with the checksum filled in, with no extra tools to install. It rebuilds the car's BIN byte for byte.
- **Firmware emulator.** Runs the ECU's own routines on an emulated 68HC11, so you can check spark and other behaviour before it goes near an engine.
- **Firmware-aware tools.** MAP sensor swaps, injector resizing, a fuel calculator, a pump shot calculator, fault code decoding, and a tuning mode that stops the ECU's adaptive learning while you work.

### Comfortable to use
Light and dark themes, a customizable gauge dashboard, display units (°F/°C, psi/kPa/bar, AFR/lambda, mph/km/h), and crash reports that save what happened instead of just closing.

The complete list, with how each feature has been tested, is in [`docs/features.md`](docs/features.md).

## Quick start

New to Pentatune? Read the **[User Guide](docs/user-guide.md)** (also built right into the app under **Help > User guide**).

### Download a release (recommended)
Download the latest build from the [Releases](https://github.com/WarlockSyno/Pentatune/releases) page:

- **Windows:** Run `Pentatune-*-windows-setup.exe` to install, or unzip `Pentatune-*-windows-portable.zip` and run `pentatune.exe`. *(Unsigned build: if Windows SmartScreen warns on first launch, click More info -> Run anyway.)*
- **Linux:** Make `Pentatune-*-x86_64.AppImage` executable and run it, or install `Pentatune-*-x86_64.flatpak` with `flatpak install --user`.

### Run from source
Requires Python 3.12 or newer:

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e .
pentatune-gui
```

On Linux, Qt needs `libegl1 libgl1 libxkbcommon0 libfontconfig1` if they are not already installed.

## Documentation

| | |
|---|---|
| [`docs/user-guide.md`](docs/user-guide.md) | Step-by-step guide for tuners: installing, editing safely, logging, live tuning, shortcuts and FAQ |
| [`docs/features.md`](docs/features.md) | Complete feature reference and how each feature has been tested |
| [`docs/development.md`](docs/development.md) | Building from source, testing, packaging, and how the code is laid out |
| [`CHANGELOG.md`](CHANGELOG.md) | What changed, newest first |
| [`AGENTS.md`](AGENTS.md) | Rules for anyone, human or AI agent, changing this repo |
| [`NOTICE`](NOTICE) | Name, icon and third-party file ownership |

## Use at your own risk

Use at your own risk. Pentatune edits engine calibrations and can write them to hardware such as an Ostrich or a One ROM. A wrong calibration can damage or destroy an engine, cause a fire, cause a crash, injure or kill people, and may break emissions and road-use law where you live. Pentatune and its safety checks cannot see your engine, your fuel system or your car, and they can be wrong.

Pentatune is provided "as is", without warranty of any kind. The author and contributors are not responsible or liable for any harm or damage to equipment, vehicles, property or persons, or for lost data, however caused, arising from using this software or from any tune made with it. You are responsible for checking every change, keeping a backup of your original tune and BIN, and testing safely (off-road or on a dyno, with a way to stop). Nothing here is professional tuning or legal advice. This notice sits beside, and does not replace, the warranty and liability disclaimer in the GNU General Public License (sections 15 and 16, see LICENSE).

## License

GPL-3.0-or-later, see [`LICENSE`](LICENSE).
