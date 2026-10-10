# One ROM as a coprocessor for T-SMEC

Written 2026-10-09 for Warlock. Sources: the One ROM repo (firmware, `firmware/ora/api.h`, plugin READMEs, board JSON for Fire 28 rev A to D, CHANGELOG), the RBCP spec repo, and `Current Tunes/T-SMEC_v19.asm` built with the suite's asm6811. Nothing here has been run on hardware. Each claim is tagged **[verified]** (read in source or docs), **[measured]** (computed from the ASM or the cycle table) or **[inferred]** (my reasoning, needs a bench test).

## Short answer

The One ROM cannot fire spark or injectors and cannot run faster than the ECU's 11 ms main loop. What it can do is sit beside the 68HC11 as a much bigger brain with its own memory, USB, spare pins and the ability to rewrite any table the ECU reads, while it watches every address the ECU fetches. That opens three groups of features:

1. **Zero ECU changes**: a crash recorder that tells you *which* reset happened, a CPU profiler, and a live "which table cell is the ECU using right now" cursor. These only watch.
2. **Small ECU changes (a few hundred bytes of ROM, no RAM)**: a 91 Hz logger over one cable, and a mailbox that hands the ECU values the RP2350 computed or measured.
3. **Coprocessor features built on those**: wideband or flex sensor read by the One ROM, flex blending and autotune done by rewriting tables live, instant tune switching, a pre-trigger black box and long logs.

All of it hangs on one bench test (section 3) and on the One ROM first running the car reliably as a plain ROM.

## 1. How the two sides can talk

| Channel | Direction | How | Rate | Latency | ECU change |
|---|---|---|---|---|---|
| Address monitor | ECU → One ROM (passive) | PIO + DMA copy every captured ROM address into a ring buffer **[verified]** | up to ~2 M addresses/s (one per 2 MHz E-cycle) **[inferred]** | µs | none |
| Send page | ECU → One ROM | ECU reads `page + value`; the plugin decodes the low address byte as data | 13 cycles (6.5 µs) per byte **[measured]**, so 32 channels × 91 Hz ≈ 2.9 KB/s at 2 % CPU | µs | ~8 B ROM per channel |
| RBCP pipes | ECU → One ROM | Knock + framed commands, 4 bytes per PIPE_WRITE **[verified]**; already built as `tsmec rbcp patch` | ~46 cycles per byte (earlier estimate) | µs | ~0.5 KB ROM |
| Served bytes (mailbox) | One ROM → ECU | Plugin writes bytes in the RAM slot it is serving; ECU reads them as ROM **[verified: plugins can reprogram the served slot; the C64 kernal example does exactly this]** | any size | ≤ 1 main loop (11 ms) | 4 cycles per byte read |
| Table morphing | One ROM → ECU | Same as mailbox, but the bytes are the real fuel/spark/boost tables | whole tables | ≤ 1 main loop | none |
| Slot switch | One ROM → ECU | `SET_ACTIVE_RAM_SLOT` swaps the whole image atomically **[verified in RBCP]** | instant | next fetch | none |
| USB CDC | One ROM ↔ laptop | USB system plugin, log channel 0/1, `onerom console` **[verified, fw ≥ 0.7.2]** | USB full speed, far more than needed | ms | none |
| X1/X2 pads | outside world ↔ One ROM | Spare GPIOs, Fire 28 rev C/D only **[verified: board JSON lists x1 = GPIO 9, x2 = GPIO 8]** | n/a | n/a | none |
| NV storage | One ROM | RBCP NV group ≤ 32 KB, transactional **[verified]**; second flash chip with fw 0.8.0 **[verified]** | n/a | n/a | none |

What is missing on purpose: **override mode** (the plugin answering each read in real time with a computed byte) is declared in `api.h` but marked "not yet implemented" **[verified]**. So the One ROM cannot fake a live register; everything it hands the ECU is a byte it wrote earlier.

### ROM address map used in the examples

