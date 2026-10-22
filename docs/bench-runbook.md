# Bench runbook: the first hardware session

This is the script for the first session with the car, written so it can be followed
without asking a question, and so what comes back is evidence rather than a story.
**Warlock runs the car side.** Nothing here authorises a write to a running ECU. It
does not ask for a flash, a BIN burn, a tune change, or an Ostrich live update.
Anything that needs a tune change (a patched BIN, a new calibration, a checksum fix)
is a separate approval and a separate session.

There is one write in the whole document: the Ostrich check's write-back of 16 bytes
at 0xFF00, which writes the same bytes back to the emulator's own memory with the
engine off. It is step 4 of the Ostrich section. If it is not approved, stop after
step 3 and write "write-back not approved" in `notes.txt`; the first three steps are
still worth having.

Every first-contact step is **key on, engine off**. Do not start the engine to make a
check pass. If a step needs the engine running, it is not in this runbook.

## Pre-flight

Do these before connecting anything.

1. **One adapter per device.** Logger: a USB serial adapter that can do 62500 baud, an
   FTDI chip is the safe choice (some CH340 and PL2303 adapters cannot). Ostrich: its
   own Moates USB cable at 921600. Wideband: the gauge's serial lead (AEM at 9600,
   Innovate at 19200) on a second adapter. One ROM: a USB-C **data** cable.
2. **Key off** while plugging in. Transmission in Park, parking brake on, fan and plug
   leads clear, battery on a charger (12.2 V or more at rest).
3. **Close every other serial program**: MP Scan, TunerPro, a terminal, anything that
   may hold a COM port.
4. **Note the ports.** Windows: Device Manager, Ports. Linux:
   `python -m serial.tools.list_ports -v`. Unplug and replug one device at a time and
   write down which port belongs to which device. The reports keep the port name, so
   the file names and the notes should agree. "Key on" means ignition on, engine not
   cranking; the fuel pump priming for a second is normal.
5. **Know the ECU.** The hi-speed logger and the DRB commands are T-SMEC v19 code. A
   stock SMEC will not answer step 2 of the logger check, and that is not a cable
   fault.
6. **Open the tune you mean to compare with**, or none. Do not have an edit pending
   and do not press Send changes during this session.
7. **Find the reports folder.** `~/Pentatune reports`, or `~/T-SMEC Suite reports` if
   that older folder already exists, or `$TSMEC_REPORTS` if it is set. The Hardware
   check dialog has an "Open reports folder" button. Confirm it is writable before
   starting.

## What a session produces

| File | Written by | What it holds |
| --- | --- | --- |
| `logger-check-<stamp>.json` | Hardware check, automatically | Steps, outcomes, details, hints, timings, port, extras |
| `logger-check-<stamp>.txt` | Hardware check, automatically | The same report, readable |
| `ostrich-check-<stamp>.json` / `.txt` | Hardware check, automatically | Same, for the Ostrich |
| `<report>.fixture.json` | `python -m tsmec.bench import` | The redacted, replayable version |
| `wideband-<kind>-<stamp>.bin` | `python -m tsmec.bench capture-wideband` | Raw wideband bytes, nothing sent to the gauge |
| `<name>.csv` | Pentatune logging, only if you record a log | Normal log; not needed for first contact |
| `onerom-scan.txt` | You, by copy and paste | `onerom scan` output |
| `notes.txt` | You, by hand | What you saw and anything the report cannot say |

The check saves its report whether it passes or fails. Import it either way: a failed
report is still evidence, and the fixture will say which step stopped it.

---

## 1. ECU logger cable

Device: the hi-speed logger on the ECU's DRB connector (the one MP Scan uses). Key on,
engine off for every step. Open **Tools > Hardware check (logger, Ostrich)...**, choose
"ECU logger (hi-speed serial)", pick the port, and press Run check. The check runs
these seven steps in this order and stops at the first failure.

