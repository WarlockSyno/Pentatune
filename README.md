# Pentatune

<img src="src/tsmec/app/assets/pentatune.svg" width="96" align="right" alt="">

Pentatune is a portable desktop tuning suite for T-SMEC (Dodge SMEC) on Windows and Linux. This is the skeleton from the design doc *A Modern Tuning Suite for T-SMEC*: phase 1 works, and the rest has its place in the code.

## What works today

| Piece | State |
|---|---|
| Calibration parser (`tsmec.cal`) | Reads every tagged table in a `.mpt` / `.tpl` using MP Tuner's own `;mp...` tags. Saves back byte for byte, and an edit changes only the number that changed, so MP Tuner still opens the file. |
| Table decoding | Scalars, words, bitfields, choice lists, byte curves, and word curves (the fuel pulsewidth tables MAPIDL, MAPTBL and WOTTBL, plus DWELL). Slopes are recomputed on every edit; every stored slope in the stock fuel and dwell tables matches the formula. |
| O2 ramp grids (type 11) | PRIRMP and SECRMP as a 3 x 3 rpm-by-MAP grid plus the idle cell, with editable boundaries, ramp and limit kicks. The cell layout was traced from `DetermineRampCellFromRPMandMAP`. |
| Total timing views (type 16) | PTTIME and FTTIME computed the way `SparkAdvance` in the ASM adds GOVNER, HOTMAP/WOTMAP, MAPMUL, RPMLMT and SPKLMT, using the ECU's own lookup arithmetic. Warm engine, no knock retard. Read only. |
| Model year and engine | MDLCDE shown as two drop-downs from the cal's own `;mpmodelyr` / `;mpengtran` lists. |
| Revision notes and group descriptions | Tools > Revision notes edits the notes block (one undo step). Group descriptions show when you click a group in the tree. |
| MAP sensor change (`tsmec.cal.convert`) | Tools > Change MAP sensor, or `tsmec mapsensor`. Rescales every `;mpmapaxis` table and picks the sensor constants. Matches MP Tuner's own 2 to 3 bar conversion of the car's tune on every table you hadn't hand-tuned since. |
| Injector resize | Tools > Change injectors, or `tsmec injectors`. Scales every `;mpinjscale` table by old/new flow (square root where tagged `sqrt`). |
| Fuel calculator (`tsmec.cal.fuel`) | Tools > Fuel calculator, or `tsmec fuel`. Edit the 61 target AFRs per throttle range and the fuel table is rescaled by old/new AFR at each point. "Suggest from log" proposes per-point corrections from measured AFR (capped at 15% a pass). |
| 2D / 3D views | Grid tables (total timing, O2 ramps) and the Analyze AFR grid switch between a heat map and a 3D surface you drag to rotate. Drawn with QPainter, so no OpenGL is needed. Most T-SMEC tables are single curves and stay as a plot plus point list. |
| Auto tune (`tsmec.cal.autotune`) | Log tab > Auto tune, or `tsmec autotune`. Bins wideband AFR from live logging or a replayed log onto the closed, part and full throttle fuel tables. Uses warm engine and settled throttle only. Apply corrects every point with enough samples in one undo step, capped at 15% a pass. |
| Ostrich 2.0 live tuning (`tsmec.ostrich`) | Ostrich menu: connect (scans ports at 921600 baud), live update on every edit (only changed bytes plus the checksum fix-up byte, each read back to verify), write a BIN, read a BIN. `tsmec ostrich find/read/write/sync` on the command line. Protocol from MP Tune's own Ostrich code and the Moates v19 sheet. Tested against a simulated Ostrich only. |
| Open a BIN (`tsmec.cal.binimage`) | File > Open BIN with a tune as template, or `tsmec frombin`. Reads the BIN's cal bytes into a copy of the template; refuses when the layout doesn't fit. Compare with also accepts a BIN. |
| Live table cursor (`tsmec.cal.cursor`) | While logging or replaying, the open curve shows a dashed line at the current rpm / MAP / temperature and highlights the two points in use. With an Ostrich, Ostrich > Show where the ECU is reading uses its address trace instead: it marks the exact point the ECU read and puts a dot next to every table being read in the tree. |
| Ostrich banks and panic | Ostrich > Banks: pick a working and a safe bank (0-7), copy the working bank to the safe one or write a BIN into it. Edits always go to the working bank. Panic (F12, also on the toolbar) switches the car to the safe bank instantly; Back to the working bank undoes it. |
| Safety watchdog (`tsmec.logger.watchdog`) | Log tab > Alarms. Overboost (limit from the tune's MPSHFT), lean under boost, knock retard, coolant and injector duty. Needs 3 bad samples in a row, beeps, shows a red banner, and can switch the Ostrich to the safe bank on its own. |
| Serial wideband (`tsmec.logger.wideband`) | Tools > Serial wideband: AEM (ASCII, 9600) or Innovate MTS (LC-1, LC-2, LM-2, 19200). Logged as WBAFR; auto tune, the watchdog, the gauges and log analysis use it instead of the ECU's AFR. Parsers built from the published formats; not tried on a gauge. |
| Wastegate duty auto tune (`tsmec.cal.boost`) | Log tab > Boost, or `tsmec wgtune`. At full throttle above 3,000 rpm, bins boost error (target BSTT minus actual) onto the DCWOT or T2DCWOT point for that target; Apply moves duty 1.5% per psi short, capped at 5% a pass, one undo step. Which way is "more boost" is read from the table's shape (rising for DCWOT, falling for T2DCWOT). |
| Knock timing suggestions (`tsmec.cal.knock`) | Log tab > Knock, or `tsmec knock`. Knock retard (RT1-RT4) is binned onto WOTMAP (full throttle) or HOTMAP (part); a point with 2+ events gets worst retard + 1°, at most 2° a pass. |
| Tune snapshots (`tsmec.cal.history`) | Every save keeps a copy in `<tune>.history/`. File > History lists them; compare one with the open tune, or restore it as one undo step. `tsmec history`. |
| Virtual dyno and injector duty (`tsmec.analysis.dyno`) | Analyze tab > Dyno, or `tsmec dyno`. Wheel hp and torque per full-throttle pull from vehicle speed, your weight and drag area; peak injector duty from InjPW. An estimate for comparing runs, not a dyno sheet. |
| Firmware emulator (`tsmec.emu.firmware`) | Emulator tab, or `tsmec emu`. Assembles the open tune into the firmware and runs the ECU's own routines on the 68HC11 interpreter. Spark check runs SparkAdvance over rpm x MAP: it matches the suite's timing model at all 330 points for the car's tune, full and part throttle. Run a routine lets you set RAM inputs and see what any routine writes. Routine level only (no interrupts, timers or sensors yet). |
| Built-in assembler (`tsmec.build.asm6811`) | Pure Python 68HC11 assembler for the ASxxxx syntax the firmware uses. Rebuilds the car's BIN from T-SMEC_v19.asm and its tune exactly and byte for byte the same as MP Tuner's BIN, checksum fix at 0xFF50 included. It also matches all 1,538 bytes of ASxxxx's own 6811 test file. The build uses it when ASxxxx isn't installed. |
| Undo / redo | Every edit, including a curve point and the two slopes it rewrites, is one undo step (Ctrl+Z / Ctrl+Y). |
| Tune compare (`tsmec.cal.diff`) | Shows, in engineering units, every table that differs between two calibrations or exists in only one of them. In the app: File > Compare with. On the command line: `tsmec diff`. |
| Safety checks (`tsmec.checks`) | Checks that the overboost cut is above the boost target, that the absolute overboost cut is sane, fan on/off hysteresis, launch resume below cut, that protect features have EGR off, that curve slopes match their points, that the lean protection limit is in range, that protection arms below the boost target, and that the logger baud rates are unchanged. |
| ROM checksum | The same sum the firmware checks for fault 53, verified against the MP Tuner-built BIN in *Current Tunes*. The fix byte goes at 0xFF50 like MP Tuner (CHKFIX if that address is in use). Verify BIN also checks the reset vector. |
| Build (`tsmec.build.pipeline`) | Safety gate, assemble, link, merge, checksum, and a `build.json` record. In the app: Build > Build BIN, with paths under File > Settings. Uses ASxxxx V5 when installed, otherwise the built-in assembler. |
| Log channels (`tsmec.logger.channels`) | 139 loggable RAM values read from the `;MPScan;` tags in the firmware ASM: address, size, unit and scaling. MAP channels are rescaled for the cal's MAP sensor (`mpbar`); this scaling is inferred. AFRatio uses the tune's WB2AFR scaling (10 to 20 AFR), as MP Tuner does. |
| Serial logging (`tsmec.logger.protocol`) | The hi-speed logger protocol, traced from the ASM: send 0x12 at 7812.5 baud, then switch to 62500 baud; after that each byte sent returns that RAM address. Tested against a simulated ECU only. **Not yet tried on the car.** |
| Log analysis (`tsmec.analysis`) | Mean AFR on an rpm by boost grid, WOT AFR range, peak boost, overshoot against target, knock retard, and lean-under-boost samples. Reads suite logs, MP Scan `.mpl` logs and any CSV with recognisable column names. |
| Desktop app | Tabs: Tune (tree, search, editors, curve plots), Log (MP Scan's job: dial gauges, live charts, channel picker, record to CSV, replay a saved log with a slider), Analyze (AFR heat map, dyno, summary), Emulator (spark check, run a routine). Tools menu for the conversions. Safety checks panel, Compare, Verify BIN, Build, Settings. |
| Command line (`tsmec`) | `check`, `show`, `set`, `diff`, `bin`, `build`, `channels`, `log`, `analyze`, `histogram`, `mapsensor`, `injectors`, `fuel`, `autotune`, `wgtune`, `knock`, `dyno`, `history`, `faults`, `tuningmode`, `feature`, `emu`, `ostrich`, `frombin`, `info`, `gui`. |
| Computed views (`tsmec.cal.views`) | Your computed-views design, phase 1: read-only tables built from expressions over real tables (`TBL[x]`, min, max, clamp, abs, if), shown in 2D or 3D under *Computed views* in the tree. Hover a cell for how it was worked out; double-click jumps to the source table. Built-in total-timing views; add your own in `views.yaml` next to the tune. |
| Signed tables | Table types 2, 12, 13, 14 and 19 are signed, the rule MP Tuner uses, so spark and adder tables show the same numbers as MP Tuner. |
| Fuel model | The fuel calculator also shows the AFR each point delivers today, using MP Tuner's own formula and the tune's `;mpfuelparms` / `;mpinjsize`. Full throttle reads 11.26 to 11.43 against an 11.5 target on the car's tune. |
| Table tools (`tsmec.cal.tabletools`) | On any selection of cells: smooth, interpolate between the ends, scale by %, add, set, copy (with or without breakpoints) and Paste Special (add, subtract, multiply %, half %, average, replace), plus reset to the saved file. One undo step each; curve slopes are rewritten. HP Tuners and MP Tuner have the same set. |
| Curve overlays | A reference line behind a curve: the saved version of the table, another table with the same axes (MP Tuner's "Set As Overlay Table"), or, on a fuel table, the pulsewidth that would hit the target AFR. |
| Copy tables between tunes (`tsmec.cal.transfer`) | File > Copy tables from another tune: lists the tables that differ, refuses the ones whose type, size or axes don't match, copies the ticked ones as one undo step. |
| Histogram (`tsmec.analysis.histogram`) | Analyze tab > Histogram, or `tsmec histogram`. Any channel binned on any other channel (1D or 2D), with average, min, max, last or hit count, a minimum-hits threshold, and breakpoints taken from a table's own x axis. "As fuel correction %" turns measured AFR into the % change per cell, which Paste Special > Multiply by % applies to the table. |
| Log filters (`tsmec.analysis.filters`) | Expressions over a log: channels, arithmetic, comparisons, and/or/not, abs/min/max/clamp/if, plus `avg(ch, s)`, `slope(ch, s)` (dy/dt), `shift(ch, s)` and `coalesce`. Used by the histogram and by auto tune, with named presets (warm engine, steady throttle, wideband alive, no knock) and a "pad" that also drops the given seconds either side. HP Tuners' math parameters work the same way. |
| Log markers and compare (`tsmec.analysis.logtools`) | Marker button (M) while recording or replaying, saved in `<log>.marks.json`; the replay bar jumps to them. Analyze tab > Compare logs overlays a second log on the first with a time offset, aligns the two on rpm, shows the markers, and gives min / average / max for a dragged time range. |
| Auto tune guards | Fuel panel: a wideband lag (each AFR reading is matched to the conditions that long before it), a filter expression with the presets above, and a point whose AFR scatters more than the limit is held back instead of corrected. Also `tsmec autotune --lag --filter --max-spread`. TunerStudio's VE Analyze has the same three. |
| Firmware feature pages (`tsmec.cal.firmware_features`) | A "Firmware features" branch in the tree: launch control, anti-lag, switchable boost, nitrous, alky, decel fuel cut, limiters, wideband-to-narrowband, idle, fan, boost targets and the knock CE light. Each page describes what the firmware does (read from the ASM), has its option bits as checkboxes and its tables as buttons. `tsmec feature`. |
| Fault codes (`tsmec.cal.faults`) | Tools > Fault codes: the flash-code list from the firmware's own table, the stored codes decoded from a log, which codes the tune ignores (FLTMSK, editable), and the power-loss light and output-driver masks. `tsmec faults`. |
| Tuning mode (`tsmec.cal.tuningmode`) | Tools > Tuning mode: stops the fuel cells, knock retard and wastegate adaptives from learning, saving the old bytes in the tune so it can be undone. Log tab > Learned watches what the ECU has learned (AutoCalCell, DCCOR, per-cylinder retard). `tsmec tuningmode`. |
| Pump shot calculator (`tsmec.cal.pumpshot`) | Tools > Pump shot: the extra fuel for a MAP or throttle jump, from AESLOP/MAPTRG/MAPMAX and POSSLP/POSTRG/THRMAX, with each table's part explained and how the shot decays. Formulas read from the firmware; the FAQ's version differs (see below). |
| Wideband to narrowband (`tsmec.cal.firmware_features`) | Tools > Wideband to narrowband: the AFR the fake narrowband signal switches at (0.45 V), and moving AFR2NB so it switches where you want. |
| Table names (`tsmec.cal.names`, `tabledocs`) | A "What it is" column in the tree gives every table a plain name (TMPHLD is "Curve A hold/decay temp switch"), and the editor shows a description written from what the firmware does with it, with MP Tuner's own text underneath when it differs. 518 of 520 were traced in the ASM. Tables the firmware never reads are greyed and marked "(unused)". Search covers the names and descriptions. |
| What changed since saving | Tables you've edited are bold with a ● in the tree, and "Changed only" (Ctrl+Shift+D) hides the rest. In the editor, changed cells are bold and underlined with the saved value in their tooltip. Right-click a table > Revert to saved. |
| Display units (`tsmec.cal.units`) | View > Units: °F or °C, psi, kPa or bar, AFR or lambda, mph or km/h, with presets. Only what the table editors show and accept changes; the tune stays in MP Tuner's units, typed values snap to what the ECU can store, and spark advance never converts. Gauges, charts and logs stay in the logger's units. |
| Table editor | One "Table tools" menu (also on right-click) instead of a row of buttons. + / - nudge the selection by one step, Ctrl+Shift+S smooth, Ctrl+I interpolate, Ctrl+Shift+C copy with axis, Ctrl+Shift+V paste special. Cells are heat-coloured by value (View > Heat colours). On a wide window the plot sits beside the grid. |
| Status lights | The status bar shows the ECU logger, the serial wideband and the Ostrich as coloured dots (hover for detail), and an orange TUNING MODE ON badge while the adaptives are off. |
| Navigation (Go menu) | Back / Forward (Alt+Left / Alt+Right), Favourites (Ctrl+D to add), Recent tables, Find (Ctrl+F). Ctrl+P, or right-click > Open beside, pins a table in a tab next to the one you're editing. |
| One-click fixes (`tsmec.checks.fixes`) | Safety findings with a standard fix are marked 🔧; click one and the Fix button applies it as one undo step. Fan hysteresis, launch resume, curve slopes, EGR with protection, the lean limit and the logger baud rates. Overboost and other judgement calls aren't auto-fixed. |
| First-run setup | On first start a short assistant asks for the firmware ASM, units and theme; the logger port defaults to Auto-detect. File > Setup assistant opens it again. |
| Theme and dashboard (`app.theme`, `app.dashboard`) | View > Theme: light, dark or follow the system. The Log tab's gauges are now a dashboard: Add gauge, and right-click a gauge to change its channel, range, warning level or switch it to a big number. The layout is saved; View > Reset dashboard puts the six defaults back. |
| Command palette | Ctrl+K: type part of a table name or description, a feature page, a computed view or any menu item, and press Enter. |
| Cell maths | Select cells and type `*1.05`, `/2`, `+10`, `-5%` or `=12.5` in the Maths box (or straight into a cell after F2) to apply it to the whole selection as one undo step. Typed values are in your display units. |
| Review before save | Save lists every table that differs from the file on disk, saved next to now, with Revert per table and an optional note added to the tune's revision notes. View > Review changes before saving turns it off. |
| Curve plots | Hover a point for its values; drag it up or down to change it (one undo step). |
| Undo history | A dock next to Safety checks lists every undo step; click one to go back or forward to it. |
| Window memory | Window size, dock layout, splitter sizes, pinned tables and the open table come back on the next start (same tune). |
| Log in its own window | View > Log in its own window (Ctrl+Shift+L) for a second screen; closing it puts the tab back. |
| Simple / Advanced | View > Advanced mode. Simple hides tables the firmware never reads (an exact name search still finds them) and the Emulator tab. |
| Toolbar | Icons with short labels, with PANIC (F12) as a red button at the end. The Ostrich actions moved off the toolbar: click the Ostrich light in the status bar for its menu. |
| Layout | The table list is slimmer: values are in each table's tooltip (View > Value column brings the column back), and group names span the list. The editor shows the first sentence of the description with a "more" link. Safety checks live in a status-bar badge (⛔ errors ⚠ warnings); click it to open the panel. |
| Workspaces | Toolbar buttons, also Ctrl+1/2/3: Tune (list and editor), Live (editor above a live gauge strip, following the ECU) and Review (changed tables only, with safety checks and undo history). |
| Follow the ECU | While logging or replaying, the editor opens the fuel (MAPIDL, MAPTBL, WOTTBL) or spark (HOTMAP, WOTMAP) table the ECU is reading, with the live cursor on it (Go > Follow the ECU, or the Live strip). Closed / part / full throttle is judged from TPS the way auto tune does (0.9 V and 4.0 V), which may differ slightly from the firmware's own switch points. It won't switch while you're typing in a cell. |
| Table notes (`tsmec.cal.tablenotes`) | Add note on any table (editor header or right-click). Notes are kept in `<tune>.notes.json` beside the tune, so the tune file and MP Tuner are unaffected; noted tables show 📝 in the list. |
| Start page | Before a tune is open: recent tunes, replay last log, open a tune or BIN, and the setup assistant. |
| Hardware check (`tsmec.hwcheck`) | Tools > Hardware check walks the first connection one step at a time and stops at the first failure, with what to try. Logger: open the port, the 0x12 echo at 7812 baud, the 0xF2 confirm at 62500, read RAM, key-on MAP / battery / coolant sanity (with the ASM set), read speed, leave hi-speed mode. Ostrich: version, two reads agree, a write of the same bytes back, banks, ROM checksum and reset vector, and whether its cal bytes match the open tune. Each run saves a .txt and .json report to send back. Works against the simulated ECU and Ostrich; not yet run on hardware. |
| Crash reports (`app.crash`) | An unexpected error saves `crash-<time>.txt` (traceback, versions, the last 40 menu actions and tables opened) and says where, instead of closing. Help > Open reports folder. Reports go to `~/Pentatune reports` (or `$TSMEC_REPORTS`; an existing `~/T-SMEC Suite reports` folder from before the rename is kept). |
| Pre-flight | Before Build BIN and Ostrich > Write BIN: what the open tune changes against the known-good tune (or the saved file), the safety-check errors, and for a BIN its checksum and reset vector, with one button. Problems turn it into a red "... anyway". |
| Known good (`tsmec.cal.knowngood`) | File > Mark as known good stores the tune as it is now in `<tune>.knowngood.mpt` with a note; File > Revert to known good puts every changed table back in one undo step. |
| Pull packs (`tsmec.analysis.pullpack`) | Recording a log with a tune open also saves `<log>.tune.mpt` and `<log>.pack.json` (time, table notes, whether it was the known-good tune). In Analyze > Compare logs, "Compare tunes" diffs the tunes behind two logs. |
| Gauge alarms (from Pentatune) | Gauges can warn low as well as high (right-click > Low warn level); battery warns below 12 V and above 15 V, coolant above 220 °F by default. Each gauge marks its session high and low (reset from the right-click menu or when logging starts). A channel that stops updating for 5 s while others still arrive (e.g. the wideband dropped out) keeps its last value greyed with "no data Ns". |
| Actuator tests and clear codes (`tsmec.logger.drb`) | Tools > Actuator tests and clear codes: the DRB-II tests from the firmware's ATM table (coil, injector banks, AIS, fan, A/C, ASD, purge, cruise, alternator field, tach, PTU, EGR, wastegate, baro, all) and clearing stored codes (25 × 0x17, as ClearErrorCodes needs). Key on, engine off; coil, injector and ASD tests need a tick first. Traced from the ASM and tried only against the simulated ECU. |
| Ostrich safety (from Pentatune) | Connect probes the remembered port (or the same USB adapter under a new name) first, then FTDI adapters, and never opens the logger or wideband port. A failed verify rewrites only the bad 4K blocks once, then reports the addresses and bytes that differ. Writing a bank checks the Ostrich really switched to it first. |
| Fixes from the Pentatune wiki | Code 37 is described as the part throttle unlock solenoid (what v19 throws it for); the safety checks also flag LMPSHF = $FF (wastegate-fault overboost cut off). |
| Editing computed views (`tsmec.cal.viewedit`) | Select cells in a computed view, type cell maths (+2, *1.05, =12) and press Preview. The change goes back into the source curves: each curve on its own, and all of them together, ranked by how close they get and how little else moves, with the change in every cell shown before anything is written. One cell between two points moves those two points by their interpolation weights; a row or block is fitted as a whole; min/max only moves the table that wins there. Results are rounded to the bytes the tables hold and recomputed, so the preview is exactly what Apply writes (one undo step, slopes rewritten). |
| Where each edit lives (`tsmec.cal.editstate`) | Each table in the tree shows ● when it isn't saved to the file, ⇡ when the Ostrich doesn't hold it yet and ◇ when it isn't in the last BIN built or written; the editor header and tooltip say it in words. Values are read straight out of the ROM image, so they are what the car would run. On connect, if the Ostrich differs, a per-table list lets you keep the tune's values (upload) or take the Ostrich's (one undo step). |
| Live-point keys | While logging or replaying, ▲ / ▼ (Ctrl+Up / Ctrl+Down) move the curve point or points the ECU is reading, weighted by how much it uses each: 1% times the weight on fuel and dwell words, one step on the nearer point of a byte curve. On a fuel table, Wideband fix (Ctrl+Shift+W) applies measured AFR / target there, capped at 15%. |
| Trace trail and cursor | The live cursor leaves a fading trail of the last 20 s (Clear trail), marks the exact spot on the curve with its value, and shades the two neighbour points by weight ("point 6 (70%) and 7 (30%)"). |
| Correction view | On MAPIDL, MAPTBL and WOTTBL the grid can show values, measured AFR / target, the suggested change or hits from auto tune, lean red and rich blue. Apply all or Apply half corrects this table only. |
| Rolling log and WOT trigger (`tsmec.logger.rolling`) | The last 10 minutes are always kept while logging: Save last 10 min. WOT trigger marks the recording at full throttle (TPS 4.0 V), or if not recording saves the pull with 5 s before it to the reports folder's `pulls`; it re-arms when the throttle is closed and rpm is below 2000. Channel profiles (WOT pull, Cruise, or save your own). |
| Log and table linked | Select one curve point and the replay's hit bar marks the samples that used it most (Next hit jumps). Drag across the hit bar to pick a time range: Run replayed log (Fuel, Boost, Knock) and the log scatter then use only that part. |
| Curve hover and log scatter | Hover anywhere on a curve for the interpolated value the ECU would look up there. Scatter draws logged samples (WBAFR, knock, duty...) over the curve on their own right-hand scale, coloured by a third channel. |
| Help pane | View > Show help pane (F1): a dock that follows the selected table with the full description, MP Tuner's text, the ASM lines it was written from, related tables, units and resolution, your note, locked cells and the key-cycle flag. |
| Key-cycle flag (`tsmec.cal.startup`) | 🔑 marks PRSHOT, TTEMPL, TTEMPH and MININC: the firmware reads them only between reset and the main loop, so a live Ostrich edit does nothing until the key is cycled. AMTPSW and CLTIME take effect at the next engine start. Found by tracing the reset path in the ASM. |
| Restore points | Besides every save, a snapshot is kept on a BIN build, an Ostrich BIN write, before auto tune, before taking tables from the Ostrich and on copying to bank B. File > History lists the tables each snapshot differs in; tick some and restore just those (one undo step). |
| Event log (`app.eventlog`) | A dock with timestamped connects, writes, builds, faults, wideband dropouts, alarms and panics, also appended to `events-<date>.txt` in the reports folder. |
| Finding devices (`tsmec.portwatch`) | On start and every 5 seconds the suite finds the Ostrich (it asks spare FTDI adapters for their version, once per plug-in) and the logger cable (the one USB-serial adapter left, confirmed when logging starts). Each is then followed by its USB serial number, so swapped names after a replug don't matter. Modems and built-in COM ports are never opened, and nothing open is probed. Ostrich > Connect goes straight to the found port. A port picked by hand in the setup assistant or Tools > Serial wideband stays put; pick Auto-detect to undo. Tools > Find devices automatically turns it off. |
| Session resilience (`app.keepawake`) | The laptop is kept awake while logging or connected to the Ostrich (Windows execution state, `systemd-inhibit`, or `caffeinate`). If the logger link drops it retries every 3 s for a minute and carries on in the same recording; a wideband that stops reading is logged and reopened. |
| Locked cells (`tsmec.cal.locks`) | Table tools > Lock / unlock (Ctrl+L). Locked cells show 🔒 and are skipped by auto tune, the table tools, cell maths, dragging, computed-view edits (the preview too), copying tables from another tune and `tsmec set`. Revert to saved / known good, undo and a MAP-sensor change still move them. Kept in `<tune>.locks.json`. |
| Ramp edit | Table tools > Ramp (Ctrl+R), or type `0 to 8%` in the Maths box: a change that grows from the first selected cell to the last. Amounts (`0 to 1.5`) work too. |
| A/B banks | F9 swaps the car between the working bank and bank B (set in Ostrich > Banks, default 2); Ostrich > Copy the working bank to bank B keeps the current version there. |
| Rounding | A typed value the ECU can't hold exactly says "Stored as X". Grid decimals follow each table's resolution (fuel words in whole µs, 0.5° spark steps with one decimal) instead of a fixed one or two. |
| Scale fixes from the firmware | Tables whose `.mpt` tag doesn't match how T-SMEC v19 uses them are shown in real units (the note is at the top of the table's description): IDLDEF, AISPN, AISCLD (8 rpm/count), the rpm words ACLRPM, ACCRPM, MPRPML, MPRPMH, RPMDLT, PNDLT, BRPMLO, BRPMHI (8 counts/rpm), ACESPD and LOSPCO (64 counts/mph), SPKADD/SPKRET/IDLADD delta rpm (2 rpm/count), DFRPMH/DFRPML, T2WGKNRD, T2PRTMAX, PNDLTP and MPRMPD (rpm), RPMDEF and CLDPOS (idle air steps), TIMED2 (rpm offset against run time), FANBAT, MPDAGL and MPDAGH (sensor volts), PURMAP, PURHYS, ERRMAP and MPLMOF (pressure differences, no -14.7 offset), BOOSTP (absolute MAP) and INCSRT (a loop-count mask). The bytes and the file's tags don't change. COILLO and RESTBL are tagged psi but aren't pressures, so they never convert to kPa. FWDAIS/REVAIS are still shown as tagged: their real scale depends on the gear. |
| Ostrich bank and layout checks | On connect the safe bank and bank B are read: if one is blank, has a bad checksum or holds a different firmware build, you're told, and PANIC / F9 won't switch the car to it (it's read again first, in case it was fixed). Live updates refuse a tune whose layout (curve point counts) doesn't match the Ostrich. A live update cut short says the checksum is probably bad (code 53 at the next key-on) so you can resend. |
| Toolbar icons (`app.icons`) | Drawn in code with a label beside each: Open, Save, Compare (two pages), Verify BIN (chip with a check), Fuel calc (calculator), Build BIN (hammer). They follow the light/dark theme. |
| Drivetrain (`tsmec.cal.drivetrain`) | Tools > Drivetrain: gear ratios, final drive, tire size (205/60R15 or inches) and the stock tire the ECU assumes. Shows rpm per mph per gear and draws each gear's line over the live or replayed log, with samples coloured by the gear they match (converter slip allowed). Works out true mph from the tire sizes. Writing gear bands (GEARBD) and the speed correction (SPDCOR) into the tune waits for the firmware change that adds those tables; the names are a proposal. |
| One ROM (`tsmec.onerom`) | Ostrich > Connect a One ROM (USB): a One ROM Fire in the 27C256 socket, driven through the official `onerom` tool. Live updates, Send changes, Compare and Write BIN work as with the Ostrich (only changed bytes go over, each read back). Live changes are RAM only, so the status bar says "live only, not saved to its flash" until One ROM: save live changes to its flash (key off) re-programs it (single image, USB plugin, turbo boot) and reads it back. No banks, so PANIC / F9 / trace say they need an Ostrich. Tested against a stand-in for the tool only, not a board. |
| One ROM single-cable logging (`tsmec.logger.rbcp`) | `tsmec rbcp patch ASM OUT.asm [--channels RPM,MAP,...] [--every 2]` adds a routine to the firmware that sends RAM values through the One ROM (RBCP pipe 0) to its USB serial port, so one cable both tunes and logs; `tsmec rbcp log OUT.rbcp.json log.csv [PORT]` records them. At reset the ECU puts the One ROM in command-response mode (knock run from internal RAM), then every 2nd main loop sends a 27-byte frame for the 19 dashboard channels (~0.6 ms of the 10.75 ms loop on the emulator, ~45 frames/s, inferred). With an Ostrich or EPROM it does nothing. The key-off ROM checksum ignores the back-channel bytes so no code 53. Code at 0xF000, back-channel 0xFC00, command page 0xFD00. Tested on the 68HC11 emulator against a modelled One ROM only; needs One ROM firmware 0.7.2+ with the host-control plugin. |
| Feature footprint (`tsmec.emu.footprint`) | `tsmec footprint ASM TUNE.mpt [--out report.md]`, read only: step 1 of the module system. Decodes the assembled firmware (decoder built from the assembler's own opcode tables), walks every main-loop call, interrupt and the reset code (jump tables followed), and lists per feature the code it reaches and owns, the RAM it reads and writes, the tables it reads and the output bits it drives. Removal candidates (cruise, EGR, T2 wastegate, purge, NO2, knock CEL) show the code and RAM freed and anything else that reads what they write. Static: RAM figures are upper bounds where an index register can't be followed. |
| Output router (`tsmec.build.router`) | Step 2 of the module system, not yet in any build the car runs. `router_patch(asm, outmap)` makes the output update take each driver pin's value through a 17-byte OUTMAP table at 0x8F00: up to four moved pins per port (port A: cruise, CEL, ASD, fan, A/C, PTU, purge; port B: EGR, baro, emissions lamp), each taking another function, inverted, or held off. The empty table is stock behaviour: on the 68HC11 emulator the patched output update makes the same port and RAM writes as stock over 300 random RAM states, with routing off and on. Cost: routing off +17 instructions per main loop, on with no moves +60, about +35 per moved pin. Router code sits in free ROM after the main code (0xD4EA). |
| Tests | 435 tests collected. With the five private fixtures in place, a real run gives 427 passed and 8 skipped; point `TSMEC_GOLDEN` at the four archived calibrations and the same run gives 433 passed and 2 skipped. The skips are the assembler parity test (`ASxxxx t6811.asm not available` when ASxxxx isn't installed) and the golden-set checks, which skip when that folder is absent. About 200 of the tests run against the T-SMEC v19 source, the protect template and the car's tune and BIN, which are kept out of the repository (see `NOTICE`): put copies in `tests/fixtures/` or set `TSMEC_FIXTURES` to their folder. Without them those tests are skipped and the other ~120 still run. |

## Not built yet

- **First serial log on the car.** Try it with the key on, engine off: `tsmec log <asm> <port> test.csv --bar 3 --seconds 10`. If the ECU doesn't echo 0x12, the cable or the rate is the first suspect.
- **First Ostrich session on the car.** Start with key on, engine off: `tsmec ostrich find`, then `tsmec ostrich read backup.bin` before writing anything.
- **Full-system emulator.** Routines run today; driving whole scenarios needs the timer, interrupt and A/D models. See `T-SMEC_EMULATOR_PROJECT.md`.
- **Where the firmware disagrees with its labels.** Reading the ASM for the feature pages turned up four things worth checking on the car: MP Tuner's OPTN1 nitrous boxes are bits 5 and 6 but the firmware tests bits 2 and 3; NO2RET above 0x7F adds timing instead of pulling it; the instant overboost cut is MPSHFT + MPSHFA, not MPSHFA alone; and the alky code is commented out in v19, so those tables do nothing. The tuning FAQ's MAPLIM = 0xFF would let the fuel cells learn everywhere, so tuning mode writes 0x00 instead; the FAQ's pump-shot formula multiplies the whole delta where the firmware multiplies the excess over the trigger, and its AETIME advice is backwards.
- **Logs from the car.** The histogram, filters, markers and log compare have only been run on made-up logs and the simulated ECU.
- **Ostrich trace and banks on hardware.** Trace streaming and bank switching are tested against the simulated Ostrich only.

## Run it

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
pytest -q            # quick run, ~1 min: skips tests marked slow
pytest -q --full     # everything (or TSMEC_FULL=1), ~5 min
tsmec check "path/to/tune.mpt"
tsmec gui
```

On Linux, Qt needs `libegl1 libgl1 libxkbcommon0 libfontconfig1` if they aren't already installed.

### Golden set check

The firmware refactor gates on five calibrations rebuilding their BINs byte for byte (playbook task P1-T1). The four archived calibrations are third-party files and are not in the repository, so the check reads them from `TSMEC_GOLDEN`, adds the car's own pair from `tests/fixtures`, and skips (exit 0) when the folder is unset or a file is missing:

```bash
TSMEC_GOLDEN=/path/to/_reference python -m tsmec.build.golden
TSMEC_GOLDEN=/path/to/_reference pytest -q tests/test_golden.py
```

It assembles each pair with the built-in assembler, ignores exactly the two bytes the playbook names (0x800C and 0xFF50, both written after assembly), reports any other difference by address with the nearest label, and exits non-zero on one. `--assembler asxxxx` runs the same comparison over ASxxxx output; that path is written but unverified here, since ASxxxx V5 is not installed.

### Test temp directory and slow tests

pytest's temp tree lives under `~/.cache/pentatune/pytest/run-*` (override with `TSMEC_TEST_TMP`, or pass your own `--basetemp`), not `/tmp`: on the desktop test host `/tmp` was found root-owned mode 755 with `/tmp/pytest-of-warlock` gone mid-run, which broke 341 tests with `FileNotFoundError`. The tree is deleted after a green run and kept after a failure.

The one slow test, `test_main_loop_and_oc1_run_10000_simulated_loops_clean` (~220 s of the ~280 s suite), is marked `slow` and shows as a skip unless you pass `--full`. The coverage ratchet always passes `--full`, so the floors still measure it.

### Coverage and the ratchet

```bash
QT_QPA_PLATFORM=offscreen python scripts/check_coverage.py    # suite under coverage + gate
python scripts/check_coverage.py --update-baseline            # ONLY to re-record the floors
```

One command runs pytest under coverage restricted to `src/` (the package is
`src/tsmec`), prints a per-module report, and exits non-zero naming the module
and the drop when any module falls below its floor in
`scripts/coverage_baseline.json`. The baseline carries the date and the
Python/PySide6/pytest/coverage versions of the run that set it, so a later drop
is attributable. The comparison is by percentage with a tolerance
(`tolerance_pp` in the file, per-module overrides possible), so a small edit does
not trip it, and a failing test that still
executes code does not pull a module down. A normal run never writes the
baseline; `--update-baseline` is the explicit flag that does.

Run it with the five private fixtures in place: the floors were recorded with
them, and without them the fixture-backed modules read near 0% and the gate
fires. That is why the gate is not in `.github/workflows/ci.yml`: the fixtures
are not ours to publish, so CI can only run the suite, never this baseline.

Cause of the shutdown aborts (ticket 11): each GUI test file used to build its own
`QApplication` and let it go, and widgets that outlived it were destroyed twice by
PySide's exit hook (SIGBUS, exit 135, after the summary or mid-run). `tests/conftest.py` now
holds one app for the session and clears widgets before it goes; ten consecutive quick runs and
one `--full` run exit 0. The recipe below stays as a fallback should a different crash appear.

Conditional recipe: if the full run dies with `Fatal Python error:
none_dealloc` (exit 134, no failure line) after the GUI tests have all passed,
that is the shiboken refcount bug recorded for Python 3.11 with PySide6 6.12;
it did NOT reproduce on the Python 3.13.12 venv the baseline was measured on.
If you do hit it, the crashed run is not a coverage result: re-measure with
`python scripts/check_coverage.py --per-file` (one `coverage run -a` per test
file, one combined report) or with `--pytest-args="-k not app"` to skip the GUI
modules, and `--report FILE` re-checks a saved coverage json without re-running.

## Portable build

```bash
pyinstaller packaging/tsmec.spec --noconfirm
```

This produces `dist/pentatune/`, a folder you can zip and run anywhere with no install. `pentatune` opens the app, and `pentatune cli check tune.mpt` runs the command line. Installed with pip, the commands are `pentatune-gui` and `pentatune` (the old `tsmec-gui` and `tsmec` still work).

For a Linux menu entry and taskbar icon: copy `packaging/pentatune.desktop` to `~/.local/share/applications/` and `packaging/pentatune.png` to `~/.local/share/icons/hicolor/256x256/apps/`. The Windows build uses `packaging/pentatune.ico`. Build on each OS for that OS. `.github/workflows/ci.yml` builds both on every push once this is in a GitHub repo. The Linux folder is about 170 MB today; trimming unused Qt modules will shrink it.

## Layout

```
src/tsmec/
  cal/       parser.py (load/edit/save), model.py, curves.py, convert.py (MAP sensor, injectors),
             fuel.py, autotune.py, boost.py, knock.py, history.py, cursor.py, timing.py, ramp.py, meta.py, binimage.py
  checks/    rules.py (add a rule = one decorated function + a test)
  build/     pipeline.py, asm6811.py (built-in assembler), checksum.py, s19.py, signatures.py
  logger/    channels.py, sources.py, logfile.py (CSV + BIN hash header), watchdog.py, wideband.py
  analysis/  report.py, dyno.py
  emu/       hc11mini.py (from smec_tools), firmware.py (run routines against a tune)
  app/       main.py (window, tabs), widgets.py (editors, plots, gauges), dialogs.py (Tools menu),
             panels.py (alarms, boost, knock, dyno, history, banks, wideband), emulator.py
  ostrich.py Moates Ostrich 2.0 driver and live sync
  cli.py
tests/       fixtures/ = the car's current 3-bar tune and BIN, plus the protect template
scripts/     check_coverage.py: per-module coverage report and the ratchet gate
             (floors in scripts/coverage_baseline.json)
docs/        how the project is built and changed (the firmware refactor playbook,
             the module system design)
notes/       research and findings about the ECU itself, not about this code
packaging/   PyInstaller spec and launcher
```

### docs/ and notes/

`docs/` is about the work: how to change the firmware safely, and how the module
system is designed. `notes/` is about the ECU: what the research found out, what
the firmware really does with each table, and the feature ideas that came from
it. The split is not cosmetic: `emu/footprint.py` and `cal/drivetrain.py` cite
`notes/firmware-enhancements.md` in their comments, and the footprint report is
regenerated into `notes/feature-footprint.md` by `tsmec footprint`.

| File | What it is |
|---|---|
| `docs/firmware-refactor-playbook.md` | Ground rules and phase plan for refactoring T-SMEC v19 without ever changing engine behaviour by accident (golden set, proof levels, the 68HC11 rules). |
| `docs/tsmec-module-system.md` | The four-layer design: build-time modules, the OUTMAP output router, user-defined outputs, and the module segment / segment swap. |
| `notes/feature-footprint.md` | Generated by `tsmec footprint ASM TUNE.mpt --out notes/feature-footprint.md`: per-feature code, RAM, tables and outputs, and what removing each unused feature frees. |
| `notes/firmware-enhancements.md` | What the processor has left (ROM, RAM, CPU, EEPROM), the byte-by-byte RAM reclaim list, and the enhancement ideas with their costs and risks. |
| `notes/onerom.md` | One ROM as an Ostrich replacement: what the research found, and the causes of the inconsistent starts. |
| `notes/onerom-coprocessor-report.md` | One ROM as a coprocessor: the six channels the two chips can talk over, and the bench test the address-trace features all depend on. |
| `notes/tsmec-ideas-from-other-tuners.md` | Features worth borrowing from HP Tuners, TunerStudio, Hondata, Haltech and others, with the forum and manual evidence for each. |

## License

Pentatune is free software under the GNU General Public License v3 or later (see `LICENSE`). You can use, change and share it, including commercially, but anything you distribute that is built on it must also be released under the GPL with its source.

The Pentatune name, icon and wordmark are not covered by the GPL, and neither are the T-SMEC firmware files, stock tunes or BINs. `NOTICE` says what each is and who owns it. The wordmark uses Iconian Fonts' Dodger, which is free for non-commercial use.