The car's free ROM is 0x87A7–0x8FFF, 0xB033–0xB5FF and 0xD4EA–0xFE9F **[measured]**. The existing `tsmec rbcp patch` already reserves code at 0xF000, a back-channel page at 0xFC00 and a command page at 0xFD00. The examples reuse that layout:

- **0xFD00–0xFDFF send page** (ECU → One ROM). Nothing else may live here.
- **0xFE00–0xFE0F frame-marker page** (ECU → One ROM, "start of frame N").
- **0xFC00–0xFCFF mailbox** (One ROM → ECU).

The 27C256 sees only A0–A14, so ECU address 0xFD37 appears in the monitor as ROM offset 0x7D37.

## 2. The ECU's own facts that matter

- **Main loop.** `MainProgramLoop` (0xC055) runs every 10.75–11 ms, about 91 Hz. The work takes about 4.2 ms by my cycle estimate; the rest is the idle wait loop `L1625` at **0xC173–0xC17D** **[measured]**.
- **Housekeeping interrupt.** OC1 runs every 481 µs at 0x9000 and nests inside the main loop **[measured]**.
- **Vectors.** Each exception has its own vector address, so a fetch of that address tells the plugin which one fired **[measured from the built image]**:

  | Vector | Handler | Meaning |
  |---|---|---|
  | 0xFFFE | 0xBE08 | Power-on or external reset |
  | 0xFFFC | 0xBDCA | Clock monitor fail |
  | 0xFFFA | 0xBDC1 | COP watchdog timeout |
  | 0xFFF8 | 0xBDC7 | Illegal opcode |
  | 0xFFF2 / 0xFFF4 | 0xCD23 / 0xBDBE | IRQ / XIRQ |
  | 0xFFD6, 0xFFD8, 0xFFDE, 0xFFF0 | 0xBE08 | Unused interrupts, sent to reset |

- **Checksum.** `CaculateChecksum` (0xA152) sums the ROM, skipping the EEPROM window, and compares with the byte at 0x8003. It runs once at key-off, when `CountdownTimerFromKeyOn` reaches zero; a mismatch logs **code 53** (non-critical) **[verified in ASM]**. So any byte the One ROM changes live will set code 53 at the next key-off unless the plugin keeps the sum unchanged (example E7 shows how).

## 3. The bench test everything depends on

The address monitor registers an access when chip-select goes active (it needs 3 matching samples, 9 PIO cycles, since a recent firmware) **[verified]**. The SMEC runs code from this ROM almost continuously. If the board drives /CE from the address decode alone and /OE from the E-clock, every bus cycle is a fresh select and every address is captured. If /CE and /OE both stay low through runs of ROM fetches, the monitor sees only the first address of each run, and the trace-based features fail **[inferred; wiring unknown]**.

The test: load a plugin that counts captures per second and logs them over USB. About 1.5–2 M/s with the engine idling means every read is seen. A few thousand per second means only the edges are seen.

| Feature | Needs every address captured? |
|---|---|
| Crash recorder, profiler, table cursor, send-page logger | Yes |
| RBCP pipes | Only that its command reads are seen (it already works on other machines) |
| Mailbox, table morphing, slot switching, USB, X pads, NV | No |

So even a bad result keeps half the list.

## 4. Examples

Plugin code is a C sketch against the ORA API (`plugin.h`, `ORA_DEFINE_USER_PLUGIN`, `ORA_RING_BUF_DECLARE_32BIT`, `ora_lookup_fn`). It has not been compiled. Helper names such as `rom_offset()` stand for the physical-to-logical address remap, which the API provides (`ORA_ID_MAP_ADDR_TO_PHYS`). The ECU code is 68HC11 assembly in the suite's syntax.

### E1. Crash recorder (no ECU change)