| # | Step (as the report names it) | Key / engine | What you should see | Stop when |
| --- | --- | --- | --- | --- |
| 1 | Open the port | key on, engine off | `opened at 7812 baud` | the port will not open |
| 2 | ECU echoes 0x12 at 7812 baud | key on, engine off | `ECU echoed 0x12 (DRB link alive...)` | no byte, or a byte other than 0x12 |
| 3 | ECU confirms hi-speed mode (0xF2 at 62500) | key on, engine off | `0xF2 confirmed at 62500 baud` | three tries, no 0xF2 |
| 4 | Read RAM | key on, engine off | `RAM 00-0F: ... (16/16 unchanged...)` | all 00 or all FF, or the reads disagree |
| 5 | Key-on values look sane | key on, engine off | MAP, BARO, BATV, COOL numbers in range | a value outside its range |
| 6 | Read speed | key on, engine off | a bytes/s figure that is not near zero | the read rate collapses |
| 7 | Leave hi-speed mode | key on, engine off | `sent 0xFE; the ECU is back on the normal DRB link` | the exit fails |

**What to capture:** nothing manual. The check writes `.json` and `.txt` on success or
failure. If the report itself could not be saved, copy the dialog text into
`notes.txt` and say so.

**Failure branches, step by step:**

1. **Open the port fails.** Close MP Scan or any terminal, then retry. On Linux, add
   yourself to `dialout` (`sudo usermod -aG dialout <you>`, then log out and in). On
   Windows, check the COM number in Device Manager and that no other program shows it
   as in use. Try another USB port, directly on the laptop rather than a hub. If it is
   a counterfeit FTDI, replace the adapter.
2. **No 0x12 echo.** Key on (do not crank), check the ground and that RX and TX are not
   swapped, reseat the connector, try the second adapter. If the ECU is not running
   T-SMEC, stop: a stock SMEC has no hi-speed logger and no amount of cable work will
   change that. If it echoed before and stopped now, key off for 10 seconds, key on,
   run the check again.
3. **0xF2 not confirmed.** This is almost always the adapter: it must hold 62500 baud.
   Swap to an FTDI adapter, shorten the cable, retry once. If it still fails, stop and
   report; the link is not usable for logging at speed even though the low-rate echo
   worked.
4. **RAM reads wrong.** All 00 or all FF means the baud switch did not take: retry with
   a shorter cable, then an FTDI adapter. If the two reads disagree, reseat the cable
   and retry. If it worked once and now does not, key off for 10 seconds and repeat
   from step 1. Do not flash anything to "fix" this.
5. **Values outside range.** Compare MAP with MP Scan. A wrong MAP usually means the
   tune's `map_bar` does not match the sensor; write it down, do not change the tune in
   this session. Low BATV: charge the battery and repeat. COOL far from ambient with a
   cold engine: note the sensor and wiring, and stop before logging.
6. **Speed near zero.** Close background programs, use a shorter cable, retry. If it
   stays at zero, the link has died: repeat from step 1. Stop; a log at this rate would
   be misleading.
7. **Leave hi-speed fails.** Key off, wait 10 seconds, key on, run the check again so
   the exit step runs. If the ECU still behaves as if it is in fast mode, key off for
   30 seconds and note it in `notes.txt`. Do not start the engine until a later check
   reports a clean exit.

---

## 2. Ostrich 2.0

Device: the Ostrich in the ECU socket, USB connected. Key on, engine off. Open the
tune you want to compare with before starting, then **Tools > Hardware check (logger,
Ostrich)...**, choose "Ostrich 2.0", pick the port, and press Run check. The check runs
these seven steps in this order.

| # | Step (as the report names it) | Key / engine | What you should see | Stop when |
| --- | --- | --- | --- | --- |
| 1 | Open the port | key on, engine off | `port open at 921600 baud` | the port will not open |
| 2 | Ostrich answers its version | key on, engine off | `Ostrich 20.xx` | no reply, or a reply below 20 |
| 3 | Reads agree | key on, engine off | two reads of 0x8000 match | the two reads differ |
| 4 | Harmless write and read-back | key on, engine off | 16 bytes written back unchanged at 0xFF00 | the write or verify fails |
| 5 | Banks | key on, engine off | `edits go to bank N; the car runs bank M` | the banks cannot be read |
| 6 | ROM checksum and reset vector | key on, engine off | `32K read; checksum OK, reset vector 0x....` | checksum bad or reset vector outside ROM |
| 7 | Compare with the open tune | key on, engine off | `cal bytes match` or a count of differences | never a stop; a count is information |

