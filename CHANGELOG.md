# Changelog

All notable changes to Pentatune are recorded here, newest first. Loosely
follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions
will follow SemVer once the suite starts tagging releases. Dates are when the
work landed on `main`.

## [Unreleased]

### Added
- **Platform profile layer** (ECU-agnostic program, Phase 0 ticket 01): `src/tsmec/platform.py` describes an ECU family as data — CPU/ISA facts, memory windows (absolute addresses, which part's address space, whether the range is even in the file), checksum models (what they cover and skip, how wide they are accumulated versus how wide the ECU actually compares, where the value lives and which bytes may absorb the correction, in which order), the display-scale fix set belonging to that platform, its safety-rule vocabulary, and its transport capabilities including how far each claim is proven. A registry maps `;mpassmfile` to a profile and **refuses to guess** an unknown firmware: the error names the tag, lists what is known, and says where to register a new profile. One platform is registered, `tsmec-v19`, carrying the facts the code already hard-codes (tests/test_platform.py compares the profile with `build/checksum.py` / `build/golden.py` / `cal/parser.py` so the mirror cannot drift). **Nothing in the app reads it yet** — v19 behaviour and bytes are unchanged; tickets 02-05 gate the scale fixes, move the `0x8000` / `0xFF50` / `0x8F00` constants, split rules per platform and de-`<asm>` the CLI onto it. The schema is generation-neutral and reviewed against the NGC3 shape (32-bit PowerPC, a 960 KB image above the 16-bit address space, two CPUs with opposite byte order, three different integrity fields) in that module's docstring, with tests/test_platform.py building exactly that shape as data; the two gaps the review found (per-part ISA, per-OS-build checksum bounds) are recorded there rather than guessed at.
### Fixed
- **Tuning mode no longer trips MPTune's "Unknown table definition code" warning** (tuningmode-mptune-warning ticket 01). The saved-stock-values bookkeeping line `enable()` writes used the `;mp` tag namespace (`;mptuningmode NAME=0xNN,...`), which MPTune reserves for itself, so every re-open of a tuning-mode tune in MPTune printed `Warning->Unknown table definition code at location 7, code = tuningmode` - cosmetic, but it reads like corruption. The line is now a plain comment, `;pentatune-tuningmode NAME=0xNN,...`, outside that vocabulary, so MPTune has no unknown tag to complain about [inferred: plain comments round-trip MPTune untouched, like the template revision blocks; the Windows-bench open/re-save check is still pending]. `is_enabled()`, `saved()` and `disable()` read both forms, so tunes saved by earlier versions still detect and restore, and `disable()` removes whichever form it finds (still forgetting the stale header entry the parser registered for the legacy tag). Which bytes tuning mode writes is unchanged, and an untouched tune still saves byte for byte.
- **Display-scale corrections no longer apply to other ECUs' tables** (ECU-agnostic program, Phase 0 ticket 02). The 35 corrections in `cal/parser.py` (`SCALE_FIXES` / `RANGE_FIXES`, 34 tables) were traced against the T-SMEC v19 firmware but applied by table name alone, so a T-SBEC tune's `AISPN`, `BOOSTP`, `TIMED2` ... were silently re-scaled with v19's numbers (measured: 20 tables on each of the 9 T-SBEC v3 templates in the public wiki archive). `CalFile.load` now resolves the platform from the tune's `;mpassmfile` (`CalFile.platform`, via `tsmec.platform`) and applies only that platform's fix set: v19 keeps all of them, and a tune that names another firmware — or none — gets none, so the `;mp` tags' own display scales show through until corrections traced against that firmware exist. v19 behaviour is unchanged (parse output of the owner's tune, the protect template and the 14 T-SMEC wiki templates is identical before and after; no tune bytes are touched either way). Changing the `;mpassmfile` tag in an open tune (or undoing that change) re-derives every table's scale for the new platform. A v19 tune that is missing its `;mpassmfile` tag now shows the tags' scales too, because the suite will not guess a platform — MPTune writes the tag into every file in the corpus checked.
### Changed
- **Memory-map constants come from the platform profile** (ECU-agnostic program, Phase 0 ticket 03): the bare `0x8000` (ROM/bank base), `0xFF50` (MPTune's checksum fix-up byte) and `0x8F00` (the OUTMAP router slot) literals are gone from `src/tsmec/` — build (checksum, golden, router, asm6811, s19), the emulators (hc11mini, hardware, firmware, scenarios, races, replay_check, lint, footprint, diffharness), the devices (Ostrich, One ROM, RBCP logging, hwcheck, bench kit), and the cal/CLI/GUI image-size checks now resolve them from the `tsmec-v19` profile's windows, image layouts and checksum model. Numbers are unchanged: `tsmec bin`/`build` outputs and the v19 golden set stay byte-identical. New in the profile schema: `ImageLayout` + `Platform.image_layouts` encode the CPU address -> file-offset mapping as data (a 32K BIN's offset 0 is CPU 0x8000; a 64K dump carries it at 0x8000 — the decision ticket 01's review deferred), `Platform.need_window` refuses a missing window loudly, and `Isa.sign_bit` replaces the `& 0x8000` flag-arithmetic masks with `1 << (word_bits - 1)`. `tests/test_memmap_profile.py` enforces the literal ban at the token level (comments and docstrings may still quote the addresses); `tests/test_platform.py`'s drift guard now pins the code's constants to the profile from the code side.
### Changed
- Safety rules are platform-scoped (ECU-agnostic Phase 0, ticket 04): `tsmec check`, the Tune tab's check panel and the build pipeline now run the rule vocabulary of the calibration's own platform, resolved from its `;mpassmfile` header. Rules written against v19 table names run only on v19 calibrations; `curve_slopes_consistent` is generic and runs for every platform. A calibration that declares no ECU keeps the v19 set it has always been given, and one declaring an ECU this suite has no profile for is checked by the generic rules only - its declaration is never silently treated as v19.
- **Platform-keyed golden sets** (ticket 06 of the ecu-agnostic program). The golden gate is now a registry keyed by platform id (`src/tsmec/build/golden_sets.py`); the T-SMEC v19 five-pair gate is the `tsmec-v19` entry and is unchanged (no flag still runs exactly it; `python -m tsmec.build.golden --platform all`, `--platform <id>` and `--list-platforms` are new). First non-v19 sets, from the public turbonator-wiki archive: **T3** and **T3 II** rebuild their released BINs byte for byte except the `CHKFIX_*` byte and 0xFF50 (4 images, [measured]; every file SHA-256-pinned), and **T-SBEC v3** (9 calibrations) and **T-GLHS** (2) are gated on ASM-internal consistency only because the archive ships no released BIN for them - assembles, reset vector in ROM, deterministic across differently placed copies, and (SBEC only) the v19 checksum arithmetic applies. That gap is printed with every report of those sets. No family's checksum routine is traced here (ticket 07); T3 II's `ENDITM_ECUID` sits at 0x8004, not 0x8002, so the firmware's compare byte is 0x8005, not the model's 0x8003 - recorded, not resolved.
- `scripts/fetch_golden_archive.py`: extracts the golden fixtures from the local turbonator-wiki clone (no download) into a git-ignored folder (`TSMEC_ARCHIVE_FIXTURES`, default `tests/fixtures/archive`), checking the zips and every member against pinned SHA-256s, writing a self-ignoring `.gitignore` before the first file and refusing when git would not ignore the destination. Only names and hashes are committed, never the third-party files (`docs/golden-sets.md`, `NOTICE`).
- `scripts/check_all.py` reports each platform's golden set as its own gate (`golden:tt3-v1`, `golden:tt3ii-v1`, `golden:tsbec-v3`, `golden:tglhs-v1`), `SKIPPED` with the missing files when the archive is not extracted. The v19 `golden` gate keeps its command and skip rule and is never replaced by them.
- `asm6811.assemble(..., quirks=...)`: two opt-in ASxxxx behaviours the T3 / T-SBEC / T-GLHS sources need (`chem`: CHeM2 metadata lines, which ASxxxx rejects with an error and skips; `hash-expr`: `~#sym` read as `~sym`), both measured against ASxxxx V05.50 - the built-in assembler equals it byte for byte on all 15 archive calibrations. Off by default, so the v19 build is strictly unchanged.
- CI skip budget 215 -> 219 (Windows 218 -> 222) for the four archive-backed tests that cannot run without the extracted archive.
- **The CLI resolves the firmware ASM from the platform** (ECU-agnostic Phase 0, ticket 05): `build`, `channels`, `log`, `footprint`, `faults`, `emu` and `rbcp patch` resolve `<asm>` in one order - the explicit `<asm>` argument wins (every v19 invocation in the docs is unchanged), then `--platform <id>` names a registered profile, then the tune's own `;mpassmfile` declaration is looked up through the platform registry; `channels` and `log` take no tune, so they have the first two steps only. `<asm>` is now optional on the commands that also take a tune (`pentatune build CAL OUT` works for a tune whose firmware sits beside it, matched case-insensitively because MPTune writes the tag from its own machine's spelling). When an explicit `<asm>` or `--platform` disagrees with the tune's declaration, the command says so and goes on - a warning, never a refusal. A tune that names no ECU is announced wherever it is loaded: every CLI calibration load prints the undeclared-ECU notice on stderr (its scales come from the `;mp` tags since ticket 02, and that must not be silent), and the app's status bar says the same when a tune is opened. `feature` and `info` take no ASM and are unchanged.

## [0.1.5] - 2026-12-19

### Fixed
- Clicking the "Computed views" root row in the tune tree no longer crashes the app with "KeyError: 'views:parent'" (ticket 60) - it is a category header, so selecting it now does nothing.
- The crash dialog no longer claims a report was saved when it wasn't: the report is verified on disk after writing, and a failed save now says so honestly instead of staying silent.

### Changed
- README: download buttons and status badges under the description; docs updated for the repository now being public.

## [0.1.4] - 2026-12-18

### Fixed
- **Check for updates now works.** The updater checked only this (private) repository, which answers 404 to every unauthenticated request, so installed clients always saw "no published release was found on GitHub yet" (ticket 59). It now falls back to the public releases mirror, [WarlockSyno/Pentatune-Releases](https://github.com/WarlockSyno/Pentatune-Releases), where the download binaries live - still plain unauthenticated requests, no tokens, no telemetry. Release-page links from the mirror are accepted too. Note: installs of 0.1.2 and older still only know the private repository and need one manual update to 0.1.4 (or newer) before the fix reaches them.

## [0.1.3] - 2026-12-18

### Added
- Parallel test runs (ticket 56): `pytest-xdist` is a dev dependency and `pytest -q -n auto` is the supported way to run the suite — it spreads across every core, and each worker gets its own temp tree and settings paths so nothing is shared. The CI skip-budget guard keeps working under xdist (counted once on the controller, never per worker; measured: the no-fixture skip count went 210 → 211 with the `quit-busy` slow mark, and the budget moved with it). The `slow` marker now also covers the other deliberately-slow tests (hardware-thread joins that wait out real timeouts, emulator near-real-time runs, watchdog grace periods), so `pytest -q -n auto -m "not slow"` is a fast everyday run (measured: about a minute on the 16-core dev box, vs about 5 for the full suite) while `--full` (and CI through `check_all.py`, whose pytest gate now passes `-n auto`) still runs everything.
- The Emulator tab's intro no longer claims the emulator is routine-level only with "no interrupts, timers or sensors yet" (ticket 30): since the full-board hardware model that statement was stale — the Outputs screen runs the whole model. The routine-level runner now lives under the tab's **Advanced** sub-tab, with the Spark check unchanged beside it, and the compute gating names what it needs (an open tune, the firmware ASM, and the tune's MAP-vs-count axis for the psi grid).
- The **Emulator tab's Outputs screen** (ticket 30, the ECU-sim prototype ported to Qt): a **Compute** button runs the firmware's own code at every rpm x MAP point of a coarse grid in a background worker, with a progress bar, a Cancel button and a stale marker when the tune text or a slider has changed since the last compute. The outputs stack as full-width tables — Spark advance, Fuel pulse width, Wastegate duty, Dwell time — each with a show/hide checkbox, and one operating point moves over all of them, set by hand (RPM / MAP) or by playing and scrubbing a scripted drive cycle (idle, full boost, back to idle) with the Log tab's strip charts following the playhead. Sliders set **Max boost** (written to a COPY of the tune — the MPSHFT overboost fuel cut — never the open one), **O2 feedback trim** (the fuel-trim RAM cells) and **Knock retard** (the per-cylinder retard RAM cells). The modified tune is computed against the baseline (the saved file, ticket 04's definition) with green/red per-cell delta shading and a delta callout at the operating point. Only outputs the log-replay accuracy harness has compared against the car show as numbers (spark advance, fuel pulse width); wastegate duty and dwell are labelled **unvalidated**, and grid points whose run fails the harness's validity rules are hidden with the reason in the table note. A permanent disclaimer on the tab: *"Emulated output from the firmware's own code on a software model of the ECU. It can differ from the real car. Do not use it as proof a tune is safe."* Tested offscreen on the synthetic tune with the emulator run injected (tests/test_synth_emulator_outputs.py, no fixtures).
- **Editable group descriptions** (ticket 47): every group (folder) card in the tune tree now has an **Edit description...** button - some tunes carry garbage in their group descriptions (formula fragments saved by old MPTune tools, like the classic `Starting fuel lookups. ATOFF*4))*4`), and you can rewrite the text right on the card instead of hand-editing the .mpt. A small editor opens with a live character counter (cap 200), and **Save** stores your text in `<tune>.descriptions.yaml` NEXT TO the tune - the tune file itself is never written, and the dirty marker does not move. Your description survives reopening the tune, **Reset to the tune's text** brings the original back (both stored copies are removed), and a group with no description in the tune can be given one too. Tunes kept on read-only media fall back to a per-user file in the app data folder.
- A **Reset offset** button in Analyze > Compare logs (ticket 50): puts the second log's time offset back to 0 s and redraws; it is enabled only while an offset is applied.
- MAP and BOOST are derived when replaying or analyzing a log that records MAP volts (`MAPV`) but no MAP psi, e.g. the 2026-12-15 channel sets (ticket 49): the volts go through the open tune's own MAP sensor constants (the ECU's `ConvertMAPVoltsToValue` scale), so the **AFR by rpm and boost** grid, the Histogram and Compare logs channel lists, and the Log tab's replay all see the same MAP and BOOST a live session would have logged — with no tune open, the MAP channel's own bar scale stands in. The Log tab's grey source line marks it (`Replay of run.csv · MAP derived from MAPV`), and an empty grid is never silent: the Analyze summary names what is missing ("no boost channel (MAP) in this log; nothing to bin", likewise a missing RPM or AFR channel).
- An **Event log** toggle (ticket 45): the panel is hidden until you open it — tick the **Event log** button on the Log tab's controls row (next to Start) or the now-checkable **View > Event log**; both are one switch, so closing the panel with its own X unticks them, and a fresh install starts with it closed. Events keep being written to disk whether the panel is visible or not.
- The "Edit my views (views.yaml)..." pseudo-row is gone from the tree (ticket 53): it looked like a view but wasn't one. The actions moved into the context menus above, and the save notice now explains itself: "Saved next to your tune as `<name>.views.yaml` — your views travel with the tune. Built-in views are always shown too."
- The tune tree hides the MPTune-era **"99 - Calculated Tables" group by default** (ticket 54): the Computed views branch at the top already shows the same numbers assembled. The group is matched by its source path component (`Calculated_Tables`, a named constant — never the English display string), a checkable **Show the tune's calculated-tables group** action in the tree context menu brings it back and is remembered app-wide in settings, and the tree search still finds the hidden group's tables — the search field and the toggle's tooltip both say so.
- A right-click context menu for computed views (ticket 53): the **Computed views** branch offers **Edit my views...** / **Create my views...** (when no views.yaml exists yet, the template is preloaded) and **Refresh views**; a computed-view row offers **Edit this view...**, **Duplicate view...** and **Delete view** (duplicates and deletes rewrite views.yaml safely — parsed back before the write — and refresh the tree; built-in views can only be duplicated into your own file). `F2` on a view row opens the editor too, and the computed-view page keeps a discoverable **edit my views** link in its header.
- A cursor-following hover card on the computed views (ticket 51): over a cell of a 2D grid or 3D surface it shows the cell's axis coordinates, the final computed value, and a per-source-table breakdown of what supplies that value (each table named with the number it contributes, plus a note when a `clamp()` in the expression limited the result). The card is frameless and click-through — it never intercepts a click or steals focus, refreshes only when the cell under the cursor changes, shows a clear "No data for this cell." line over gaps instead of stale content, and flips to stay inside the screen at the edges. The formatting core is a pure, tested function (`tsmec.app.views.format_hover`).
- Snapshot descriptions in File > History (ticket 52): every snapshot row carries a description - the note typed for it when there is one, shown prominently in a details line above the diff list, otherwise a change summary synthesized at display time from the diff against the previous snapshot (`save - 3 tables changed: CLDMAP +2 cells, REVLM2 1 cell, +1 more`: first three table names, then "+N more"; a first snapshot says honestly that it has nothing before it to compare). The two diffs are labelled so they cannot be confused: the row description is what the snapshot changed vs the previous snapshot, the tick-list beside it stays vs the open tune. **Snapshot now...**'s note field now says it is shown in History.
- A rich unsaved-changes prompt (ticket 55): closing or opening another tune with unsaved edits names the tune file (middle-elided with the full name in a tooltip) and lists what changed since the last save - per table the name, display name, cell count and one representative was → now value at the grid's own decimals; more than four tables collapse behind a "+ N more" expander that scrolls instead of growing the prompt. A single "other settings changed" row appears when only header/settings differ, and the prompt says a snapshot of the tune as it is now will be kept in History when you save. A failed save keeps the prompt open with an error line and a Save as... affordance; an untitled tune offers Save as... from the start. Every `_maybe_save()` caller (close, open another tune, open a BIN) shares the same prompt, and long file names, 100-character table names and 40-table diffs stay inside the prompt's fixed size caps.

### Changed
- Clicking a group (folder) in the tune tree is a destination, not a dead end (ticket 43 follow-up): the card now shows the group's description plus every table in the group as a link that opens it exactly as clicking it in the tree would — same selection, help-pane and dirty-state behaviour — and names sub-groups; a group with no tables of its own says so instead of showing only a title. Nothing auto-opens; descriptions are HTML-escaped, wrap, and carry the full text in a tooltip.
- The Compare-logs overlay is unambiguous about which trace is which (ticket 50): the chart legend and the min/avg/max stats lines use the actual file names instead of "This log" / "Second log", the x axis reads "seconds from each log's start", with "(offset +N.NN s)" appended and the second file marked "(shifted)" (in the legend and beside the file button) whenever a non-zero offset is applied, and **Auto align** now reports in the stats line what it did — "aligned the second log +12.40 s", or why it could not. The default overlay behaviour and maths are unchanged (offset still 0.00 s until you move it).
- The tune card's primary button now reads **Open first table** (ticket 44) instead of "Start tuning: open ENDIT1..." — the raw internal table name and the elision dots are gone; the button's tooltip names the table it will open ("Opens ENDIT1 - the tree on the left lists all 520 tables").

### Fixed
- Plain buttons no longer draw their text nearly flush against the edges on Windows (ticket 46): the theme stylesheet now carries a QPushButton padding rule (4px 12px, matching the QToolButton rule's comfort), and the inline-styled PANIC / Back-to-working-bank toolbar buttons and the TUNING MODE ON badge were widened to the same padding.
- The Command Palette (`Ctrl+K`) no longer blends into the window behind it (ticket 48): the pop-up now reads as a layer in both themes, with a 1 px border in the theme's border colour, a background lifted above the app window, rounded corners and a subtle drop shadow, and the result rows highlight clearly on hover and selection (a tinted accent row in either theme). A search that matches nothing now says "No matching commands" instead of showing an empty list, and the palette re-reads the theme when opened, so switching between light and dark is picked up immediately.

## [0.1.2] - 2026-12-16

### Added
- A tune card in place of the start page once a tune is open but no table is (ticket 42): file name, table count, MAP/injector line, the safety-findings count and a button into the first table. A loaded tune is never shown beside the start page's recent-tunes list, so "No tunes opened yet" can't go stale under an open tune.
- A readiness line on each auto-tune panel (Fuel, Boost, Knock, ticket 40): before any sample exists it names the channels and conditions a log sample must meet — Fuel: MAP, AFR (the wideband's WBAFR wins), TPSV, COOL, RPM, warm engine and steady throttle; Boost: the DCWOT/T2DCWOT duty table and MAP, BSTT, TPSV, RPM at full throttle above 3,000 rpm; Knock: the WOTMAP and HOTMAP spark tables and RT1-RT4, MAP, TPSV. A log missing a channel is known before the Run, not only as a skip count after it (the wording reuses the panels' existing skip reasons; no new eligibility rules).
- Named channel presets for logging (ticket 09): the Channels dialog has a **Preset** list and `pentatune log ASM PORT OUT.csv` accepts `--preset idle` — **Default** (the default channel set itself, unchanged and still pinned by test) and **Idle**, a small set for idle-quality work: RPM, target idle speed (`TgtIdl`), MAP, MAP volts, TPS, coolant, battery, injector pulsewidth, spark advance, AFR, O2 sensor, the O2 closed-loop countdown and the ERS fault-bit registers. Channel names the firmware doesn't tag are skipped, never an error.
- An optional live **ModelAFR (model, not measured)** row in the Log tab's Values list, next to AFRatio (ticket 09): while a tune is open, it is the AFR the tune's fuel tables deliver at the live MAP and throttle position, by the same MPTune fuel model the Fuel calculator reports per table point (`fuel.model_afr`) — a computed value from the tune, not a measurement. It shows live only; recordings keep the measured channels, so CSVs and log analysis are unchanged.
- A log-replay accuracy harness for the emulator (`src/tsmec/emu/replay_check.py`, `python -m tsmec.emu.replay_check ASM CAL LOG.csv`): feeds a steady segment of a recorded log back into the emulator as stimulus and prints, per channel, the logged median against the emulated one with the error and a tolerance verdict, so emulator accuracy is measured instead of assumed (ticket 29). Limp-in/fault-code runs are flagged comparison-invalid, and pre-189cfa8 logs (old InjPW/FINADV scales) are refused unless `--old-scales` applies the inverse correction.

### Changed
- Live updates are an explicit per-session ARM (ticket 37): the old **Ostrich > Live update on every edit** choice (remembered, now **Ostrich > Offer to arm live updates at every connect**) is only an offer — it never sends anything by itself, and an upgrade that had it stored on starts disarmed like a fresh install. Edits and undos reach the emulator only after **Ostrich > Arm live updates**, which arms the current device and working bank for the session: the status bar shows **ARMED** in bold with the device name and bank every edit goes to, and reconnecting, opening or reloading a tune, disconnecting and closing the window disarm again. **Send changes now** (`Ctrl+U`) works either way.
- Boost and Knock auto-tune now take the same restore-point snapshot Fuel does before Apply (ticket 40): "Before boost auto tune" / "Before knock auto tune" in File > History, and the apply stays one undo step. The dashboard-wide "snapshot before auto tune" guarantee no longer stops at Fuel.
- The Ostrich / One ROM reconcile dialog no longer starts every conflict at "Keep tune (upload)" (ticket 39): each table starts undecided, shows its cell-by-cell old -> new values, and the commit button stays disabled ("Decide N more tables") until all are decided, then names the action ("Write 2 tables (24 cells) to One ROM") with the device and totals of writes vs takes. "Not now" is the default button and Escape, so Enter on an untouched dialog sends nothing.
- The Pre-flight screen before **Ostrich > Write BIN** and **Build BIN** describes what is actually being written (ticket 33): for a write it names the chosen BIN with its size and SHA-256, states the destination bank (whose contents are not read back there), and diffs the outgoing image's own decoded values against the known-good (or saved) tune — edits still only in the open tune are listed separately as "Local edits not included in this write"; for a build it says the review covers the open tune the BIN will be built from, with the checksum and reset vector checked by the build itself.
- A problematic Pre-flight now fails closed (ticket 34): **Cancel** is the default button, so Enter and Escape both cancel; the red "... anyway" override is never the default and stays disabled until the explicit "I have read the problems above" checkbox is ticked; a structurally invalid image (wrong size) cannot be overridden at all. The "Build stopped" force-build box is pinned by test: No (do not build) is both the default and the Escape button.
- The log-replay accuracy harness reads limp-in idle logs the way the car wrote them (ticket 28 follow-up): it accepts the AvTPS/AvMAP average columns when TPSV/MAPV are absent and says which column it fed; it recognises a car log that is itself in the MapStuck limp-in (logged MAP pinned at the 32-count TPS-simulated floor, the psi/AvMAP column disagreeing with the MAPV volts, or code 13 in the logged fault registers) and, when the emulator limps the same way, reports "both in limp-in" and compares the emulated limp-in MAP against the log's instead of declaring the comparison invalid — "invalid" is kept for exactly one side in limp-in. The default run is now 8 s (`scenarios.REPLAY_IDLE_DURATION_MS`; `--duration-ms` still overrides), long enough for the key-on prime and starting fuel to decay, and the idle stimulus is available stand-alone as `scenarios.replay_idle()` (real four-blade distributor, every channel constant from t=0, TPS clamped to the learned minimum).
- Reports, logs and crash reports moved into the per-user Pentatune data folder (`tsmec.appdata`, ticket 31): `%LOCALAPPDATA%\Pentatune` on Windows, `~/Library/Application Support/Pentatune` on macOS, `~/.local/share/pentatune` on Linux, in `reports/` (hardware check reports, WOT trigger pulls), `logs/` (event log, the Log tab's recording default) and `crashes/` sub-folders — instead of `~/T-SMEC Suite reports` / `~/Pentatune reports` in the home folder. The first run moves whatever the old folders hold into the new one (one log line, nothing deleted, a folder whose move fails is kept whole, and the move never repeats), `$TSMEC_REPORTS` still overrides, and Help > **Open Pentatune reports folder** opens the new location. The Log tab's "Record to file" and "Save last 10 min" dialogs now start in the `logs` folder but can still save anywhere; files you already saved elsewhere are never moved.
- One name for the companion tuning program: it is called MPTune everywhere (About box, help, dialogs, CLI output, docs, comments) instead of the old two-word spelling. Nothing parsed from the files or output MPTune itself writes changed: the `;mp...` / `;MPScan;` tags and the header lines MPTune writes are untouched. (ticket 32)
- Removed the Tune / Live / Review workspace buttons (Ctrl+1/2/3) from the toolbar and View menu. Everything they did stays reachable: View > Show live gauges, the Safety Checks badge, View > Show undo history, the Changed only box (`Ctrl+Shift+D`) and Go > Follow the ECU. A workspace setting saved by an older build is ignored.
- The Log tab no longer dictates the whole window's size, and the main window fits a 1366x768 laptop on every tab (ticket 36): the gauges and the six strip charts scroll inside the Log tab, the Analyze and Emulator pages scroll inside themselves, a layout saved on a bigger screen is clamped back onto the current one at start-up, and View > Reset window layout now really lands at its 1280x800 default instead of being silently clamped by an oversized layout minimum.
- Log tab controls and charts are readable at a glance (ticket 41): Start/Stop, Play/Pause, Marker, Close replay and the replay slider have 44 px hit targets; the six strip charts share one readable time axis drawn from the samples' `t` (first/last seconds and the span along the bottom edge, so a changed sample rate no longer distorts the picture); and a gap in a replayed series draws as a break in the line instead of collapsing into a fast change. Every gauge, chart and Values row labels a channel with its own name (RPM, BOOST, AFRatio, FINADV, WGDC, KNOCK) with the unit beside it — the old Spark / WG duty / AFR aliases and the doubled "AFR AFR" gauge label are gone.
- During a replay the data source is no longer ambiguous (ticket 38): the source picker and Start are disabled with the reason on their tooltips while a replay drives the gauges (Start can no longer silently discard the replay — a **Close replay** button on the replay bar stops it on purpose), a grey source line on the Log tab and the main-window status bar name what is feeding the gauges and its sample age (Live adapter `<port>` / Replay of `<file>` / Simulated / Stale), and the shared live-state store now carries the source name and kind so other panels can show where their samples come from.

### Fixed
- Boost and Knock "Apply to tune" is disabled — with the reason in the status line and the button's tooltip — while the tool is unavailable for the calibration (no `DCWOT`/`T2DCWOT`/`WOTMAP` table, or no calibration open), instead of staying enabled and silently doing nothing (ticket 40). The Fuel panel gets the same treatment when a calibration has no fuel targets.
- Opening a tune no longer leaves the start page in the editor (ticket 42): on a first-ever load (no last table to restore) the editor now shows the tune card, and the "No tunes opened yet" recent-tunes state can no longer sit under an open tune.
- The Live gauge dock stopped updating during replay and live logging with an error (introduced after 0.1.1, never released); it now reads the Log tab's derived channels again, with a test that feeds it a sample.

## [0.1.1] - 2026-12-15

### Added
- The liability disclaimer (owner-approved wording, tickets 14 and 16): one constant (`src/tsmec/disclaimer.py`) shown by a new Help > `Disclaimer...` item, from the About box, and once on first run (a single OK, remembered in QSettings by a hash of the text, so it reappears only when the wording changes, and never while the setup assistant is open). The same text sits verbatim in `NOTICE` ("No warranty, no liability") and at the bottom of `README.md`, guarded by a drift test (`tests/test_synth_disclaimer.py`).
- Help > `Check for updates...`: a manual, one-request check of GitHub Releases for a newer stable version (never automatic, no settings, no download). The request is a plain GET to `api.github.com` with a `User-Agent: Pentatune/<version>` header, run off the UI thread, and every failure (404, rate limit, offline, timeout) ends as a plain "couldn't check"; documented in the user guide. (`src/tsmec/updatecheck.py`)
- Non-technical user guide (`docs/user-guide.md`) covering installation (Windows installer/portable, Linux AppImage/Flatpak), first-run setup, safe tune editing, logging/auto-tune, live tuning, building BINs, keyboard shortcuts, icons, and troubleshooting.
- In-app documentation dialogs (`app/helpdocs.py`) accessible from the expanded Help menu and Start Page: offline searchable User Guide (`Help > User guide...`, bundled in PyInstaller builds), Keyboard Shortcuts & Icons Legend (`Help > Keyboard shortcuts and icons...`), Table Help Pane (`F1`), and About Pentatune (`Help > About Pentatune...`).
- User guide (Windows): documented that uninstalling the installer leaves your settings in `HKEY_CURRENT_USER\Software\Pentatune`, how to delete them (`reg delete HKCU\Software\Pentatune /f` or regedit), that a portable copy shares those settings with an installed copy, and that the SmartScreen first-run warning wording is unverified (the docs no longer promise the exact dialog text).
- Named 3-bar MAP sensor presets (ticket 24): a `Sensor` picker with a live diff/error preview in Tools > Change MAP sensor, and `pentatune mapsensor <cal> 3 --sensor gm-12223861` (plus `--list-sensors`). The GM/Delphi 12223861 constants (MAPMULT 0x07 / MAPADD 0x00F1) come from a fit helper (`tsmec.cal.convert.fit_map_constants`) that turns a datasheet curve into converter constants and refuses curves needing a negative MAPADD; its fit reads about 0.11 psi rms / -0.48 psi worst over 0.5-4.9 V, against about +1.1 psi rms for the tune's own S60 3-bar constants (`volvo-s60-3bar`).

### Changed
- One name for one concept: the total-timing grids are called `computed views` everywhere (the Total timing editor note, the CLI `show` output and diff/tree descriptions) instead of mixing `Calculated ...` and `Computed views`.
- Contextual GUI layout and controls:
  - The toolbar `PANIC (F12)` button now appears only when connected to a bank-capable Ostrich, and a contextual `Back to working bank` toolbar button appears while the car is on the safe bank or bank B.
  - The `Ostrich` menu shows every action but disables the ones that do not apply (disconnected, Ostrich vs One ROM, no tune open) with the reason as a tooltip, and the status bar hides the duplicate `Ostrich: not connected` text when disconnected.
  - Status bar lights (`ECU`, `Wideband`, `Ostrich`) are all clickable with pointer cursors.
  - Tune-dependent actions (`Save`, `Compare`, `Fuel calc`, `Build BIN`, `Undo`/`Redo`, and the Safety Checks badge) disable or hide until a calibration is open.
  - Curve editors hide log scatter, scatter colour, live-nudge/wideband-fix/clear-trail buttons, and auto-tune `Apply all`/`Apply half` buttons until log/live/auto-tune data applies.
  - The Log tab disables `Save last 10 min` and `Marker (M)` when idle, and hides `Reconnect if the link drops` when using Simulated data.
  - `File > Settings...` now includes plain-language helper captions explaining optional fields (including the built-in 68HC11 assembler).
- README and `docs/README.md` lead with release downloads and the User Guide for non-technical users; `docs/features.md` updates hardware verification status to match landed bench/car sessions.

### Fixed
- The logger's FINADV (FinalAdvanceActual) channel decoded its byte through the MPScan tag's 0..255 ->
  -64..64 mapping, which adds a -64 deg offset the firmware doesn't have: the ASM stores a signed byte in
  0.5 deg units (dwell code: 0xA6 = 166 counts = 83 deg), so key-on read -64 and idle read -48..-31 where
  the engine really sat at 0 and +16..+32 deg BTDC. FINADV now decodes as signed byte x 0.5 deg (gauge and
  spark chart -64..+64 deg), via a new per-channel tag override table (`tsmec.logger.channels.TAG_OVERRIDES`).
  Logs recorded before this fix keep their stored values: a log holds decoded numbers, not raws, so old
  files are not re-scaled.
- CLI: `show <cal>` no longer dies with `UnicodeEncodeError` on Windows when output is redirected (cp1252/cp437
  consoles); characters the code page cannot encode print as `?` and the stream's own encoding is kept.
- CLI: an unknown table (`show`, `set`), unknown feature key (`feature`), a non-32K file given to `bin`, and a file
  that is not a calibration (every command that reads a tune) now print one `pentatune: error:` line and exit 2
  instead of a traceback. Unknown table names suggest close matches and are rejected before anything prints.
- `injectors` with a size of 0, a negative size or a non-finite size says so, instead of blaming a missing
  `;mpinjsize`.
- The window title's `*` and the unsaved-changes prompt follow "differs from the file on disk": undoing back to the
  saved state (or re-entering the old value) clears them, redo and undo past a save set them again.
- `docs/development.md` lists why 21 tests skip on a full-fixture Windows run (all intended).
- Logger: the `InjPW` channel (InjectorPulsewidth word, RAM 0x5B/0x5C) now decodes as raw x 0.004 ms (one
  output-compare count = 4 us: /8 timer prescaler at a 2 MHz E-clock, "timer resolution = 4uSec per tick"), not
  the MPScan tag's raw x 0.75 "mSec". Idle is now ~2.1 ms, not ~400; the `mSec` label is kept and is now correct.
  Injector duty (watchdog alarm and the dyno panel's peak duty) reads the new scale. **Logs recorded before this
  fix hold values decoded with the old (wrong) scale and are not migrated — InjPW numbers in them are 187.5x too
  big and their duty figures are wrong.** Re-record logs, or divide old InjPW values by 187.5 to get ms.

## [0.1.0] - 2026-12-02

### Added
- Ostrich write-retry hardening measured on firmware 20.09: retry pause 0.7 s (the
  measured proactive-nak window), tracked-page re-select on naks, `VV` resync plus
  one bounded extra send; seven regression tests and the synthetic recovery-ladder
  replay fixture (`pentatune bench replay`).
- DRB actuator keep-alive verified by the repeat-stream content (never by echo
  position); bounded drain for the minutes-long post-stop idle bursts; the GUI
  test timer survives a latched test. Five regression tests.
- Race 2 (spark-cut pattern poisoned) and race 6 (AIS blind store in the decel
  kick) firmware fixes as in-memory patched images; stock replays stay CONFIRMED,
  patched replays CLEARED, deferred races 1/3/5/8 untouched.
- Env-gated real-log analysis tests (`TSMEC_LOG`) and deterministic Windows-path
  tests.
- Boot prime regression test: base cal writes the key-on prime then the loop
  baseline, the no-prime cal writes zero.

### Fixed
- Ostrich address trace per the Moates Hardware Protocols sheet: streaming +
  windowed-only + report-all + relative window (chip offsets), `packets` honored;
  `trace_hits` parses raw streaming groups and `O`-framed single-response packets.
- Bench replay accepts transcript-only fixtures (the retry ladder replays without
  an image capture).
- Scenario trace comment: the polled value is the loop baseline, not the prime.

### Changed
- Internal (#26): `app/main.py` (4,514 lines) split without behaviour change. LogTab and AnalyzeTab
  live in `app/logtab.py`, TuneTab, AutoTunePanel and the small tune dialogs in `app/tunetab.py`,
  and the document operations (open, load, save, save-as, snapshots, restore points, history) are a
  `DocumentMixin` in `app/document.py`; `tsmec.app.main` re-exports every moved name so existing
  imports keep working. The round-named modules are renamed by content: ui9 -> chrome, ui10 ->
  commands, ui11 -> startpage, ui12 -> hwdialogs, ui13 -> actuators, ui15 -> ostcompare, tools7 ->
  tunetools. `main.py` is 2,591 lines. The hardware window-controller extraction (about 85 methods)
  is its own design-first ticket; coverage floors are unchanged.
- CI (#36): the release build jobs wait for the `check` job (`needs: check`), `ruff check` runs once
  (as the first gate of `scripts/check_all.py`) instead of a separate ci.yml step, and a manual
  `release.yml` run now checks only `__version__` (`--lenient`) so a branch whose version bump is
  still in flight can build; tag runs keep the full `__version__`/metainfo/CHANGELOG/tag agreement.
- Release tooling (#36): `release_check.py` refuses when the CHANGELOG has two `## [version]`
  headings for one version, and this file now has a single `[0.1.0]` section (the placeholder
  `Initial import` section is merged into it).
- Internal (#19, S7 slice 7): the GUI hardware worker is now the default. Unset or `1`/`true`/`yes`/`on` enables threaded mode; `0`/`false`/`no`/`off` explicitly keeps the synchronous path, and invalid values retain the synchronous fallback.
- Internal (#19, S7 slice 6 review F1 to F3): with `TSMEC_HW_THREADED=1`, quit abandons and joins cancellable work, waits for an uncancellable One ROM commit instead of destroying its QThread, stale results cannot clear a gate for in-flight work, and close stays refused until an abort has actually settled. The default inline path is unchanged.
- Internal (#19, S7 slice 6): with `TSMEC_HW_THREADED=1`, bulk hardware actions show busy and block progress in the status bar, conflicting actions are gated without disabling PANIC or bank safety actions, and close/quit joins the worker; Ostrich writes wait up to 15 s before a safe abandon with the S6 mixed-ROM warning, while One ROM flash commits refuse close. The default inline path is unchanged.
- Internal (#19, S7 slice 5): with `TSMEC_HW_THREADED=1`, bulk ROM operations, the Banks dialog and the One ROM two-phase save run through the worker; block progress is relayed to the GUI thread, with the default path unchanged.
- Internal (#19, S7 slice 4b review F8): the flag-off tests explicitly clear `TSMEC_HW_THREADED`, so an exported threaded flag cannot change their inline characterisation.
- Internal (#19, S7 slice 4b review F4): when building the worker-side bank re-check raises, threaded mode now carries `BankCheck(None, 0, why)` instead of raising; the worker still reads the bank and refuses a blank or corrupt target with the normal message.
- Internal (#19, S7 slice 4b mutation survivors M37 and M08): a threaded-window test refuses a valid-checksum bank with a different firmware build against the working bank; a queue test refuses a trace poll while an urgent bank switch is queued.
- Internal (#19, S7 slice 4b review F10): with `TSMEC_HW_THREADED=1` a watchdog PANIC that arrives while a connect is in flight is no longer silently ignored: it adds an alarm line and a status line saying it was not done (the Ostrich is still connecting), and one critical box per connect; a PANIC pressed by hand gets an information box.
- Internal (#19, S7 slice 4b review F9): with `TSMEC_HW_THREADED=1` two PANICs (two F12 presses, two watchdog alarms) that merge into one queued switch and are refused give one critical box and one alarm line, not one of each per press.
- Internal (#19, S7 slice 4b review F7): with `TSMEC_HW_THREADED=1` the trace asks the hardware worker for one poll at a time: a 200 ms tick is skipped while the last poll is outstanding, so a blocked worker no longer collects hundreds of waiting poll tickets that are all delivered at once when it comes back.
- Internal (#19, S7 slice 4b review F6): with `TSMEC_HW_THREADED=1` a PANIC (F12, the button, the watchdog) asked while the hardware worker is busy shows "PANIC queued, waiting for the running operation" in the status bar until the switch is done.
- Internal (#19, S7 slice 4b review F5): with `TSMEC_HW_THREADED=1` the bank refusal and the bank-check warning no longer say "Fix it in Ostrich > Banks" (Banks is switched off in that mode); they say to restart without the flag first. The default mode's texts are unchanged.
- Internal (#19, S7 slice 4b review F4): with `TSMEC_HW_THREADED=1` a PANIC or A/B whose bank re-check cannot be prepared (an exception while building the reference) is refused with the usual message when the bank is flagged bad, as in the default mode, instead of raising and sending nothing.
- Internal (#19, S7 slice 4b review F3): with `TSMEC_HW_THREADED=1` a PANIC (or an A/B onto bank B) asked after a bind but before its bank check has answered no longer switches the car onto a bank nobody has looked at: while there is no verdict the switch carries the check, the worker reads the bank first and refuses a blank or wrong one with the usual text.
- Internal (#19, S7 slice 4b review F2): with `TSMEC_HW_THREADED=1` a PANIC that did not happen is never silent: dropped by a disconnect or a reconnect, refused or failed for a connection the window had already dropped, or switched on a connection that was closed before the answer arrived, it adds an event-log alarm and a status line saying so and why, and the watchdog's also gets one critical box per connection.
- Internal (#19, S7 slice 4b review F1): a PANIC can no longer be dropped from the hardware queue by a later switch: `SetEmulationBank` carries `panic`, a switch that is not a PANIC queues behind a queued PANIC (a Back to the working bank asked for after a PANIC runs after it, in order) instead of replacing it, and a PANIC still drops the A/B or Back to the working bank queued before it. Only with `TSMEC_HW_THREADED=1`.
- Internal (#19, S7 slice 4b): docs only: design section 8.11 lists what slice 4b wires with the flag on (which actions run on the worker and which stay refused), how the bank switches and the trace are guarded, and the limitations that remain; 8.6 and 8.10 point to it.
- Internal (#19, S7 slice 4b): tests for each guard of the threaded trace and bank switches, found by mutation: the A/B precondition on the worker, the answers and failures of a switch for another link, the reason the worker found, and a spy test that the flag-off window never enters a threaded path.
- Internal (#19, S7 slice 4b): with `TSMEC_HW_THREADED=1` the trace, PANIC (F12, the toolbar button and the watchdog), Back to the working bank and A/B (F9) run on the hardware worker: a bank switch is first in the queue (it waits for the op in flight, never for queued work), the safe bank is re-checked on the worker in the same command, the bank check after a bind runs on the worker, and the trace polls are coalesced; the loud warning now names only what is still unavailable (Banks, Copy to bank B, Compare, BIN read/write, One ROM). Default off; flag off is unchanged.
- Internal (#19, S7 slice 4b): `SetEmulationBank` can carry a `BankCheck`: the hardware worker re-reads the target bank and refuses the switch (a non-fatal `BankRefused`, nothing sent) unless the car could run it, in the same command as the switch, so nothing can run between the check and the switch. Nothing in the default window uses it yet.
- Internal (#19, S7 slice 4a): docs only: the `hw` docstrings and the design document no longer say the threaded worker is wired to nothing; design section 8.10 now lists what slice 4a wires, the disabled actions, the known limitations of `TSMEC_HW_THREADED=1` and the exit codes.
- Internal (#19, S7 slice 4a): a test for each stale-result guard of the threaded window (connect, bind, push, failure, link_lost), for the refusal of every switched-off action, for the quiet-connect fallback and the pending-connect counter, and for the window never reading `hw.connected`/`hw.info()` while threaded; each fails when its guard is removed. Tests only.
- Internal (#19, S7 slice 4a): with `TSMEC_HW_THREADED=1` closing the window clears the pending-connect state it can no longer hear about (cosmetic: the window is going away).
- Internal (#19, S7 slice 4a): with `TSMEC_HW_THREADED=1` the command palette still lists the Ostrich actions that are switched off, and running one now says in the status bar that it is not available yet instead of doing nothing.
- Internal (#19, S7 slice 4a): the flag-off test now patches `ThreadedExecutor` before the window is built (and checks that only `TSMEC_HW_THREADED=1` builds it), and the source-scan test bans `ThreadedExecutor`, `TSMEC_HW` and the other worker names outside `hw/` again; `app/main.py` is exempt only from the three names slice 4a needs. Tests only.
- Internal (#19, S7 slice 4a): `onerom_connect` and `onerom_commit` have their docstrings back (the threaded guard sat above them); a test fails on any method whose docstring is shadowed by a statement.
- Internal (#19, S7 slice 4a): with `TSMEC_HW_THREADED=1` the 5 s port scan no longer probes ports while the pick-port scan (`Connect on another port...`, or a failed auto-connect falling back to the list) runs on the worker.
- Internal (#19, S7 slice 4a): with `TSMEC_HW_THREADED=1` closing the window always joins the worker thread, even when `closeEvent` fails early, and an atexit hook joins it when the window is never closed (`QApplication.quit()`, `deleteLater()`, a script that just ends), which used to abort the process (exit 134). Tests, including the exit codes of five child-process scripts.
- Internal (#19, S7 slice 4a): with `TSMEC_HW_THREADED=1` PANIC and the bank switches are unavailable (slice 4b), so the window now shows a permanent status-bar warning while a device is connected and a critical box, once per connection, when the watchdog asks for a PANIC it cannot do; design section 8.10 says why the flag stays experimental.
- Internal (#19, S7 slice 4a): a cable pull mid push on the threaded path (`TSMEC_HW_THREADED=1`) shows one error box, not two: the window disconnects before the modal box opens, and the worker's `link_lost` relay is matched to the current session.
- Internal (#19, S7 slice 4a): the threaded GUI tests no longer race the worker (they wait on the fake port's constructor, release every held port in the fixture finaliser and wait for the stale results they assert on); a contention run that aborted 15 of 200 times now passes 200 of 200. Tests only.
- Internal (#19, S7 slice 4a): optional `TSMEC_HW_THREADED=1` routes connect, disconnect, bind and live pushes through the QThread worker; the default remains inline, with stale-result guards and live-push coalescing.
- Internal (#18, P2): synthetic twins for 10 round-15 tests (locks, ramp and weighted nudge, throttle-band hits, partial restore, editor rounding, live-point keys, correction view, log hits, WOT trigger) in `test_synth_round15.py`. Skip budget 195 (Linux) / 198 (Windows).
- Internal (#18, P2): synthetic twins for 7 GUI smoke tests (open and flag, edit and undo, fuel dialog, fix button / setup / theme, overlays and cell tools, change tracking and pinning, palette / cell maths / drag / history panel) in `test_synth_app.py` and the new `test_synth_app_tools.py`. Skip budget 205 (Linux) / 208 (Windows).
- Internal (#18, P2): synthetic twins for the watchdog limits and tune snapshots, display units (pressure nature, step and snap), timing lookup, model code and revision/group notes (`test_synth_features.py`, `test_synth_units.py`, `test_synth_meta.py`). Skip budget 212 (Linux) / 215 (Windows).
- Internal (#18, P2): synthetic twins for the Tools-menu dialogs (MAP sensor, injectors, revision notes) and the tune-scaling review fixes (slope conventions incl. signed/truncating, shown-unit maths, firmware axis corrections, locks); `synth.byte_curve` can write signed or truncated slopes. Skip budget 224 (Linux) / 227 (Windows).
- Internal (#18, P2): synthetic twins for 19 more tests: cal parser/edit/slopes, MAP and injector conversion, table tools (new: cell maths, copy tables between tunes, refuse incompatible copies) and fuel retargeting/log suggestions (new `test_synth_fuel.py`). Skip budget 243 (Linux) / 246 (Windows).
- Internal (#18, P2): 15 `test_cli.py` tests have synth twins in `test_synth_cli.py` and are deselected without fixtures; the PTTIME/ramp part of the show test is split into its own fixture-only test. Skip budget 262 (Linux) / 265 (Windows).
- Internal (#18, P2): new `synth_twin` test marker. A fixture-backed test that has a twin on the synthetic tune is deselected (not skipped) when the private fixtures are missing, and both run when they are present; a guard test checks every named twin exists and needs no fixture. The 14 rules and one-click-fix tests in `test_rules.py` are the first; the CI skip budget drops to 276 (Linux) / 279 (Windows) from 290 / 293.
- Internal (#38): `tests/test_ci_skip_guard.py` now runs the repo conftest over a test that reads a missing private fixture (pytester) and asserts it is reported failed, not skipped; it replaces a test that only checked old helper names were gone. Fails against a conftest that turns `FileNotFoundError` into a skip.
- Packaging (#38): `packaging/tsmec.spec` writes `THIRD_PARTY_LICENSES.txt` into a `licenses` folder beside PyInstaller's work folder instead of the repo's `build/`; with the default workpath that is still `build/licenses`, so the installer and the AppImage/Flatpak scripts are unchanged, and a `--workpath` build no longer leaves an untracked `build/` in the repo.
- CI (#38): `ci.yml` runs on `push` to main and on `pull_request` only, so a pull request branch is no longer built and tested twice. A branch pushed without a pull request is not tested by CI. Not run on GitHub here (checked with actionlint and the YAML tests).
- Windows CLI (#38): `packaging/launch.py` runs the CLI for any exe name that starts with `pentatune-cli`, so a renamed download such as `pentatune-cli (1).exe` no longer opens the GUI. `pentatune.exe` is unchanged. Not run on Windows.
- CLI (#38): a missing, unreadable or unwritable file ends with one line on stderr (`pentatune: error: <path>: <reason>`) and exit status 2 instead of a traceback; exit 1 stays for findings and failed operations. `--help` and `docs/development.md` list the codes.
- Smaller Windows bundle (#37): `packaging/bundle_trim.py` also drops `opengl32sw.dll` (Mesa software OpenGL, 20,639,544 bytes; PyInstaller's PySide6 hook collects it unconditionally). Checked against the real main CI artifact (run 39873767649, PySide6 6.12.0): the unpacked Windows bundle is 103,994,574 bytes in 111 files and the artifact zip 43,647,285 bytes; without the DLL about 83.4 MB unpacked and about 35.7 MB zipped (estimated, deflate 6, not yet measured on a runner). Nothing in `src` creates an OpenGL context (a test pins it) and the new `ci.yml` GUI start step is what proves the Windows start; if that step fails after this commit, revert it. `d3dcompiler_47.dll` is not in the PySide6 6.12 wheel, so there is nothing to drop. The earlier trim patterns all matched on the Windows wheel except those for Linux-only plugins; the Linux CI bundle has one ICU (73), not two (the `libicudata.so.73` copies under `_internal/` and `_internal/PySide6/Qt/lib/` in the downloaded artifact are the same 32,035,888 bytes, probably a PyInstaller symlink pair that the artifact zip stores twice; not checked on a runner).
- CI (#37): `ci.yml` starts the built `pentatune.exe` on the Windows runner for 8 s without `QT_QPA_PLATFORM`, so the real `qwindows` plugin loads (the offscreen smoke tests never load it). Until now no CI step started the Windows GUI at all. Not run on a Windows runner here.
- Internal (#33): tests for what the S7 slice 1 and 2 mutation runs left uncovered, with no source change: the One ROM skipping the R/W bank select, the re-detect after a One ROM commit (`FakeTool(restarts=True)` models the board restarting), the bank check's reference build, fault line and kept verdict, the fault and disconnect log entries with the sleep-blocker release, `_trace_failed` stopping the poll timer, pushes of different sessions not merging, and `ThreadedExecutor.wait` / `shutdown` with a gone worker and a nested loop. Each fails against the mutant it targets.
- Internal (#32): `proc.run_tool` with a plain `threading.Event` now terminates the child before the kill escalation, and its timeout exception carries the captured output again; tests pin the cancel-path `Popen` arguments (`CREATE_NO_WINDOW`, `errors="replace"`), the reap after Ctrl-C and the port close after a cancelled connect. One ROM behaviour is unchanged.
- Internal (#32): S7 cancel-path gaps closed in the drivers and the session: a cancel during the read-back check of a finished ROM write is reported as may-be-mixed ("written, not verified"); a cancelled bank operation says the R/W bank was not put back; an abort that lands before the driver's op scope is latched instead of lost; `OneRom.abort()` returns False while a flash commit runs, even inside an `op()`. Decisions in `docs/design/s7-hardware-worker.md` section 8.8. The synchronous path is unchanged; simulators only, no hardware or Windows run.
- Internal (#19, S7 slice 1): the window reaches the Ostrich and One ROM only through a new `HardwareService` (`tsmec/hw/`), which for now runs each command on the calling thread, so behaviour is unchanged; `LiveSync` is split into pure functions of the cal bytes and an I/O half. Groundwork for moving hardware I/O off the GUI thread. Tested with simulators only, not on hardware or Windows.
- Internal (#19, S7 slice 3): Ostrich and One ROM driver cancellation seams, cancellable `run_tool` for non-flash One ROM commands, and worker abort wiring; the synchronous path remains unchanged. Tested with simulators, `loop://`, and child processes only.
- Internal (#19, S7 slice 2): a `CommandQueue` (priority classes, coalescing of queued live pushes, session and bind-generation staleness, cap) and a `HardwareWorker` QThread that owns the device session, with a `ThreadedExecutor` for `HardwareService`; not wired into the window, which still runs hardware commands inline. Tested with fake ports and a fake `onerom` runner only, not on hardware or Windows.
- Smaller bundle (#21): `packaging/tsmec.spec` filters `a.binaries` and `a.datas` through `packaging/bundle_trim.py`,
  which drops what the app can never load: the Qt6 Quick, Qml, Pdf, VirtualKeyboard and Network libraries (and the
  PySide6 QtNetwork module), the eglfs, linuxfb, vnc, minimalegl and vkkhrdisplay platform plugins (with the eglfs
  device integrations and the evdev `generic` input plugins), the `tls` and `networkinformation` plugins, the qpdf
  image plugin, the virtual keyboard input context and Qt's own `.qm` translations. xcb, wayland, offscreen, minimal,
  windows and cocoa, the platform themes, the other image and icon plugins and Qt6OpenGL (the wayland EGL plugins
  link it) stay. Same Linux build on the dev box (PySide6 6.12, Python 3.13): 256,539,657 bytes with the original
  spec (244.7 MiB), 259,395,345 with `pentatune-cli` added (#15), 224,326,035 trimmed (213.9 MiB), so the trim saves
  35,069,310 bytes (33.4 MiB); zipped (deflate 6) 145.3 MB to 121.6 MB. The unpacked CI Ubuntu size was not measured
  (the CI artifacts are zips: the latest main Linux artifact is 125,863,227 bytes). The trimmed Linux bundle starts
  under xcb (Xvfb) and offscreen and the CLI runs; Windows was not built or run here.

### Added
- Initial import of Pentatune: the Python/PySide6 tuning suite for T-SMEC
  (Dodge SMEC). Calibration parser and editor with lossless save-back,
  MAP-sensor and injector conversion, fuel/boost/knock auto-tune, the Ostrich
  2.0 and One ROM drivers, the SCI hi-speed logger, a routine-level 68HC11
  firmware emulator, safety checks with one-click fixes, a build pipeline
  with a built-in 68HC11 assembler, the desktop app, and the `tsmec`/
  `pentatune` CLI.
- Windows console CLI (#15): the PyInstaller folder now holds a second executable, `pentatune-cli` (console
  subsystem, same Analysis and libraries), next to the windowed `pentatune.exe`. `pentatune-cli check tune.mpt`
  and `--help` print in a terminal, from the portable zip and the installed copy; `pentatune.exe` stays the GUI and
  the only target of shortcuts. The frozen entry (`packaging/launch.py`) tells them apart by executable name.
  The release smoke tests now assert the usage text (and a `check` report on a synthetic tune), not just an exit
  code, and `ci.yml` checks the console exe on Linux and Windows. The installer does not edit PATH.
- Honest skips (#18, P3): `tests/conftest.py` no longer rewrites a `FileNotFoundError` that names a private fixture
  into a skip, which could hide a real failure. Fixture-backed tests now declare it with
  `@pytest.mark.needs_fixtures(...)` (or `skip_without_fixtures()` in a fixture or at module level). The 42
  tests (and two whole modules) that depended on the rewrite are marked. With `CI=true` the run fails when more than `CI_SKIP_BUDGET`
  (290: 288 with ASxxxx installed plus 2 that skip without it, as on the CI runners; 293 on Windows, which also skips the POSIX-only fsync test and two process-kill tests) tests skip; `TSMEC_SKIP_BUDGET` overrides it for one run.
- Tests (#18, P2): `tests/synth.py` builds a small valid `.mpt` in code (invented numbers; only the `;mp` tag
  grammar of `cal/parser.py` is mirrored) and a `synth_mpt` fixture (CRLF and LF variants), so these run in CI
  without the private fixtures: parser round-trip, edit/undo, curve slopes and the safety rules and their fixes
  (`tests/test_synth_cal.py`, `tests/test_synth_rules.py`); the MAP sensor and injector conversions
  (`tests/test_synth_convert.py`); the calibration subcommands of the CLI: `check`, `show`, `set`, `info`, `diff`,
  `history`, `mapsensor`, `injectors`, `fuel`, `tuningmode` (`tests/test_synth_cli.py`); a GUI smoke test that
  loads, flags, opens every kind of editor, edits, undoes, saves and runs the fuel dialog
  (`tests/test_synth_app.py`); and the table tools (`tests/test_synth_tabletools.py`). The fixture-backed
  versions stay as the extra check. Not yet ported: `test_cal_review`, `test_firmware_features`, `test_dialogs`,
  `test_viewedit`, `test_parity` and the rest of `test_app_smoke`.
- Contributor files (#22): `CONTRIBUTING.md` (setup, the three commands, what a green run with skips
  does and does not mean, the no-private-fixtures rule), a pull request checklist, one issue template
  that starts at `needs-triage`, and an advisory `.editorconfig`. Docs only.
- Release safety (#17): the version is written once, in `src/tsmec/__init__.py` (pyproject.toml reads it).
  The release workflow's `version` job now also requires the AppStream metainfo `<release>` and a
  `## [VERSION]` CHANGELOG heading to match, a `check` job runs `scripts/check_all.py` before the release job,
  the release job fails if any of the five assets is missing or empty, and the draft release's notes are the
  CHANGELOG section for the version (`scripts/release_check.py`). A test compares `__version__`, pyproject and the
  metainfo with no network.
- Licences ship (#17): `LICENSE`, `NOTICE` and a generated `THIRD_PARTY_LICENSES.txt`
  (`scripts/gen_third_party_licenses.py`: installed PySide6/Qt, pyserial, PyYAML, PyInstaller and Python licence
  metadata with links to the upstream texts) are bundled by the PyInstaller spec and installed by the Inno
  installer, the AppImage and the Flatpak. Not legal advice; how much more to ship is the owner's call.
- Lint (#17): `[tool.ruff]` with only F, E9, B006 and B008 (no formatting), `ruff` in the `[dev]` extra, a `ruff`
  gate first in `scripts/check_all.py` (SKIPPED with a reason when ruff is not installed) and a lint step in
  `ci.yml`. The existing findings are fixed (unused imports and locals, a `Car()` default argument in
  `analysis/dyno.py`); the code base was not reformatted.
- Release packaging: pushing a `v*` tag builds a Windows installer and portable zip, a Linux
  AppImage and a Flatpak bundle in GitHub Actions and attaches them to a draft release
  (`.github/workflows/release.yml`; see "Cutting a release" in docs/development.md).
- `scripts/check_all.py`: one command runs the test suite, lint baseline, scenario
  budgets, coverage ratchet and golden rebuild with a PASS/FAIL/SKIPPED line each.
  CI now runs it; gates that need private files skip visibly there.
- ASxxxx V5.50 (`as6811`, `aslink`) provisioned as an independent assembler
  cross-check (see the ASxxxx section of docs/development.md); the two tests gated on it
  now run instead of skipping.
- Differential-execution harness and mutation self-test
  (`src/tsmec/emu/diffharness.py`): lockstep-compares an original vs a
  mutated firmware image per instruction, reports the first divergence by
  address/routine/cycle, with a tolerated-difference exclusion list.
- Local markdown issue tracker (`.scratch/<feature>/spec.md` + numbered
  ticket files) and the agent-skills config that reads it: issue-tracker
  format, triage label strings, and domain-doc layout (`docs/agents/`).
- Bench runbook and capture importer: turns a hardware session into
  replayable fixtures, with a strict importer, redaction, 6 synthetic
  fixtures, and 32 tests (`docs/bench-runbook.md`, `docs/bench-fixtures.md`).
- Coverage ratchet and baseline (`scripts/check_coverage.py`): per-module
  floors with a tolerance, provenance (date, package versions), and a gate
  that fails the build on a real drop rather than noise.
- 68HC11 hardware model: timer, OC1-5, IC1-3, A/D, SCI, PIA, switch, COP, and
  interrupt stacking, running 10,000 real main loops clean over 110 simulated
  seconds.
- Scenario runner: ten named driving scenarios from reset, with CSV traces,
  summaries, and loop-time / stack budget gates.
- Reference-model grids: ~14,584 firmware-vs-model comparisons across spark,
  fuel pulsewidth, pump shot, boost target, and wastegate duty, zero
  mismatches.
- Shared-state lint for interrupt races: a 238-finding static baseline and
  the I-mask rule (including OC1 self-re-enable) it's checked against.
- Golden byte-identity check: five calibrations rebuild byte-for-byte from
  source, gated on the two known checksum-fixup bytes only.
- 68HC11 interpreter completed: H/I flags, full cycle table, hooks, and an
  opcode-by-opcode test suite (51 opcodes verified against the Motorola
  manuals).
- Tests for the CLI, dialogs, log sources, and the `ui15` module (closing the
  thinnest-coverage gaps found by the baseline).

### Changed
- CI speed, cost and safety (#18, P7): `ci.yml` and `release.yml` use the current action majors (checkout 7,
  setup-python 7, upload-artifact 7, download-artifact 8, cache 6; the old ones ran on the deprecated Node 20),
  cache pip through `setup-python`, and the Flatpak job caches `~/.local/share/flatpak` (the Flathub builder and
  KDE 6.10 runtime and SDK). `ci.yml` has `permissions: contents: read`, a concurrency group that cancels a
  superseded run on branches and pull requests (never on main), and uploads the ~245 MB `dist/pentatune` artifact
  only from main, with `retention-days: 3`. Not run on a runner yet; see the pull request for the first-run result.
- Pinned, bounded dependencies (#18, P6): runtime dependencies and extras now have upper bounds (`PySide6>=6.6,<7`,
  `pyserial<4`, `PyYAML<7`, `pytest<10`, `coverage<8`); PyInstaller moved from the `dev` extra to a new `build`
  extra. `packaging/requirements-release.txt` pins every package for release builds (generated with
  `uv pip compile pyproject.toml --extra build --universal --python-version 3.12`); the Windows, AppImage and
  Flatpak jobs install it. `.github/dependabot.yml` watches the actions and both pip files (Qt pieces grouped).
  The Inno Setup `choco install` is pinned to 6.7.1. The Flathub builder and KDE 6.10 runtime are not pinned.
- Python floor (#18, P15): `requires-python` is now `>=3.12` (was `>=3.10`). CI and the release builds only ever ran
  3.12, and the suite does not pass on 3.10 (checked with a 3.10.19 venv, PySide6 6.12.0: `tests/test_cli_prog.py`
  fails and two tests skip because `tomllib` is 3.11+), while AGENTS.md records a shutdown abort on 3.11. A test
  now requires the floor to equal the oldest Python `ci.yml` tests.
- Docs no longer hard-code test counts or run times; `docs/development.md` says how to measure them (#17).
- `_assemble_asxxxx` / `_assemble_python` in `build/pipeline.py` are annotated `tuple[bytes, int]`, which is
  what they return (annotation only; #17).
- The command line now calls itself `pentatune` (argparse `prog`, usage lines, docs/features.md examples). `tsmec`
  still works as a second entry point; the Python package, file-format ids and `TSMEC_*` variables keep their names. (#23)
- Settings now live under `Pentatune`/`Pentatune` (Windows registry `HKCU\Software\Pentatune\Pentatune`,
  Linux `~/.config/Pentatune/Pentatune.conf`) instead of `tsmec`/`suite`. Settings move on first run of the
  new version: if the new store is empty, the old keys are copied once. The old store is never modified or
  deleted. `TSMEC_SETTINGS` still points the app at an .ini file and skips the copy. (#24)

### Fixed
- Test flake (#18, P14): the wideband reader test waited for its thread with a 10 ms sleep poll; it now waits on a
  threading.Event set by the fake port, so it no longer depends on the wall clock.
- A failed automatic restore point (File > History snapshot) is no longer silent: the status bar and event
  log say none was taken and why, and "Before auto tune" and "Before taking tables from the Ostrich" ask
  whether to continue without one. The remaining bare `except Exception: pass` handlers now say why
  swallowing is correct. (#25)
- ASxxxx build (#29): `aslink` exits 2 on a run that only printed `?ASlink-Warning-` lines (measured, V5.50)
  while still writing the S19; that no longer fails the build. Failure is judged by `?AS...-Error` lines,
  and a nonzero exit only counts with no warning to explain it. An undeletable stale output is a clear
  BuildError, and stale `smec.map`, `smec.sym` and `link.log` are cleared too.
  An `Undefined` link warning (the image would carry a jump to $0000) still fails the build, and a failed
  R/W-bank restore after an Ostrich bank operation is now logged.
- Review leftovers (#31): a live push that fails before any chunk is ACKed no longer says "stopped partway",
  and an ACKed chunk that fails its read-back now does; `atomic_write` fsyncs the folder and sweeps stale
  temp files; typed and pasted numbers reject underscores (`1_0`); a history index with non-dict entries is
  moved aside as corrupt; swallowed close errors in the SMEC link are logged at debug.
- Protect the user's tune (issue #16). Open BIN no longer points Save at the template or any existing
  file (a BIN and tune that share a name now give `<name>-from-bin.mpt`). A save keeps a History copy of
  the file it replaces when that differs from the newest snapshot. Save returns whether it worked: a cancelled review or
  a failed write (full disk, read-only folder) is reported, keeps the edits open, and no longer lets
  close, open or Build carry on as if saved. A file with no `;mp` tables (random bytes, text, empty)
  is refused with a pointer to Open BIN, and is no longer remembered as the last tune. Pasted or typed
  `1,5` is 1.5 (it was 15), ambiguous input such as `1,234` and `inf`/`nan` is refused with a message.
  Tunes, History snapshots and index, known-good, locks, notes and the other side files are written
  through one `atomic_write` helper (temp file, fsync, replace), so a crash leaves the old file whole;
  a corrupt History index is moved to `index.json.bad` instead of being dropped.
- Hardware paths (ticket 04, simulator-tested only): a failed full ROM write (write, bank write or
  bank copy) now retries the bad 4K block once, then says the Ostrich holds a mix of old and new bytes
  and the full BIN must be rewritten before key-on; an unplugged cable no longer leaves the serial
  port open or hides the original error, and the Ostrich port has a write timeout; the ASxxxx build
  deletes stale `smec.rel/.s19/.lst` first and fails on a tool error or a missing or older S19, so a
  failed link cannot ship the previous image; external tools run through one helper (no console
  flash on Windows, UTF-8 output with replacement); a live push that dies partway through a long run
  reports the bad-checksum warning.
- Inverted S-record checksum check in `src/tsmec/build/s19.py`: it required
  the checksum-inclusive sum to be `0x00` instead of the correct one's-
  complement `0xFF`, rejecting every genuinely correct ASxxxx-built S-record.
- Snapshot filename collision and ordering in tune history: two saves in the
  same millisecond could duplicate or lose a snapshot. Fixed with a collision
  suffix, an explicit sequence tie-break, and index/file reconciliation.
- S-record length and checksum validation.
- pytest's temp directory now lives under `~/.cache/pentatune/pytest/`
  instead of `/tmp` (a root-owned, mid-run-deleted `/tmp` broke 341 tests);
  added a `--full` switch (and `TSMEC_FULL`) for the one slow hardware-model
  test so a normal run skips it.
- One `QApplication` held for the whole test session instead of one per GUI
  test file, fixing the PySide6/shiboken exit-hook double-destroy abort
  (previously exit 134/135 after the test summary, with no failing test).
- Decel fuel cut and the key-off `Stop_Routine` made reachable in the
  scenario runner; fixed the interrupt-race lint's interpreter guard.