This finds out what the "relays clicking, ECU restarting" events actually are. The plugin keeps the last few thousand fetched addresses. When it sees a vector fetch it freezes a copy and saves it to NV storage with the vector's name. A COP reset means the code hung in a loop that does not reset the watchdog, and the frozen trace shows that loop. An illegal opcode means the CPU fetched garbage, which points at the bus or the One ROM serving a wrong byte. A plain reset with the One ROM's own uptime still counting means the ECU reset while the One ROM stayed powered (a reset line glitch, not a power drop). If the One ROM's uptime restarted too, it was a supply dip.

```c
// Fire 28, firmware >= 0.7.3. Sketch only.
#define RING_LOG2 14                       // 16384 entries, 64 KB
ORA_RING_BUF_DECLARE_32BIT(ring, RING_LOG2);
#define RING_MASK ((1u << RING_LOG2) - 1)

static const struct { uint16_t off; const char *why; } vec[] = {
    {0x7FFE, "reset"}, {0x7FFC, "clock monitor"},
    {0x7FFA, "COP watchdog"}, {0x7FF8, "illegal opcode"},
    {0x7FD6, "stray SCI irq"}, {0x7FF0, "stray RTI irq"},
};

void tsmec_crash_main(ora_lookup_fn_t look, ora_plugin_type_t t,
                      const ora_entry_args_t *a) {
    /* look up setup/start monitor, write-pos, nv_write, log ... */
    setup_monitor(ring, RING_LOG2, ORA_MONITOR_MODE_OBSERVE, NULL);
    start_monitor();
    uint32_t rd = 0, boot_ms = now_ms();
    for (;;) {
        uint32_t wr = ring_write_index();          // from GET_..._RING_WRITE_POS
        while (rd != wr) {
            uint16_t off = rom_offset(ring[rd & RING_MASK]);
            for (unsigned i = 0; i < ARRAY_LEN(vec); i++)
                if (off == vec[i].off && !(vec[i].off == 0x7FFE && now_ms() - boot_ms < 50)) {
                    // Save the 4096 addresses before this one, the vector, and our uptime.
                    nv_save_crash(ring, rd, 4096, vec[i].why, now_ms() - boot_ms);
                    log("ECU %s at One ROM uptime %lu ms", vec[i].why, now_ms() - boot_ms);
                }
            rd++;
        }
    }
}
```

The suite would then show the trace decoded against the listing: "COP reset; the last 300 instructions were all inside `L1622`, waiting on the A/D converter".

Cost: nothing on the ECU. Plugin RAM about 64 KB. Risk: none to the engine, because observe mode does not touch serving **[verified]**.

### E2. Profiler, CPU load and code coverage (no ECU change)

Every address belongs to a routine in the listing. The plugin counts fetches per 256-byte page, or per routine using a table the suite generates from the build. CPU load falls out for free: the fraction of fetches inside the idle loop 0xC173–0xC17D is the idle time, measured exactly instead of my 4.2 ms estimate.

```c
static uint32_t hits[128];                 // one counter per 256 B page of 32 KB ROM
...
uint16_t off = rom_offset(ring[rd & RING_MASK]);
hits[off >> 8]++;
if (off >= 0x4173 && off <= 0x417D) idle++; // 0xC173-0xC17D
total++;
// Once a second: send hits[] and idle*100/total over USB, then clear.
```

Uses:
- Real headroom numbers for the enhancement list.
- Coverage for the refactor's phase 3: "this drive executed 94 % of the routines; these 12 never ran", so the swarm knows what the car test actually proved.
- The worst main loop of a drive, by timing fetches of `MainProgramLoop` with the RP2350's microsecond timer.

Cost: nothing on the ECU. The plugin must keep up with ~2 M addresses/s, about 75 RP2350 cycles each at 150 MHz **[inferred]**, so the inner loop has to stay this simple. Heavier work runs on the once-a-second snapshot.

### E3. Live table cursor (no ECU change)

When the ECU looks up `MAPTBL_FuelPartThrottle` (0x81BA) or `WOTTBL_FuelFullThrottle` (0x81F2) it reads the 2–4 cells around the operating point. The monitor sees those reads, so the plugin knows which cell is in use 91 times a second, without the ECU sending anything. The suite draws that as the HP Tuners-style cursor on the table, and it also gives autotune (E8) its cell for free.