**Step 4 is the only write in this runbook.** It reads 16 bytes at 0xFF00 and writes
the same 16 bytes back to the Ostrich, then reads them again. It does not change a
tune byte, does not touch the ECU's program, and does not run with the engine on. If
it is not approved, stop after step 3 and write that in `notes.txt`.

**What to capture:** the `.json` and `.txt` report. If the Ostrich check read the
whole ROM, the suite does not save that image by itself; this runbook does not ask you
to save it either. A 32K image beside the report (`<report>.rom.bin`) is picked up by
the importer if you already have one from a read-only tool.

**Failure branches, step by step:**

1. **Open the port fails.** Check the Ostrich's USB cable and its FTDI driver, and that
   no other program holds the port. Try another USB port.
2. **No version reply.** The Ostrich needs USB power or the car's 5 V: check the USB
   cable, then key on. A reply below 20 with no `O` means it is not an Ostrich 2.0, or
   it is in bootloader mode: unplug USB, wait five seconds, plug it back in. If it
   persists, stop; do not write to it.
3. **The two reads differ.** A loose ribbon cable or a long USB cable. Reseat the
   Ostrich in its socket and the ribbon, use a shorter USB cable, retry once. If it
   still differs, stop and report; a noisy link must not be used for a write.
4. **The write-back fails.** Check the write-protect switch and that the bank is not
   damaged. Retry once. If it fails again, stop: that bank is not safe to run, and
   the next step (banks) will tell you which bank the car is on.
5. **Banks cannot be read.** Note the version from step 2 and stop. Do not guess a
   bank number and do not write.
6. **Checksum bad or reset vector outside ROM.** **Do not start the car on this
   emulator.** The fix is writing a known-good BIN, which is a separate approved
   session, not a step here. Report the checksum and vector from the dialog.
7. **Cal values differ.** Expected if you have edited the tune. Do not press Send
   changes in this session. Write the count down; it tells the next session whether
   the Ostrich and the open tune started apart.

---

## 3. Wideband

Device: the wideband gauge's serial output. This is not part of the Hardware check
dialog and writes no report of its own; the importer attaches its bytes to any report.
Key on, engine off (the gauge needs power, the engine does not need to run).

| # | Step | Key / engine | Stop when |
| --- | --- | --- | --- |
| 1 | Identify the gauge: AEM (9600, ASCII) or Innovate (19200, MTS) | key on, engine off | the kind or the rate cannot be confirmed |
| 2 | Connect the gauge's serial lead to the second USB adapter | key on, engine off | the port does not appear |
| 3 | Close other serial programs and note the port | key on, engine off | the port is held by another program |
| 4 | Capture raw bytes for 10 seconds, read only | key on, engine off | no bytes arrive |
| 5 | Open Tools > Serial wideband with the same port and kind | key on, engine off | the app shows no reading |
| 6 | Write down the gauge's number, if it shows one | key on, engine off | never; AIR is normal in free air |

Step 4 command (nothing is sent to the gauge):

```bash
python -m tsmec.bench capture-wideband /dev/ttyUSB1 --kind aem --seconds 10 --out wb.bin
```

Step 6 matters because that number is the only independent check on the parser. Pass it
at import time with `--wideband-expect`, and the fixture asserts against the gauge
rather than against the parser's own opinion.

**What to capture:** `wb.bin`, the gauge number in `notes.txt`, and the CSV log if you
record one. The importer attaches `wb.bin` to the session's fixture.

**Failure branches:**

- **Step 1 or 2, no port.** Wrong port, unplugged lead, or a missing adapter driver.
  Re-list the ports with the lead out, plug it back in, and note the new name. AEM and
  Innovate gauges often use a USB-serial adapter of their own; do not share the
  logger's.
- **Step 4, no bytes.** Wrong port, wrong kind, or the gauge is set to analog output.
  Confirm the port by unplugging and re-listing, then try the other kind. Do not edit
  the gauge's settings mid-session.
