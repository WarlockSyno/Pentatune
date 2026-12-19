# Pentatune User Guide

Welcome to Pentatune, a desktop tuning suite for the Dodge SMEC (T-SMEC) turbo ECU on Windows and Linux.

This guide is written for tuners and car owners. You do not need to be a programmer or use a command line to use Pentatune.

> **Safety first:** Pentatune edits real engine calibrations. Always keep a backup copy of your original `.mpt` tune and `.bin` chip image somewhere safe before making changes, and review your edits before running them on an engine. Pentatune also shows the full no-warranty, no-liability notice under **Help > Disclaimer**; read it before you tune.

---

## 1. Installing Pentatune

Download the latest release for your system from the GitHub Releases page:

### Windows
- **Installer (`Pentatune-*-windows-setup.exe`):** Double-click to install for your user account (no administrator password required by default). Includes a Start Menu entry and optional desktop shortcut.
- **Portable (`Pentatune-*-windows-portable.zip`):** Unzip anywhere (even onto a USB stick) and run `pentatune.exe`.
- **Unsigned app notice:** Pentatune is not code-signed yet, so Windows may warn about an unsigned app from an unknown publisher on first run. The exact warning has not been verified, so no specific wording is promised here. If you downloaded the file directly from the official GitHub Releases page, click **More info** and then **Run anyway**.
- **Uninstalling (installer):** Uninstalling from **Settings > Apps** removes the program files, the shortcuts and the uninstall entry, but it leaves your personal settings behind in the registry under `HKEY_CURRENT_USER\Software\Pentatune` (last opened tune and replay, ports, units). Removing the app through Settings alone is not enough to clear them: to delete the settings too, run `reg delete HKCU\Software\Pentatune /f` in a Command Prompt, or delete that key in Registry Editor (`regedit`). Uninstalling also leaves your reports, logs and crash reports in `%LOCALAPPDATA%\Pentatune` (see *Where are my backups, logs, and crash reports stored?* below); delete that folder yourself to remove them.
- **Portable copies share settings:** the portable ZIP runs without installing, and a portable copy and an installed copy read and write the same settings, so both see the same last opened tune, ports and units. Deleting the registry key above clears them for both.

### Linux
- **AppImage (`Pentatune-*-x86_64.AppImage`):** Mark the file as executable (`chmod +x Pentatune-*.AppImage` or via right-click > Properties) and run it.
- **Flatpak (`Pentatune-*-x86_64.flatpak`):** Install with `flatpak install --user Pentatune-*.flatpak` and launch from your application menu.
- **USB serial port permissions on Linux:** If Pentatune cannot open your Ostrich or ECU logger cable due to a permission error, add your user to the `dialout` group (Debian/Ubuntu/Fedora) or `uucp` group (Arch/CachyOS), then log out and log back in.

---

## 2. What files you need

Pentatune works with your existing MPTune files and does not include copyrighted Chrysler/T-SMEC firmware or stock tunes.

- **Your tune (`.mpt` or `.tpl`):** Required for editing. Pentatune reads MPTune's tags directly and changes only the numbers you edit, so **MPTune can still open any file Pentatune saves**.
- **A chip image (`.bin`), optional:** You can open a 32K `.bin` using a matching `.mpt`/`.tpl` as a template (**File > Open BIN with a tune as template...**), verify any `.bin` checksum (**File > Verify BIN...**), or compare your tune against a `.bin`.
- **Firmware source (`T-SMEC_v19.asm` or similar), optional:** Needed only for live ECU logging (channel addresses), fault code lookup, the Firmware Emulator, and building a `.bin` from your tune. You can view and edit tunes without it.

---

## 3. First start and Setup Assistant

The first time you open Pentatune, the **Setup Assistant** walks you through optional preferences:

1. **Firmware ASM:** Browse to your T-SMEC `.asm` file if you have it. Leave it blank if you just want to explore or edit a tune first.
2. **ECU logger port:** Leave on **Auto-detect** unless you want to pin a specific COM / serial port. Pentatune watches USB serial numbers automatically, even if Windows or Linux assigns a new port number after replugging.
3. **Serial wideband (optional):** Pick the port and type (AEM ASCII or Innovate MTS) if you connect a serial wideband controller directly to your laptop.
4. **Display units:** Choose °F or °C, psi / kPa / bar, AFR or Lambda, and mph or km/h. This only changes what Pentatune displays and accepts; the tune file always saves in MPTune's native units, and spark advance is never converted.
5. **Theme:** Light, Dark, or Follow the system.