```c
typedef struct { uint16_t start, len; uint8_t cols; const char *name; } table_t;
static const table_t tables[] = {          // generated by the suite from the .tpl
    {0x01BA, 0x38, 8, "MAPTBL"}, {0x01F2, 0x15, 0, "WOTTBL"}, /* ... */
};
...
for (unsigned i = 0; i < N_TABLES; i++) {
    uint16_t d = off - tables[i].start;
    if (d < tables[i].len) { last_cell[i] = d; last_seen[i] = now_us(); }
}
```

Caveat: the first read of an interpolation is the lower cell, so the cursor shows the cell pair, not the exact blend **[inferred]**. Also, the key-off checksum walks the whole ROM; the plugin ignores reads that arrive as one long sequential sweep.

### E4. 91 Hz logger over one cable (small ECU change)

The ECU "sends" a byte by reading `0xFD00 + value`. The plugin keeps only reads that land in the send page and marker page, and forwards them over USB. It adds its own microsecond timestamp to each frame. Today's SCI logger manages about 3 samples/s. This gives every channel at every main loop, on the One ROM's USB cable, with the DRB/SCI port left free.

ECU side, called once per main loop just before the idle wait:

```asm
; LogFrame: send N RAM bytes to the One ROM. 13 cycles, 8 bytes of ROM per channel.
; X and B are free here; no RAM used.
LogFrame:
        ldaa  0xFE00                ; frame marker: plugin starts a new frame
        ldab  EngineRPM_HB          ; channel 0
        ldx   #0xFD00
        abx
        ldaa  0,x                   ; One ROM sees 0x7D00 + RPM
        ldab  MapValue              ; channel 1
        ldx   #0xFD00
        abx
        ldaa  0,x
        ; ... one block per channel, list generated by the suite ...
        rts
```

(Channel names are illustrative; the suite would generate this block from the log channel list and `.include` it.)

Plugin side:

```c
uint16_t off = rom_offset(ring[rd & RING_MASK]);
if (off == 0x7E00) {                       // frame marker
    if (n) usb_send_frame(t_us, frame, n);
    n = 0; t_us = now_us();
} else if ((off & 0x7F00) == 0x7D00 && n < MAX_CH) {
    frame[n++] = off & 0xFF;               // the byte the ECU sent
}
```

Interrupts that land mid-frame are harmless because their fetches are outside both pages. Cost for 32 channels: about 260 B of ROM, 0 B of RAM, about 208 µs per loop (2 % CPU) **[measured]**. After the main-loop work (about 4.2 ms) and the OC1 interrupt (about a quarter of the CPU), roughly 3.5 ms per loop is spare **[inferred from the estimate; E2 measures it]**. Sending all 256 RAM bytes every loop with a counted loop would take about 3.5 ms, which is all of it, so I'd rotate 64 bytes per loop instead (the whole RAM every 4 loops, 23 Hz).

The already-built `tsmec rbcp patch` does the same job through RBCP pipes, at about 46 cycles per byte. The send page is about 3.5 times cheaper but needs a custom plugin instead of the stock host-control plugin. I'd keep RBCP as the fallback if the bench test shows the monitor misses reads.

### E5. Mailbox with heartbeat (One ROM → ECU)

The plugin writes values into the mailbox page of the image it serves. The ECU reads them like calibration bytes. Two rules make it safe:

- **No torn reads for 16-bit values.** Use a sequence lock: the plugin bumps `MB_SEQ` to odd, writes the data, bumps it to even. The ECU reads SEQ, the data, then SEQ again, and keeps the result only if both reads match and are even. Single bytes need none of this.
- **Fail safe.** The plugin increments `MB_BEAT` every 10 ms. If the ECU sees it unchanged for 10 loops, it treats the mailbox as dead and falls back to its own tables. A frozen or rebooting One ROM can then never pin a stale value.

