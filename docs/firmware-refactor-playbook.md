# T-SMEC v19 firmware refactor playbook

For a team of coding agents working locally, with Claude reviewing at the gates. Written 2026-10-09.

**Goal:** make the T-SMEC v19 firmware easier to understand, leaner on RAM and CPU, and ready for new features, without ever changing engine behaviour by accident.

**Non-goals:** a rewrite, a new language (see "Why assembly" at the end), or changing any tune values.

---

## 0. Ground rules (read these first, they override everything below)

1. **Never flash anything.** No Ostrich writes, no BIN burns, no serial commands to the car. Only Warlock flashes, after a Claude review.
2. **Never edit the car's tune files** (`Current Tunes/*.mpt`, `*.tpl`, `*.bin`) or anything under `_reference/`. Copy them into the work tree if you need them.
3. **Every change carries proof.** A change is "identical" (byte-for-byte proof), "equivalent" (the differential test proves the same outputs), or "intended" (a written spec plus tests of the new behaviour). There is no fourth kind.
4. **One phase at a time.** A phase starts only after the previous one passes its gate review.
5. **Small changes.** One subsystem or one idea per branch. If a diff can't be reviewed in one sitting, split it.
6. **When unsure, stop and write it down.** Put open questions in `QUESTIONS.md` with the file:line and what you'd need to know. Don't guess on interrupt code, timing, or anything that drives an output.
7. **Firmware facts beat documentation.** The MP Tuner labels, the community wiki and old FAQs are wrong in several known places (section 9). The ASM is the truth.

---

## 1. Inputs and tools

| What | Where |
|---|---|
| Car firmware source (frozen reference) | `Current Tunes/T-SMEC_v19.asm` (identical to `_reference/T-SMEC_v19.asm` apart from the `CalDataFile` path) |
| Car calibration | `Current Tunes/T-SMEC_25_ATX_A285_Stock_AFR_Fan_TABLE_TYPE_MOPD_SRT4inj_highboost_3bar_tpu.mpt` |
| Stock calibrations + BINs | `_reference/T-SMEC_{22,25}_{ATX,MTX}_S-II.{mpt,bin}` |
| Earlier patched firmware (protection, peak recorder, rotational idle) | `Claude_Opus_Optimized_TSMEC/Rotational_Idle/T-SMEC_v19_protect.asm` + its `T-SMEC_v19_FEATURES.md` (developer reference section is required reading) |
| Tuning suite (Python): assembler, interpreter, analysers | `tsmec-suite/` (`pip install -e .[dev]`, then `pytest`) |
| Python 68HC11 assembler | `tsmec-suite/src/tsmec/build/asm6811.py`, `assemble(asm, cal) -> Result(image, symbols, listing, used)` |
| Interpreter | `tsmec-suite/src/tsmec/emu/hc11mini.py` (subroutine level, no interrupts or timers yet; raises on unknown opcodes) |
| Decoder, feature footprint | `emu/decode.py`, `emu/footprint.py`, CLI `pentatune footprint`, report `notes/feature-footprint.md` |
| Output router (module system step 2, not flashed) | `build/router.py`, `tests/test_router.py` |
| Module system design | Claude Doc: https://claude.ai/code/artifact/4ca8e437-e8fa-4ae7-b5d7-09858a3fe8cb |
| Earlier findings | `notes/firmware-enhancements.md` (RAM map, CPU estimates, dead code, feature ideas) |

### Golden set (checked 2026-10-09)

The unchanged v19 source plus each calibration rebuilds its BIN byte for byte with `asm6811`. The only exceptions are the checksum bytes (0x800C CHKFIX and 0xFF50, the MP Tuner fix byte), which are set after assembly:

| Calibration | Differences vs its BIN |
|---|---|
| `_reference` 22 ATX, 22 MTX, 25 ATX, 25 MTX | 0x800C, 0xFF50 only |
| Car highboost 3-bar | 0xFF50 only |

These five are the golden set. Every "identical" change has to reproduce all five images exactly (ignoring those two checksum bytes).

### Build path (decided by Warlock, 2026-10-09)

**The tuning suite builds the firmware** (`pentatune build`, using `asm6811`). MP Tuner no longer assembles it. That means:

- Source may use `.macro/.endm` (ASxxxx syntax) once task P1-T0 adds them to `asm6811`. Other assembler features beyond the stock source's directive set need the same treatment: implemented in `asm6811`, unit-tested, and documented.
- The calibration files keep their MP Tuner `;mp...` tags and layout, so MP Tuner (and the suite) can still open and edit tunes. Don't break the `.mpt`/`.tpl` format.
- The `.define CalDataFile` line stays; the suite passes the calibration path when building.
- Builds that ship to the car always go through `pentatune build` (checksum fix, safety rules, build record).

---

## 2. Work layout

- Create a git repo `tsmec-firmware/` with `original/` (frozen copies of the reference sources and the golden set; read-only by convention), `src/` (the working firmware), `tests/`, `docs/`, `tools/`.
- One branch per task, named `p<phase>/<task-id>-<short-name>`.
- **One integrator agent** merges, re-runs the full gate, and owns `src/main.asm` (the top file with the include order). Other agents only change the files their task names.
- Every task ends with a short `HANDOFF.md` entry: what changed, which proof (identical, equivalent or intended), test commands and results, open questions.

---

## 3. Phase plan

### Phase 1: identical refactor (documentation and structure)

**Rule: all five golden images stay byte-identical.** The build must prove it on every commit.

Tasks:
- **P1-T0 Macros in `asm6811`.** Add `.macro name args` / `.endm` (ASxxxx syntax: positional arguments, local labels per expansion) with tests in `tsmec-suite/tests/test_asm6811.py`. The listing must show expanded lines with their addresses, so the decoder and footprint tools keep working. Keep the existing tests green.
- **P1-T1 Golden check tool.** `tools/golden.py` assembles `src/` with each golden calibration, compares with `original/` images (masking 0x800C and 0xFF50), prints differences by address and nearest label, and exits non-zero on any difference. Wire it into `pytest`. *Everything else depends on this.*
- **P1-T2 Split into subsystem files** with `.include`, in the original order: equates/RAM, hardware registers, interrupts (OC1 housekeeping, distributor, dwell, wastegate, speedometer, PIA), main loop, fuel, spark, knock, idle (AIS), boost/wastegate, O2/adaptive, faults, scan tool (DRB), cruise, EGR, purge, fan, A/C, PTU, launch/staging, tables, vectors. Order must not change, or bytes move.
- **P1-T3 Rename labels.** 788 numbered labels (`L1234:`, `R1234:`, `LD7DB:`) become descriptive names. Prefix them with the routine, e.g. `WGDC_ClampHigh`. Never reuse a name with different case: the assembler is case-insensitive, and v19 relies on that. Rename symbol by symbol across all files with a script, then run the golden check.
- **P1-T4 Routine headers.** Each named routine gets a header: purpose; inputs (RAM, tables, I/O); outputs; called from; runs in main loop, interrupt or both; cycle cost if known; stack use; known bugs. Use the template in section 5.
- **P1-T5 RAM map.** `docs/ram-map.md`, generated by a tool from the equates and the decoder: address, name, size, owner, readers, writers, context (main or interrupt), battery-backed (0x02–0x2E), logger tag. Start from the 2026-10-09 RAM analysis in `notes/firmware-enhancements.md`.
- **P1-T6 Fix misleading comments.** Comments contradicted by the code, for example "Suppress EMR" on `opt_StageLim`, or `cfg_CTS -10000000-` where the bit is really 0x10. Comment-only changes are byte-identical.
- **P1-T6b Structured-assembly macros.** Replace repeated patterns with macros only where the expansion is byte-identical: table lookups (`LOOKUP4 table, input`), option-bit tests (`IFOPT OPTN2, opt_T2BC, label`), fault throws (`FAULT index, count`), sei/cli critical sections (`CRITICAL_BEGIN/END`). Golden check proves it. Write `docs/macros.md`.
- **P1-T7 Subsystem guides** in `docs/` (one page each: what it does, data flow, tables, RAM, timing). Include the known traps from section 9.

**Gate 1 (Claude review):** golden check green on all five; diff stats; three random routines spot-checked against the original listing; the RAM map compared with the decoder.

### Phase 2: build switches (module system)

**Rule: with every switch at its default, all five golden images stay byte-identical.**