You can skip any step and change these settings anytime from **File > Setup assistant...**, **File > Settings...**, or **View > Units... / Theme**.

---

## 4. Finding your way around

### Main tabs
- **Tune:** Browse and edit every table, computed view, and firmware feature page.
- **Log:** Live gauges, strip charts, recording to CSV, log replay, safety alarms, and auto-tune panels (Fuel, Boost, Knock, Learned values).
- **Analyze:** Open saved logs (`.csv` or MP Scan `.mpl`) for an AFR heat map, Virtual Dyno, custom Histograms, and side-by-side Log Comparison.
- **Emulator (Advanced mode):** Assemble your tune into the firmware and run the ECU's own code on a built-in 68HC11 emulator. The **Outputs** screen computes emulated spark advance and fuel pulse width over an rpm x MAP grid behind a **Compute** button (a few minutes on the real tune; progress bar and Cancel; results are marked stale when you edit the tune or move a slider and **Compute** refreshes them). Move one operating point over the tables by hand (RPM / MAP) or play and scrub a scripted drive cycle with the strip charts following the playhead; sliders set Max boost (applied to a COPY of the tune, never the open one), O2 feedback trim and Knock retard (RAM inputs). The modified tune is compared against the saved file with green/red per-cell deltas and a delta readout at the operating point. A permanent banner on the tab says it plainly: *"Emulated output from the firmware's own code on a software model of the ECU. It can differ from the real car. Do not use it as proof a tune is safe."* Only outputs the accuracy harness has compared against the car (spark advance, fuel pulse width) are shown as numbers; wastegate duty and dwell are labelled **unvalidated**. **Advanced** keeps the older Spark check and the routine-level runner.

### Panels (View menu)
- **Live gauges (View > Show live gauges):** A live gauge strip, and **Go > Follow the ECU** opens the fuel or spark table the ECU is currently using with the live cursor on it.
- **Changed tables:** Tick **Show only changed tables** (`Ctrl+Shift+D`) in the table list.
- **Safety Checks** sit in the status-bar badge, and **Undo History** is under **View > Show undo history**.
- **Event log:** A timestamped list of connects, writes, builds, faults and alarms, also saved to `events-<date>.txt` in the Pentatune logs folder. It stays hidden until you open it: tick the **Event log** button on the Log tab (next to Start) or **View > Event log** — the same toggle — and closing the panel with its **X** unticks both. Events are recorded whether the panel is open or not.

### Simple mode vs Advanced mode
Toggle **View > Advanced mode** if you want a simpler workspace. Simple mode hides tables that the firmware never actually reads and hides the Emulator tab (searching by exact table name still finds any table).

### Status bar (bottom of the window)
- **Safety checks badge (`✓`, `⚠`, `⛔`):** Click to open or hide the Safety Checks panel.
- **TUNING MODE ON (orange badge):** Appears only when adaptive learning is disabled via **Tools > Tuning mode**. Turn tuning mode back off before your final BIN build.
- **ECU / Wideband / Ostrich lights:** Green = active/in sync, yellow = waiting or unsent changes, red = alarm/PANIC, grey = not connected. Click **ECU** to jump to the Log tab, **Wideband** to configure a serial wideband, or **Ostrich** to open the Ostrich menu.

### Icons and badges in the table list

| Icon | Meaning |
|---|---|
| `●` | **Unsaved:** Changed since the tune file was last saved on disk. |
| `⇡` | **Not on Ostrich:** Differs from what the connected Ostrich / One ROM currently holds. |
| `◇` | **Not in last BIN:** Differs from the last BIN you built or wrote. |
| `🔒` | **Locked cell(s):** Protected from auto-tune, table tools, cell maths, dragging, and copying tables. |
| `🔑` | **Key-cycle table:** Read by the ECU only at startup. Live edits do not take effect until you cycle the key off and on. |
| `📝` | **Note attached:** You added a personal note to this table (saved beside the tune in `<tune>.notes.json`). |
| `🔧` | **One-click fix:** A safety check finding that Pentatune can fix automatically in one undo step. |