```asm
; Mailbox at 0xFC00: SEQ, BEAT, ETHANOL, LAMBDA_HB, LAMBDA_LB, ...
MB_SEQ      = 0xFC00
MB_BEAT     = 0xFC01
MB_LAMBDA   = 0xFC03                ; 16-bit

ReadMailbox:
        ldaa  MB_BEAT
        cmpa  LastBeat              ; RAM byte, e.g. reclaimed 0x1C
        beq   MbStale
        staa  LastBeat
        clr   MbStaleCount
MbRead: ldaa  MB_SEQ
        bita  #0x01
        bne   MbRead                ; writer busy, try again
        ldx   MB_LAMBDA             ; 16-bit value
        cmpa  MB_SEQ
        bne   MbRead                ; changed under us, try again
        stx   WidebandLambda
        rts
MbStale:
        inc   MbStaleCount
        ldaa  MbStaleCount
        cmpa  #10                   ; about 110 ms
        blo   MbRead
        bset  *Flags, #MB_DEAD      ; callers fall back to native values
        rts
```

(Retry loops are bounded in practice because the writer finishes in under a microsecond, but a production version should cap the retries too.) Cost: about 40 B of ROM and 2 B of RAM.

### E6. Wideband or flex sensor on the One ROM's X pad

Fire 28 rev C and D bring out two spare pads, X1 = GPIO 9 and X2 = GPIO 8 **[verified, board JSON]**. Rev A and B have none; there the only spare pins are the image-select pads, GPIO 26/27 **[verified]**. GPIO 9 is a UART RX pin on the RP2350 **[inferred from the RP2350 pin table]**, and PIO can count frequency on any pin.

- **Wideband over serial.** Many controllers stream AFR or lambda over serial. The plugin parses it and puts lambda in the mailbox. The ECU then gets a clean digital AFR instead of the 0–5 V analog it reads today through `RawAirFuelSensInput`, which suffers ground offsets. Protocol and baud depend on the controller **[inferred]**.
- **GM flex sensor.** It outputs 50–150 Hz, with frequency giving ethanol % and pulse width giving fuel temperature. PIO measures both; the plugin writes E% to the mailbox. This replaces the earlier plan of a frequency-to-voltage converter on the charge-temp pin and frees that pin.

Hardware: the sensor lines are car signals (12 V-class, noisy). They need a resistor divider or transistor, clamping and filtering to 3.3 V before they reach the pad, plus a wire out of the ECU case. Both pads may also be taken by One ROM jumper uses on some setups, so check the pad state on the actual board.

### E7. Flex blending by rewriting tables (no ECU code at all)

Keep the gas tune and the E85 tune in the plugin's memory. When E% changes, the plugin writes `blend = gas + (e85 - gas) × E%/85` into the live fuel, spark and boost tables. The 68HC11 runs unchanged v19 and simply sees tables that track the fuel. This costs zero ECU RAM and zero ECU ROM, versus about 350 B and the CTS pin for the native version in `firmware-enhancements.md`.

```c
// gas[] and e85[] are full 32 KB images loaded from slots at boot.
static const struct { uint16_t off, len; } blend_regions[] = {
    {0x01BA, 0x38}, {0x01F2, 0x15}, /* spark, boost tables ... from the suite */
};
void apply_blend(uint8_t *live, const uint8_t *gas, const uint8_t *e85, uint8_t eth) {
    int32_t delta_sum = 0;
    for (unsigned r = 0; r < N_REGIONS; r++)
        for (uint16_t i = blend_regions[r].off; i < blend_regions[r].off + blend_regions[r].len; i++) {
            uint8_t lo = MIN(gas[i], e85[i]), hi = MAX(gas[i], e85[i]);
            int v = gas[i] + ((int)e85[i] - gas[i]) * eth / 85;
            v = CLAMP(v, lo, hi);               // can never leave the two tunes' envelope
            delta_sum += v - live[i];
            live[i] = (uint8_t)v;               // one byte store; the ECU sees old or new
        }
    live[BALANCE_OFF] -= (uint8_t)delta_sum;    // keep the ROM sum, so no code 53 at key-off
}
```