Follow the module-system design (Claude Doc linked in section 1). Steps 1 and 2 (footprint analyser, output router) exist.
- **P2-T1** `.if` switches per optional feature: `MOD_CRUISE`, `MOD_EGR`, `MOD_T2WG`, `MOD_PURGE`, `MOD_NO2`, `MOD_ANTILAG`. Cruise caveat: its code also maintains `VehicleSpeed` and a speedometer fault. That part moves into core before the rest can be switched off (see `notes/feature-footprint.md`).
- **P2-T2** RAM pool. Bytes freed by a switched-off module are given names in a pool file, so a new feature can claim them only when built with the matching switch off. An assembler-time check (`.if` + `.msg` error) refuses a build where a module and the feature borrowing its RAM are both on.
- **P2-T3** For each switch combination, build, then run the interpreter on all remaining main-loop routines with representative inputs. Results must equal the default build for every routine that doesn't belong to the removed module.
- **P2-T4** Mask the fault codes of removed hardware (EGR, cruise) in the build profile, so they can't light the CEL.

**Gate 2:** golden green at defaults; per-profile interpreter equality report; RAM pool table.

### Phase 3: test harness (the big investment)

Nothing that changes bytes in core code is allowed until this exists.

- **P3-T1 Interpreter completeness.** Every 68HC11 opcode used by the firmware is implemented in `hc11mini.py`, with exact flags and **cycle counts** from the Motorola reference manual. Write one unit test per opcode and addressing mode. Use `emu/decode.py` to list the opcodes in use.
- **P3-T2 Hardware model.** Free-running timer (4 µs/tick, E = 2 MHz), output compares (OC1–OC5) and input captures (IC1–IC3) with flags and interrupt masks, A/D (8 channels, scan modes used in the main loop), SCI (logger and DRB), PIA ports (0x4000, 0x5000), switch port (0x6000), COP. Interrupt dispatch by vector with correct stacking (9 bytes) and the I bit; the OC1 handler re-enables interrupts (`cli`), so nesting must work.
- **P3-T3 Engine stimulus.** Generate distributor edges for a given rpm (sync pulse included) and speedometer pulses for a given speed. Feed MAP, TPS, coolant, battery, O2/wideband from scripted waveforms.
- **P3-T4 Scenario runner.** Run the complete firmware from reset: key-on, cranking, idle, a rev, part throttle, full-boost pull, overboost, lift, decel fuel cut, key-off. Record injector pulse widths and timing, spark advance and dwell per event, wastegate duty, outputs, fault codes, and main-loop time. Store traces as CSV.
- **P3-T5 Differential testing.** Run the original and the candidate on the same scenarios and on randomised states (property-based, seeded) for each routine. Report the first divergence with address, routine, cycle and RAM diff. Equal outputs required, except for differences listed in an "intended" spec.
- **P3-T6 Budgets.** Per scenario: worst main-loop time against the 10.75 ms budget, worst stack depth against the 38 bytes at 0xDA–0xFF (fail at 34), ROM layout map. Fail the build when a budget is exceeded.
- **P3-T7 Validate the model.** Compare scenario traces with Warlock's real logs (SCI logger CSVs) for rpm, MAP, PW and spark at matching inputs. Flag the hardware model as unvalidated until this is done.

- **P3-T8 Shared-state checker.** A static lint (built on `emu/decode.py`) that flags main-loop code reading a 16-bit value an interrupt writes, or read-modify-writing a byte an interrupt also writes, without `sei`/`cli` around it. It also flags `clr`/stores to shared flag bytes. Run it on the original first and record existing hits as a baseline, so only new ones fail.
- **P3-T9 Reference models.** For fuel pulse width, spark advance, boost target and wastegate duty, keep a Python model (the suite has `cal/timing.py` and `cal/fuel.py` already) and check the firmware against it over a grid of inputs, as `spark_check` does today.

**Gate 3:** original firmware runs every scenario without an interpreter error; budgets reported; differential test catches a deliberately planted bug (mutation test: change one branch, the harness must fail).

### Phase 4: equivalent refactors (efficiency and RAM)