---

## 5. Editing your tune safely

### Finding tables fast
- Press **`Ctrl+F`** to filter the table tree by short name (`WOTMAP`), plain-English name ("Full throttle spark"), or description. The search also finds the tables in the hidden calculated-tables group (below).
- Press **`Ctrl+K`** to open the **Command Palette** and jump to any table, computed view, feature page, or menu command. The palette opens as its own bordered panel (in both the light and dark theme) with the highlighted row shown in the theme's accent colour; a search that matches nothing says "No matching commands".
- Press **`F1`** (or **Help > Table help pane**) to open a side pane that follows whichever table you select, showing its full firmware-traced description, units/resolution, related tables, and the firmware ASM lines behind it.
- Press **`Ctrl+P`** to pin a table in a side tab next to the main editor for easy comparison.
- The MPTune-era **"99 - Calculated Tables" group is hidden by default** (the Computed views branch at the top of the tree already shows the same numbers assembled). Right-click anywhere in the table tree and tick **Show the tune's calculated-tables group** to bring it back — Pentatune remembers that choice. Searching still finds those tables either way.
- **Fix a group's description without touching the tune:** clicking a group shows a folder-overview card with an **Edit description...** button. Some tunes carry garbage there (formula fragments like `Starting fuel lookups. ATOFF*4))*4` saved by old MPTune versions). The editor shows a live character counter (200-character cap) and **Save** stores your text in `<tune>.descriptions.yaml` next to the tune — the .mpt is never written. **Reset to the tune's text** restores the original, and your descriptions are shown again every time you reopen the tune.

### Editing curves and grids
- **Drag points** up or down directly on a curve plot, or type values into the grid.
- **Cell maths:** Select one or more cells, type into the **Maths** box (or press `F2` in a cell), and press Enter:
  - `*1.05` or `/2` to multiply or divide
  - `+10` or `-3` to add or subtract
  - `+5%` or `-2%` to adjust by percentage
  - `=12.5` to set every selected cell to a value
  - `0 to 8%` or `0 to 1.5` to ramp a change smoothly from the first selected cell to the last