- Safety property: every byte the plugin writes lies between the gas and E85 values for that cell, so a plugin bug cannot invent a value neither tune contains.
- Checksum: a spare "balance" byte in free ROM absorbs the change so the 8-bit sum stays the same and key-off does not log code 53.
- Updates: E% moves slowly, so rewriting a few hundred bytes a few times a second is plenty. Mid-update the ECU may interpolate one old and one new neighbour; both are valid values.
- 16-bit table entries need ordering care: write the high byte last in a way the ECU's read order tolerates, or update while the main loop is in the idle loop, which the monitor shows.

The same mechanism does **boost by gear** if the ECU sends gear or speed through E4, though doing gear natively in the ECU is simpler.

### E8. Autotune

This is the feature Warlock asked about. It builds on E3 (which cell), E4 (RPM, MAP, coolant, closed-loop state, TPS) and E6 (lambda).

1. **Learn.** For each fuel cell, collect lambda error only in steady state: coolant warm, TPS change small, RPM and MAP inside the cell for at least N frames, no decel fuel cut, no knock retard active, and the wideband reporting healthy.
2. **Suggest (phase 1, nothing written).** The suite shows the correction table with hit counts, and Warlock accepts or rejects cells. This is HP Tuners-style VE autotune from logs, but with 91 Hz data.
3. **Apply live (phase 2, opt-in).** The plugin nudges the live table by at most 1 % per step, with a total cap of ±10 % from the base tune. In boost it may only richen, never lean. It writes nothing to flash or NV automatically.
4. **Commit.** The suite pulls the learned table, Warlock reviews it, and the suite saves a normal tune.

```c
// Phase 2 rule for one cell; runs at most once per second per cell.
if (cell_ok && samples[c] >= 50) {
    float err = mean_lambda[c] / target_lambda[c];          // >1 means lean
    float step = CLAMP(err - 1.0f, -0.01f, 0.01f);
    if (in_boost[c] && step < 0) step = 0;                  // boost: richen only
    int nv = live[off_of(c)] * (1.0f + step) + 0.5f;
    nv = CLAMP(nv, base[off_of(c)] * 0.90f, base[off_of(c)] * 1.10f);
    write_cell_balanced(off_of(c), nv);                     // as in E7
    samples[c] = 0;
}
```

Any wideband fault, a stale mailbox heartbeat, or a knock event makes the plugin restore the base cells at once.

### E9. Instant tune switching

`SET_ACTIVE_RAM_SLOT` swaps the whole served image between two fetches **[verified in RBCP]**. A dash switch on X2, or a command from the suite, can move between valet, street and race tunes, or between the gas and E85 tunes if E7 is too ambitious.

Rule: only swap between images whose code is byte-identical and which differ only in calibration. Otherwise the CPU could be mid-routine when the code under it changes. The plugin should compare the code regions at boot and refuse any other swap.

Caveat: RAM state the ECU built from the old tune (filters, adaptive values) carries over, which is fine for tables. How many RAM slots exist for a 27C256 on this board is not yet known; `GET_RAM_SLOT_COUNT` reports it **[verified API; count unknown]**.

### E10. Black box with pre-trigger

The plugin keeps the last 60 s of E4 frames in RAM. At 32 channels × 91 Hz that is about 175 KB, which fits within the plugin's 256 KB+ of RAM **[verified size; inferred fit]**. On a trigger it saves the buffer: knock retard above X, MAP above the overboost limit, lambda lean at WOT, any new error code, or an ECU reset from E1. A 32 KB NV area holds only about 10 s of that at full rate, so long saves need the second flash chip (fw 0.8.0) or a laptop on USB.