Each change must pass the differential test as "equivalent", or come with an "intended" spec.
- Reclaim RAM per the pool (about 20 bytes on Warlock's build).
- Speed up the OC1 housekeeping interrupt (24–29% of CPU, estimated) only where traces prove equivalence; leave alternator and idle-motor timing alone unless a spec says otherwise.
- Replace repeated lookup boilerplate with shared routines where it saves bytes without costing cycles in interrupts.
- Remove switched-off modules from the default build only after Warlock picks a profile.

**Gate 4:** differential report for each change; budget comparison before and after.

### Phase 5: new features

One feature per branch, in the order Warlock picks from `notes/firmware-enhancements.md`. Each needs:
1. A spec in `docs/features/<name>.md`: behaviour, inputs, outputs, tables (with MP Tuner tags), RAM claimed from the pool, option bit, failure behaviour, and how it interacts with fuel cut, launch control and protection.
2. Default **off** via an option bit. The build with the bit off must be equivalent to the build without the feature.
3. Routine-level tests (the `test_protect.py` pattern) and scenario tests in the harness.
4. Calibration defaults using the two-step `.ifndef` pattern (section 5), so old tunes still build.
5. A bench and road checklist for Warlock (section 7).

**Gate 5:** Claude reviews spec, code and tests; then Warlock tests on the car.

---

## 4. Proof levels in practice

| Kind | Proof required | Typical changes |
|---|---|---|
| Identical | `tools/golden.py` green on all five | renames, comments, file splits, docs |
| Equivalent | differential test green on all scenarios and randomised states; budgets not worse (or explained) | RAM moves, rewritten routines, module removal |
| Intended | spec + new tests + differential report listing every difference and why | bug fixes, new features |

A bug fix is "intended", even if it's one byte. Known open firmware bugs and quirks are in section 9. Fix them only as separate, specced changes.

---

## 5. Writing code for this firmware

### Routine header template

```
; -----------------------------------------------------------------------------
; Fuel_TransientMAP  (main loop, every 11 ms)
; Purpose : adds or removes fuel while MAP is rising or falling.
; Inputs  : MapValue, Block_MAP (RAM); MAPTRG, POSTRG (cal)
; Outputs : Factor_LeanoutOrEnrichTime_MAP
; Uses    : A, B, X; Temp2-Temp3 (main-loop only)
; Stack   : 2 (one jsr level)
; Cycles  : ~140 worst case (interpreter, scenario "tip-in")
; Notes   : excess over MAPTRG is multiplied, not the whole delta.
; -----------------------------------------------------------------------------
```

### Rules for 68HC11 code here

- RAM is 0x00–0xFF. Use direct mode for RAM (`*Name` with bit ops); calibration bytes are extended mode.
- `bset`, `bclr`, `brset`, `brclr` have no extended mode: they work on RAM or `0,x` only. To test a cal byte, load it and use `bita`/`bitb`.
- Branches reach ±127 bytes; invert the branch around a `jmp` when out of range.
- **Shared state between main loop and interrupts:** a 16-bit value the interrupt writes must be read with `sei`/`cli` around it. A read-modify-write of a byte an interrupt also changes needs `sei`/`cli` as well. Keep the masked section a few instructions long.
- **Temp0–Temp8 (0xBF–0xC7) are shared with interrupts.** `stD *Temp7` writes Temp8 too. New main-loop code uses registers or its own pool bytes, not Temps, unless the routine header proves no interrupt touches them.
- **Never `clr` or store whole shared flag bytes** (`BitFlags_*`, `Turbonator_Flags`, protection flags): change only your own bits with `bset`/`bclr`.
- **0x00–0x01** keep-alive signature; never touch. **0x02–0x2E** battery-backed and checksummed at shutdown. **0x2F–0xFE** zeroed at key-on except where the zeroing loop is changed on purpose. **0xDA–0xFF** stack.
- The interrupt vectors live at 0xFFD6–0xFFFF; the EEPROM hole 0xB600–0xB7FF must stay empty in ROM.
- New code goes in the free ROM regions (0xD4EA–0xFE9F is the largest, about 10 KB). Don't move the calibration at 0x8000.
- Symbols are case-insensitive. Don't create two symbols that differ only in case.
- Output pins go through `PIA1_A_Buffer` and the flag bytes copied in `DRB_UpdatePIA1AndCheckOuputs_MM` (or the router once it lands). Don't write PIA registers directly from features.
- Fault codes: `ldd #0xNNCC` then `jsr ThrowNonCriticalError` (A = fault index, B = calls needed; bit 7 forces). Fault registers hold an index list, not bit fields.

### Calibration entries

Add new entries at the end of the `.mpt`/`.tpl`, before `.msg "Complete."`, with full MP Tuner tags. Boost and MAP entries carry `;mpsubtype 1` and `;mpmapaxis y`. To keep old tunes building, use the two-step default (a plain `.ifndef` around the bytes fails on the second pass):

```
.ifndef MYLIM_MyLimit
MyCalDefaultsNeeded = 1
.endif
.ifdef MyCalDefaultsNeeded
MYLIM_MyLimit:
    .byte 0xFF
.endif
```

### Logger channels

RAM equates carry the MP Scan definition after the address (`;MPScan;Name;byte;...`). Copy a line with matching scaling. The suite reads channels from these tags.

---

## 6. Testing commands

```
cd tsmec-suite && pytest -q                 # suite tests (281+ today)
python tools/golden.py                      # phase 1+: five golden images
python tools/difftest.py --scenarios all    # phase 3+: original vs candidate
python tools/budgets.py                     # phase 3+: loop time, stack, ROM
pentatune footprint <asm> <cal>                 # per-feature code/RAM/table use
```

(`golden.py`, `difftest.py` and `budgets.py` are built in tasks P1-T1, P3-T5 and P3-T6.)

---

## 7. Car testing protocol (Warlock only, after Claude review)

1. Build with `pentatune build`; the checksum check must pass. Keep the build record (SHA of source, tune, BIN).
2. Ostrich: put the candidate in a spare bank; keep the known-good tune in bank 0 and the safe bank. F12 (panic) returns to the safe bank.
3. Key on, engine off: SCI log 30 s. Check no new fault codes, sensor values sane.
4. Idle 2 minutes hot: compare idle rpm, AIS, spark and PW with a log from the known-good build.
5. Light driving, closed loop: compare fuel trims and adaptive cells.
6. Boost only after steps 3–5 match, starting with the low-boost switch, with the protection features on if they're in the build.
7. Any surprise: switch banks back, save the log, write it up for review.

---

## 8. Swarm organisation

- **Roles:** integrator (merges, owns `main.asm`, runs gates); subsystem documenters (phase 1, one per subsystem file); tools agents (golden, RAM map, harness); reviewers (every branch gets a second agent's review before the integrator merges); spec writers (phase 5).
- **Conflict rules:** an agent edits only files its task names. Label renames run as a single scripted pass by one agent, not in parallel. The RAM pool file and `main.asm` have one owner each.
- **Review checklist for agent reviewers:** proof level stated and matches the diff; golden or differential output attached; no shared-flag `clr`; interrupt-shared values masked; stack and cycle notes updated; no tune file touched; comments match code.
- **What to send Claude at each gate:** branch list, HANDOFF entries, golden or difftest reports, budget report, `QUESTIONS.md`.

---

## 9. Known traps and facts (verified against the ASM unless noted)

- The car runs plain v19. The protect firmware is not on the car.
- Main loop: padded to about 11 ms (the wait at `L1625` pads it to 43 counts of 0.256 ms). Overruns stretch the loop; the COP watchdog is about 65 ms.
- OC1 housekeeping interrupt every 481 µs; it re-enables interrupts, so other interrupts can nest inside it. Stack worst case about 35 of 38 bytes (static estimate).
- The hi-speed logger is answered inside OC1, one byte per tick; it can only read RAM 0x00–0xFF.
- Timer prescaler 8: 4 µs per tick. Speed constants are hard-coded in `CalculateVehicleSpeed`.
- OC3, OC4 and IC3 vectors point at reset; no handlers.
- CONFIG bits: 0x80 A/C, 0x40 EGR, 0x20 ATX, 0x10 charge temp sensor (comments in the ASM say otherwise in places).
- OPTN1 nitrous bits are 2 and 3 (MP Tuner labels say 5 and 6). OPTN2 bit 2 is launch control only. `NO2RET` > 0x7F adds timing (signed shift).
- Instant overboost cut = `MPSHFT` + `MPSHFA`. `REVLMT`/`REVLMT2` meanings are swapped in MP Tuner. `BAUDMD` is never read.
- Fault registers 0x1E–0x25 are an index list (newest at 0x25); `FLTMSK` bytes hold indexes too.
- Cruise code writes `VehicleSpeed`; EGR writes `EGRVar2`, which fuel code reads.
- RAM 0x1C and 0x1D are unused and battery-backed. RAM 0xD1 is unused in v19.
- The EEPROM at 0xB600–0xB7FF is on-chip and isn't emulated by the Ostrich; the scan tool area is 0xB620–0xB65F.
- MP Tuner's checksum fix byte is 0xFF50; the ROM checksum skips 0xB600–0xB7FF.

---

## Why assembly

The 68HC11 has 256 bytes of RAM. C compilers exist for it (an old GCC port, ImageCraft, Cosmic) but need more RAM and give less control of interrupt timing. Forth is compact but several times slower. Modern languages have no compiler for this CPU. Better tooling (structured assembly, generated tables, the test harness) gets most of a high-level language's benefits at no cost in speed or RAM.