- **Step 4 or 5, bytes arrive but nothing decodes.** Almost always the wrong kind: AEM
  ASCII read as MTS, or the reverse. Try the other `--kind`.
- **Step 5, decoded values are plausible but disagree with the gauge.** Write both
  numbers in `notes.txt` and report them. Do not adjust the tune or the parser from one
  reading.
- **Step 6, the gauge shows AIR.** Not a failure: there is no combustion AFR in free
  air. Keep the raw capture and leave `--wideband-expect` off.

---

## 4. DRB actuator tests

Device: the same logger cable, at 7812 baud. This is not part of the Hardware check
dialog and writes no report; the notes are the record. Key on, **engine off**; the ECU
refuses actuator tests and code clearing with the engine running.

| # | Step | Key / engine | Stop when |
| --- | --- | --- | --- |
| 1 | Stop the logger and leave hi-speed mode | key on, engine off | the ECU will not leave hi-speed |
| 2 | Park, parking brake, clear of the fan and plug leads | key on, engine off | the engine is running |
| 3 | Open Tools > Actuator tests and clear codes, pick the logger port | key on, engine off | the port will not open |
| 4 | Choose the radiator fan relay (0x08) | key on, engine off | the sub-test is not listed |
| 5 | Press Start test | key on, engine off | the ECU answers 0x00 (refused) or does not echo 0x13 |
| 6 | Press Stop test | key on, engine off | no answer to the stop |
| 7 | Optional: purge solenoid (0x0B), AIS motor (0x07) | key on, engine off | anything other than the named device moves |

Do **not** run the ignition coil (0x01), injectors (0x04, 0x05), ASD relay (0x0A) or all
solenoids (0x14) on a first contact. They need the allow box and a second person clear
of the fan and plug leads. Do **not** clear stored codes in this session: clearing
erases the fault list, which is evidence. It is not a tune change, but it is a one-way
change to the ECU's stored state.

**What to capture:** there is no report file. Copy the app's status line after each
test, and what you heard or saw (fan ran, solenoid clicked), into `notes.txt` with the
sub-test number. If you keep a session log, keep it beside the notes.

**Failure branches:**

- **Step 1, the ECU will not leave hi-speed.** Key off, wait 10 seconds, key on, and run
  the logger check's exit step again. Do not send 0x13 while it is still fast.
- **Step 5, no echo of 0x13.** Key is off, the cable is loose, or the logger is still in
  hi-speed mode. Stop the logger, key on, retry.
- **Step 5, the ECU refuses (answer 0x00).** The engine is running or the ECU sees RPM,
  or the sub-test is not used in this build. Key off, key on, retry with the fan relay.
- **Step 5 or 6, the test stops by itself.** Expected: the ECU ends it after its own
  timer (inferred from the firmware), which is why the app re-sends every 2 seconds.
  Press Start again; if it stops immediately every time, stop and report.
- **Step 7, the wrong thing clicks or runs.** Stop immediately, key off, and write down
  which sub-test did what. Do not try the neighbouring sub-test to see.

---

## 5. One ROM with RBCP

Device: a One ROM in the ECU's ROM socket, USB-C connected. **The RBCP log needs a
patched firmware BIN, which is a tune change.** This section therefore does not run a
log. What can be done without a tune change is read-only, and it is listed below; the
patched logging session is a separate approval.

| # | Step | Key / engine | Stop when |
| --- | --- | --- | --- |
| 1 | Install the board, connect the USB-C data cable, check udev or the port | key off | no port appears |
| 2 | `onerom scan`, read only, save the output | key off | no board, more than one board, or state is not `Running` |
| 3 | If not `Running`, remove the BOOTSEL jumper and scan again | key off | it stays in DFU or program mode |
| 4 | `onerom peek` the reset vector at offset 0x7FFE | key on, engine off | the two bytes are blank or do not match the BIN |
| 5 | Stop before any write. Do not run `onerom program` | key off | never; this is the end of the read-only checks |

Step 4 command:

```bash
onerom peek --address 0x7ffe --length 2 --output rv.bin
```