Flash writes stall code that runs from the One ROM's own flash (XIP), so the saving code must run from RAM. ROM serving itself runs from PIO and DMA and keeps going **[inferred from the architecture; check the docs on flash writes while serving]**.

### E11. Extra memory for the ECU

The ECU has 256 B of RAM and no free bytes. Through the mailbox it can *read* any amount of One ROM memory, and through E4 it can *write* bytes to it. That allows things like a learned per-cylinder or per-gear trim table that the ECU only reads, an odometer or engine-hours store that survives battery disconnects, or the last E% kept in NV instead of battery-backed 0x1C.

### E12. Shift light or warning output on X2

PIO can drive a transistor on X2 for a shift light, an overboost or lean warning lamp, or a second fan stage. The ECU does not need to know. The logic runs on E4 data in the plugin. It needs the same protection hardware as E6, and must default to off when the plugin stops.

## 5. What it cannot do

- **Anything per-tooth or per-injection.** Spark and injector events are 68HC11 timer outputs. The One ROM only changes numbers the ECU reads at its own pace: once per main loop for most tables, and once per OC1 tick (481 µs) for a few.
- **Answer reads on the fly.** Override mode is not implemented, so nothing is computed per read.
- **See ECU RAM directly.** It only sees ROM addresses. RAM values must be sent (E4).
- **Make the ECU faster.** The only CPU it frees is whatever ECU code moves into the plugin (flex blending, autotune, sensor decoding).

## 6. Risks and prerequisites

1. **The One ROM must run the car reliably as a plain ROM first.** The random ECU resets seen earlier are unexplained. E1 is also the best tool for explaining them.
2. **Firmware versions.** Pipes need ≥ 0.7.2, capture priority ≥ 0.7.3, the second flash 0.8.0 **[verified]**. The laptop's `onerom` CLI is 0.5.0, so it needs updating before any of this.
3. **Board revision.** X pads exist only on Fire 28 rev C/D. Warlock's board revision is still unknown.
4. **Single point of failure.** If the One ROM hangs, the ECU loses its ROM. A plugin crash must not stop serving. The ORA design runs serving on PIO/DMA independent of the plugin **[verified that serving is PIO/DMA; plugin fault isolation unverified]**.
5. **Live writes are lost at power-off,** which is a safety feature here. Learned data goes to NV only when the user commits it.
6. **Code 53** if live bytes change the ROM sum. Use the balance byte (E7).
7. **Plugin speed.** At ~2 M captures/s the inner loop has about 75 cycles per address. A ring of 16 K entries gives about 8 ms of slack before captures are overwritten.
8. **Wiring outside the case** for E6 and E12, with protection on every line.

## 7. Suggested build order

1. **Prerequisites**: board revision, firmware ≥ 0.7.3, CLI updated, One ROM stable as a plain ROM.
2. **Bench test plus E1 crash recorder**: one plugin that answers section 3 and explains the resets. No ECU change.
3. **E2 profiler and E3 table cursor**: still no ECU change; feeds the suite.
4. **E4 send-page logger**: the first ECU change, built by `tsmec build`, golden-set rules apply.
5. **E5 mailbox**, then **E6 wideband on X1**: digital AFR in logs.
6. **E8 autotune, suggest-only.**
7. **E7 flex blending** and **E9 tune switching**.
8. **E8 live apply** and **E10 black box**.

The plugin can be developed off the car: `api.h` supports an `ORA_HOST_TEST` build that runs plugin code against emulated SRAM **[verified]**, and the suite's hc11mini emulator already fakes a One ROM for the rbcp tests. Feeding hc11mini's fetch stream into the plugin under `ORA_HOST_TEST` would test E1 to E5 end to end before anything touches the car.

## 8. Open questions

- How the SMEC wires the ROM's /CE and /OE (the section 3 test answers this).
- Fire 28 revision and firmware version on Warlock's board.
- Which wideband controller is fitted, and whether it has a serial output.
- RAM slot count for a 27C256 image on that board.
- Whether a plugin crash or a flash write can ever interrupt serving.