- **Table tools (or right-click the grid):** Nudge (`+` / `-`), Smooth (`Ctrl+Shift+S`), Interpolate (`Ctrl+I`), Ramp (`Ctrl+R`), Lock/Unlock (`Ctrl+L`), Copy/Copy with axis, Paste Special (`Ctrl+Shift+V`), and Revert to saved.
- **Computed views:** Under **Computed views** in the tree, view total full-throttle and part-throttle timing in 2D or rotatable 3D. Select cells, type cell maths (such as `-2`), and click **Preview...** to see how Pentatune works the change back into the source curves before anything is modified.
- **Hover card on computed views:** Move the mouse over a computed view (2D grid or 3D surface) and a small card follows the cursor, showing the cell's axis coordinates, the final computed value, and each source table's contribution at that cell — including a note when a `clamp()` in the expression limited the result. It never gets in the way: it takes no clicks and disappears when you leave the view.
- **Editing your views:** Right-click the **Computed views** branch for **Edit my views...** (or **Create my views...** if you haven't made any yet) and **Refresh views**; right-click a computed view row for **Edit this view...**, **Duplicate view...** and **Delete view** (`F2` on a row also opens the editor). The computed-view page itself keeps an **edit my views** link too. Your views are saved next to your tune as `<tune>.views.yaml` — they travel with the tune — and the built-in views are always shown as well.
- **Rounding feedback:** Because the ECU stores values in finite steps, if you type a number the ECU cannot hold exactly, Pentatune snaps it to the nearest valid step and tells you ("Stored as ...").

### Built-in safety nets
- **Undo / Redo (`Ctrl+Z` / `Ctrl+Y`):** Every edit, including curve slope recalculations and auto-tune passes, is a single undo step. Open **View > Show undo history** to jump back to any earlier step.
- **Safety checks:** Automatically flags issues such as overboost cut below boost target, inverted fan hysteresis, bad curve slopes, or disabled overboost protection. Click a finding to jump to its table; click **Fix** on findings marked `🔧` to apply a standard fix.
- **Review before saving:** Clicking **Save (`Ctrl+S`)** shows every changed table side-by-side with a per-table **Revert** button and an optional dated revision note.
- **Automatic History snapshots:** Every save, BIN build, Ostrich BIN write, and auto-tune pass automatically keeps a snapshot in `<tune>.history/`. Open **File > History (snapshots)...** to compare or restore individual tables. Every snapshot row carries a description: the note typed for it when there is one, otherwise a summary of what it changed against the snapshot before it (`save - 3 tables changed: CLDMAP +2 cells, REVLM2 1 cell, +1 more`). The tick-list beside the rows is labelled separately - it always compares a snapshot with the tune you have open.
- **A prompt that says what changed:** Closing or opening another tune with unsaved edits shows what changed since the last save (per table: name, cell count and one was → now value; more than four tables collapse behind a "+ N more" expander), names the file, and says a snapshot of the tune as it is now will be kept in History when you save - so Discard stays recoverable from **File > History**.
- **Known Good:** After a clean run on the car, use **File > Mark as known good...**. Pre-flight screens will compare future edits against it, and **File > Revert to known good** puts every changed table back in one click.

### Changing the MAP sensor
- **Tools > Change MAP sensor** (or `pentatune mapsensor <tune> 3` on the command line) rescales every MAP-based table and the sensor constants for a new bar rating. Pick a named sensor from the **Sensor** list - for example the GM/Delphi 12223861 3-bar (`pentatune mapsensor <tune> 3 --sensor gm-12223861`) - to write that sensor's fitted constants instead of the tune's own bar choice; the dialog previews the constant diff and the worst-case error against the sensor curve, and `pentatune mapsensor --list-sensors` lists the presets with their sources. Fuel tables are keyed to MAP: on a mismatched sensor every cell's effective load shifts by about 1 psi, so a sensor change needs a re-tune - Pentatune never retunes automatically, and the change is one undo step.

---

## 6. Logging, Auto Tune, and Analysis

### Trying it at your desk first
You do not need to be plugged into a car to learn the Log tab:
1. Open the **Log** tab.
2. Leave **Source** set to **Simulated data** and click **Start**.
3. Watch the gauges, strip charts, live table cursor, and the live gauge strip (**View > Show live gauges**) in action.

### Logging on the car
1. Set your Firmware ASM in **File > Settings...** (this tells Pentatune where each RAM channel lives).
2. Run **Tools > Hardware check** once with key on, engine off to verify your cable and baud rate before driving.
3. On the **Log** tab, pick your logger port (or let Auto-detect pick it), tick **Record to file** if you want a continuous CSV, and click **Start**.
4. **Helpful logging tools:**
   - **Save last 10 min:** Pentatune keeps a rolling 10-minute buffer while logging even if you forgot to tick Record.
   - **WOT trigger:** Automatically marks full-throttle pulls in your recording, or saves each pull (with 5 seconds of lead-in) to the `pulls` folder inside the Pentatune data folder (see *Where are my backups, logs, and crash reports stored?* below).
   - **Marker (`M`):** Drops a timestamped note while logging or replaying.
   - **Custom gauges:** Right-click any gauge to change its channel, range, warning limits, or switch it to a digital readout. Use **View > Log in its own window (`Ctrl+Shift+L`)** to put gauges on a second screen.
   - **Pull Packs:** Recording with a tune open automatically saves a copy of that tune beside the log so you always know which tune made which pull.
   - **Channel presets:** **Channels...** opens the picker with a **Preset** list: **Default** (the standard 23-channel set) and **Idle**, a small set for idle-quality work (RPM, target idle speed `TgtIdl`, MAP, TPS, coolant, battery, injector pulsewidth, spark advance, AFR, O2 sensor, the ERS stored-fault-bit registers, and the O2 closed-loop countdown). The same presets work on the command line: `pentatune log ASM PORT OUT.csv --preset idle`. Channels the firmware doesn't tag are simply skipped, and custom selections are still saved as before.
   - **ModelAFR (model, not measured):** With a tune open, the Log tab's Values list shows a `ModelAFR (model, not measured)` row next to AFRatio: the AFR the tune's fuel tables deliver at the live MAP and throttle position, by the same MPTune fuel model the Fuel calculator reports per table point. It is a computed value from the tune, not a wideband reading - compare it against AFRatio to see where the tune and the engine disagree. It shows live only; it is not written into recordings (recordings keep the measured channels).

### Replaying a log
**Replay log...** opens a saved CSV or MP Scan log and feeds its samples to the gauges, charts and auto-tune panels as if they were live. While a replay is driving the gauges, the **Source** picker and **Start** are greyed out — starting a log would silently throw the replay away — so press **Close replay** on the replay bar to stop it and go back to live logging. A grey line under the Log tab's status always names what is feeding the gauges and how fresh it is: `Live adapter COM3 · last sample 0.3s ago`, `Replay of run.csv · t=12.34s`, `Simulated data · last sample 0.2s ago`, or `Stale · last sample 9s ago` when the link has gone quiet. The main window's status bar shows the same name. The six strip charts share one time scale — the first and last seconds of the visible window and its span are drawn along the bottom edge — and a stretch where a channel is missing from the log draws as a break in the line, not as a steep fake change. Gauges, charts and the Values list all use the channel's own name (`RPM`, `BOOST`, `AFRatio`, `FINADV`, `WGDC`, `KNOCK`), with the unit written beside it.

### Auto Tune (Fuel, Boost, Knock)
In the **Log** tab's right-hand panel:
- **Fuel:** Bins wideband AFR onto closed, part, and full throttle fuel tables (warm engine and steady throttle only, with wideband lag compensation, filter presets, and scatter rejection). Changes are capped per pass and apply as one undo step. You can also view corrections right on `MAPIDL`, `MAPTBL`, and `WOTTBL` using the **Show:** selector.
- **Boost:** Bins boost target error onto your wastegate duty table (`DCWOT` or `T2DCWOT`) at full throttle above 3,000 rpm.
- **Knock:** Flags MAP points with repeated knock retard events on `WOTMAP` or `HOTMAP`. Remember: pulling timing treats the symptom - always check fuel, boost, and ignition health too.
- **What each panel needs:** before you run anything, each panel names the channels and conditions a sample must meet (Fuel: MAP, AFR, TPSV, COOL, RPM; Boost: MAP, BSTT, TPSV, RPM at full throttle; Knock: RT1-RT4, MAP, TPSV), so a log missing a channel is known before the run, not just as a skip count after it.
- **Apply is honest:** while a panel's required table is missing (for example a tune without `DCWOT`), **Apply to tune** is disabled and the panel says why, instead of doing nothing when clicked. Every Apply - Fuel, Boost and Knock - first keeps a restore point (**File > History**), and each Apply is one undo step.
- **Tuning mode (`Tools > Tuning mode`):** Temporarily turns off adaptive fuel/knock/wastegate learning while you tune, remembering your original bytes so one click turns it back off cleanly.

### Analyze tab
Open any Pentatune CSV or MP Scan `.mpl` log to inspect:
- **AFR by rpm and boost:** 2D heat map or 3D surface of mean AFR. A log that records MAP volts (`MAPV`) but no MAP psi gets MAP derived through the open tune's MAP sensor scale, and BOOST (MAP − BARO) is added either way, so older logs still bin on boost; if a log has no MAP/MAPV, RPM or AFR at all, the summary above the grid says exactly which channel is missing instead of showing a silent blank.
- **Dyno:** Virtual wheel horsepower and torque from vehicle speed pulls (enter vehicle weight and drag area; great for before/after comparisons).
- **Histogram:** Bin any channel against any other channel, with optional fuel correction % output ready for **Paste Special > Multiply by %**.
- **Compare logs:** Overlay two logs aligned on RPM, inspect markers, and click **Compare tunes** if they were recorded as Pull Packs. The legend and the stats lines name the actual files; the axis reads "seconds from each log's start (offset +N.NN s)" whenever an offset is applied, the second file is marked "(shifted)" while one is, Auto align reports what it chose ("aligned the second log +12.40 s" - or why it could not), and **Reset offset** puts it back to 0.

---

## 7. Live Tuning with Ostrich 2.0 or One ROM

> **Hardware note:** Ostrich 2.0 connect, read/write retry recovery, blank-bank safety checks, PANIC bank switching, and address trace have been tested on hardware. One ROM support and serial wideband parsers are simulator-tested only so far. Always verify your setup with **Tools > Hardware check** first.

### Ostrich 2.0
1. Connect with **Ostrich > Connect** (or click the **Ostrich** status light at the bottom right).
2. If the Ostrich differs from your open tune, Pentatune shows a per-table comparison so you can choose whether to upload your tune or pull values from the Ostrich. Every table starts undecided and shows its old -> new cell values; the confirm button stays disabled until each is decided and then names the action and totals (for example "Write 2 tables (24 cells) to One ROM"). **Not now** is the default button and Escape, so pressing Enter on an untouched dialog sends nothing.
3. Live updates are **armed** per connection: nothing sends until you tick **Ostrich > Arm live updates**. While armed, edits (and undos) send only the changed bytes (plus the checksum fix-up byte) and read every byte back to verify. The status bar says **ARMED**, in bold, and names the device and bank every edit goes to. Reconnecting, opening or reloading a tune, or disconnecting disarms again: tick it once more to keep sending. **Ostrich > Offer to arm live updates at every connect** (remembered between runs) only makes Pentatune point at the arm step on connect; it never arms by itself.
4. **Address trace (`Ostrich > Show where the ECU is reading`):** Highlights the exact table and point the ECU is reading live.
5. **Banks, A/B testing (`F9`), and PANIC (`F12`):**
   - Open **Ostrich > Banks...** to assign your **Working bank** (where edits go), **Safe bank** (a known-good tune), and **Bank B** (for A/B testing).
   - Pentatune checks your Safe bank and Bank B on connect and refuses to switch the car onto a blank or invalid bank.
   - When an Ostrich is connected, the red **PANIC (`F12`)** button appears on the toolbar. Pressing it switches the car to your safe bank immediately. You can also enable automatic watchdog PANIC on overboost, lean under boost, or knock in **Log > Alarms**.
   - Use **Ostrich > Back to the working bank** to return after a PANIC, or **`F9`** to swap back and forth between your working tune and Bank B.
   - When no Ostrich is connected (or when using a One ROM), bank switching and PANIC controls stay hidden out of your way.

### One ROM (USB)
1. Connect with **Ostrich > Connect a One ROM (USB)**.
2. Live edits go to the One ROM's RAM and are read back to verify. The status bar reminds you when live changes are in RAM only.
3. To keep your changes across a key-off, turn the **key OFF** and choose **Ostrich > One ROM: save live changes to its flash (key off)...**. Do not close Pentatune while flash saving is in progress.

---

## 8. Building and Verifying a BIN

1. Set your Firmware ASM in **File > Settings...**. You do **not** need to install ASxxxx - Pentatune includes a built-in 68HC11 assembler that builds T-SMEC BINs with the ROM checksum filled in automatically.
2. Press **`Ctrl+B`** or click **Build BIN**.
3. Review the **Pre-flight** summary: what is going out (for a build, the changed tables since the known-good/saved tune; for a BIN write, the chosen file's own contents diffed the same way), any safety check errors, and for a BIN its checksum and reset vector. The pre-flight **fails closed**: with any problem, **Cancel** is the default button (Enter and Escape both cancel), going ahead needs the explicit "I have read the problems above" checkbox plus a click, and a wrong-size image cannot be written at all.
4. Pentatune assembles the firmware + tune, checks the ROM checksum and reset vector, and writes `smec.bin` plus a `build.json` record into your build folder (by default a `build` folder next to your tune).
5. Use **File > Verify BIN...** anytime to inspect the checksum, reset vector, and firmware signatures of any `.bin` file.

---

## 9. Keyboard Shortcuts Cheat Sheet

| Shortcut | Action |
|---|---|
| `Ctrl+O` / `Ctrl+S` | Open calibration / Save |
| `Ctrl+Z` / `Ctrl+Y` | Undo / Redo |
| `Ctrl+F` | Search table list |
| `Ctrl+K` | Command Palette (jump to any table or command) |
| `F1` | Show Table Help Pane |
| `Alt+Left` / `Alt+Right` | Back / Forward through visited tables |
| `Ctrl+D` / `Ctrl+P` | Toggle Favourite / Pin table beside editor |
| `Ctrl+Shift+D` | Show only changed tables |
| `Ctrl+Shift+L` | Pop out Log tab into its own window |
| `Ctrl+B` | Build BIN |
| `+` / `-` (in grid) | Nudge selected cells up / down by 1 step |
| `Ctrl+Shift+S` / `Ctrl+I` / `Ctrl+R` | Smooth / Interpolate / Ramp selection |
| `Ctrl+L` | Lock / unlock selected cells |
| `Ctrl+Shift+C` / `Ctrl+Shift+V` | Copy with axis / Paste Special |
| `Ctrl+Up` / `Ctrl+Down` | Raise / lower live ECU point (while logging/replaying) |
| `Ctrl+Shift+W` | Wideband fix at live point (fuel tables) |
| `M` | Drop a log marker (Log tab) |
| `Ctrl+U` | Send unsent changes to Ostrich / One ROM now |
| `F9` / `F12` | A/B bank swap / PANIC to safe bank (Ostrich connected) |

---

## 10. Troubleshooting & FAQ

**Can MPTune still open my `.mpt` file after I edit it in Pentatune?**
Yes. Pentatune edits only the exact number tokens you changed and preserves everything else byte-for-byte. Extra data (snapshots, notes, locks, known-good) lives in separate side files beside your tune.

**I tried to open a `.bin` file with File > Open calibration and got an error.**
A `.bin` chip image does not contain table names or descriptions. Use **File > Open BIN with a tune as template...** and pick a matching `.mpt` or `.tpl` file for the same firmware version.

**Why didn't my live Ostrich edit change how the engine runs?**
Check if the table has a `🔑` icon. A few startup tables (`PRSHOT`, `TTEMPL`, `TTEMPH`, `MININC`) are read by the ECU only at key-on, so live edits take effect after cycling the key. Also check the **Ostrich** status light and the status bar: **ARMED** (bold) means live updates are on for this connection and changes are **in sync**; if it says **not armed**, tick **Ostrich > Arm live updates** (a reconnect or a freshly opened tune always disarms).

**Where are my backups, logs, and crash reports stored?**
- Tune history snapshots: `<your-tune>.history/` next to your `.mpt` file.
- Hardware check reports and WOT trigger pulls, crash reports, and event logs: the `reports`, `crashes` and `logs` sub-folders of the per-user Pentatune data folder, which is `%LOCALAPPDATA%\Pentatune` on Windows, `~/Library/Application Support/Pentatune` on macOS, and `~/.local/share/pentatune` on Linux. Open it directly via **Help > Open Pentatune reports folder**.
- If an older Pentatune version saved reports to `~/T-SMEC Suite reports` or `~/Pentatune reports` in your home folder, the first new version to run moves them into the new data folder once (the old, then-empty folders are left behind, and nothing is ever deleted). Setting the `TSMEC_REPORTS` environment variable sends reports somewhere else entirely and skips that move.
- The Windows uninstaller leaves this data folder and your settings in place (see the uninstall note above); delete `%LOCALAPPDATA%\Pentatune` yourself if you want the reports and logs gone.

**My window layout or panels got tangled up.**
Choose **View > Reset window layout** to return to a clean default layout.

**The window is bigger than my screen.**
It shouldn't be: the whole window fits a 1366x768 laptop on every tab. Panels that need more room — the gauges and strip charts on the **Log** tab, and the **Analyze** and **Emulator** pages — scroll inside themselves instead of stretching the window, a layout saved on a bigger screen is clamped back onto the one you have, and **View > Reset window layout** really lands at its 1280x800 default.

**How do I check if a newer version of Pentatune is out?**
Choose **Help > Check for updates...**. This is the app's only outbound web request, and it happens only when you click it — never in the background and never at start-up. It sends one plain GET to `api.github.com` for the latest release of the project's public GitHub repository — no GitHub account, login or token is needed — with two headers: a `User-Agent` naming Pentatune and your version (GitHub requires one), and an `Accept` naming the JSON format. Like any web request it reveals your IP address to GitHub; no tune data, no VIN, no serial data and no machine identifiers are ever sent. If a newer release is found it shows the version, a short excerpt of the release notes and an **Open release page** button; if it cannot reach GitHub, the answer is a plain "couldn't check" and nothing else happens. You can simply never use this item — everything works offline.

**I found a bug or something does not match my car.**
Open **Help > Open reports folder** to grab any hardware check or crash report, and open an issue on [GitHub](https://github.com/WarlockSyno/Pentatune/issues). Please do **not** attach copyrighted third-party firmware `.asm` files or commercial tunes/BINs to public issues.