The two bytes should match the BIN's bytes at 0xFFFE and 0xFFFF, high byte first. The
RBCP log itself (`pentatune rbcp log layout.json out.csv`) needs the patched firmware built
and flashed, and the patch changes the tune's program. Schedule that as its own approved
session. The parser is exercised now only by
`tests/bench_fixtures/synthetic-rbcp-frames.json`, which proves the framing and checksum,
not the car.

**What to capture:** `onerom-scan.txt` (copy and paste the scan output) and the two
reset-vector bytes in `notes.txt`. The board's firmware version is in the scan output.

**Failure branches:**

- **Step 1 or 2, `onerom scan` finds nothing.** The USB cable is charge-only, the udev
  rule is missing, or the board is unpowered. Try another cable, then the rule, then the
  port.
- **Step 2, more than one board.** Unplug the others and scan again; the suite refuses an
  ambiguous board on purpose.
- **Step 3, state stays DFU or program.** Remove the jumper, replug, scan. If it stays,
  stop.
- **Step 4, peek does not match the BIN.** Wrong image, wrong jumper, or the board is
  serving a different slot. Stop; do not write to find out.

---

## What to send back

Send these files, not the whole reports folder (other sessions may be in it):

1. `logger-check-<stamp>.json` and `logger-check-<stamp>.txt`.
2. `ostrich-check-<stamp>.json` and `ostrich-check-<stamp>.txt`, if the Ostrich ran.
3. The imported fixtures for this session's reports (`<report>.fixture.json`).
4. `wb.bin` (the raw wideband capture), plus any CSV log you recorded.
5. `onerom-scan.txt`, if the One ROM was checked.
6. `notes.txt`: what you saw, the gauge numbers, the DRB sub-tests and results, and
   anything the report could not say.

Do **not** send the tune, the BIN, or the firmware source unless someone asks for them
separately. You can send the reports and fixtures; the importer removes VINs, plates,
email addresses and home folder paths. Read the fixture before sending it anyway: it
still names the serial port, and you are the last check on your own data.

## Turning a report into a fixture

One command for the whole session, from the repository root:

```bash
python -m tsmec.bench import "$HOME/Pentatune reports" --out "$HOME/Pentatune reports/fixtures"
```

That imports every `logger-check-*` and `ostrich-check-*` report in the folder (the
`.json` when both forms exist), writes one fixture per report, and ignores crash
reports and event logs. Name a single report instead when you want just one:

```bash
python -m tsmec.bench import "$HOME/Pentatune reports/logger-check-20261019-120000.json"
```

The fixture lands in `fixtures/` beside the report, or in the folder given with
`--out`. Prefer the `.json` report: it and the `.txt` import to the same steps and
bytes, but the JSON keeps the per-step millisecond figures unrounded. Add a wideband
capture in the same command:

```bash
python -m tsmec.bench import "$HOME/Pentatune reports/logger-check-20261019-120000.json" \
  --wideband "$HOME/Pentatune reports/wb.bin" --wideband-kind aem --wideband-expect 14.7,14.8
```

Check a fixture without hardware, and list what a folder holds:

```bash
python -m tsmec.bench replay "fixtures/logger-check-20261019-120000.fixture.json"
python -m tsmec.bench list "fixtures"
```

A report that cannot be parsed is refused with the line that failed, and nothing is
written. That is deliberate: a half-imported session is worse than none.

## What stays unverified until a real session

- No step in this runbook has been run on a car. The report format, the fixtures and
  the replay tests are exercised against simulators only.
- Replay proves the parsers still agree with recorded or expected bytes. It does not
  prove the car produced the right bytes, and it cannot tell whether a captured value
  was physically correct.
- The logger's 62500 baud switch, the DRB replies, the RBCP timings and the Ostrich
  write-back path are traced from firmware or documented by the makers, not measured
  here.
- The wideband MTS and AEM formats come from the makers' specs. Neither has been
  checked against a real gauge in this repository.
- MAP, battery and coolant ranges in the logger check are sanity bounds, not
  calibration truth.

`docs/bench-fixtures.md` describes the fixture schema, the redaction rules and the
exact list of what replay covers.
