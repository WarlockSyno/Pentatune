# One ROM as an Ostrich 2.0 replacement (research, 2026-10-09)

Read from https://github.com/piersfinlayson/one-rom (README, docs/CHIP-TYPES.md, COMPATIBILITY.md,
IMAGE-SELECTION.md, CLI-MANUAL.md, MULTI-ROM-SETS.md, plugins/system/usb/README.md, CHANGELOG.md,
LICENSE.md) and onerom.org. Two separate reads agreed on everything below. Nothing installed or run.

## Fits the SMEC
- One ROM Fire (RP2350) 28-pin, revisions A-D: 27C256 is a native fit (32 KB, A0-A14).
- No published access time. A 2 MHz 68HC11 is very likely fine (inferred, not documented).
- If the SMEC socket is wired 27C512-style (A15 on pin 1), the One ROM's chip type has to match. Not checked.

## Loading and live tuning
- USB, picoboot + One ROM extensions ("picobootx"). Tools: `onerom` CLI, One ROM Studio, onerom.org.
- `onerom program` flashes images (with `--verify`). This reboots the board, so it stops serving briefly: key off.
- Live: `onerom poke live` writes into the image being served now (`--delta` sends only changed bytes);
  `onerom peek live` reads back what's served. Since firmware v0.6.7, needs the USB system plugin
  ("Standard" deployment). No debug probe.
- Live changes are RAM only, "lost on reboot". The command to commit them to flash isn't implemented yet,
  so saving to the car = a full `program` with the key off.
- Not documented: write latency, whether serving pauses during a write (probably not: plugins run on the
  other core), size limits. No address trace (the Ostrich's "where is the ECU reading").
- Image slots (up to 16) are picked by jumpers at power-up only. No instant bank switch for a single
  socket, so PANIC / A-B would become "write the old image back live".
- License: MIT firmware and software, CERN-OHL-W hardware. A native Python driver (pyusb) is possible but
  the picobootx commands aren't specified in a doc; first version would call the CLI.

## Likely causes of the inconsistent starts
1. Firmware before v0.6.7: plugging in USB put it into bootloader (flash) mode and it stopped serving
   the ROM (CHANGELOG v0.5.4 / v0.6.7). A "Minimal" deployment still does this.
2. Fire 28 C and D: image-select jumpers were read inverted before v0.7.1, so it could serve the wrong slot.
3. BOOTSEL (B / B0) jumper or pad bridged or noisy at power-up: bootloader instead of the ROM.
4. Boot time vs the ECU's reset: not documented. `--turbo-boot` (skips reading the jumpers) shortens it,
   and the board can hold the host in reset (SEL_C to the ECU's /RESET). Inferred.
5. Cranking voltage dips rebooting the RP2350 under a running ECU. Inferred.
Fix to try first: update to the current firmware (v0.8.0, 2026-10-06) with the USB plugin, one image,
turbo boot, no B0 jumper.

## Suite plan
- A `OneRom` device with the Ostrich's interface (detect, read image, write bytes, write image, verify),
  driving the `onerom` CLI (peek/poke live, program).
- Tracks "live on the board (RAM)" vs "saved to its flash"; warns before key-off; "Save to the One ROM
  (key off)" re-flashes and verifies.
- Compare on connect, read-back verify, the checksum fix byte and the layout check reuse the Ostrich code.
- Bank switching, PANIC and trace are Ostrich only (hidden for One ROM).

## Update 2026-10-09: crashes and the suite build
- Warlock's symptom: sometimes a bad start, sometimes all the car's relays clicking on and off, with or
  without the laptop. That's the ECU's CPU crashing / resetting, so the USB-bootloader cause alone
  doesn't explain it.
- Bus timing: One ROM publishes no ns figures. Its firmware (piorom2.c) drives the data bus only while
  /CE and /OE are both low and tri-states when either goes high; at the 150 MHz default that's roughly
  25-40 ns (inferred), inside a 27C256's ~50-60 ns. A slower clock, clkdiv or cs_inactive_delay stretches
  it. Needs a scope / logic analyser to confirm on the car.
- Other suspects: socket 5 V sag (cranking) rebooting the RP2350; the ECU leaving reset before the One ROM
  serves (One ROM can hold the host in reset via SEL_C); socket contact of the flat board; chip type /
  A15 / chip-select config. `onerom monitor log` shows its own reboots.
- Suite: src/tsmec/onerom.py (OneRom: scan, peek, poke, program via the CLI), Ostrich > Connect a One ROM,
  One ROM: save live changes to its flash (key off). The laptop has onerom CLI v0.5.0; its flags need
  checking against the manual on the bench (`onerom peek --help`, `poke --help`, `program --help`).

## Update 2026-10-09: single-cable logging (RBCP) built
- `src/tsmec/logger/rbcp.py`, `tsmec rbcp patch` / `tsmec rbcp log`, tests/test_rbcp.py (14 tests).
- ECU side: `jsr RbcpSetup` at L1605 (before the RAM clear: 5x reset, reset, knock+reset, knock+ENTER,
  the knock bursts copied to RAM 0x80 and run there), `jsr RbcpLoop` after IncrementLoopCounters_MM,
  `jsr RbcpChkAdj` at L1290 (key-off checksum minus the back-channel bytes). Code 0xF000-0xF252,
  back-channel 0xFC00 (16 bytes, zero in the image), command page 0xFD00 (page value 0x7D).
- Frame A5 5A seq id data.. checksum, PIPE_WRITE 4 bytes at a time, ~1250 cycles for 27 bytes.
- Emulator model checks contiguity of the knock with instruction fetches included. Not modelled: the
  68HC11's $FFFF dummy cycles (the RAM routine uses only `ldaa ext`, which has none), the real board's
  response time, main-loop slack on the car. Unknown: the plugin's exact name and whether pipe 0 is
  free for host data on firmware 0.8.0.
