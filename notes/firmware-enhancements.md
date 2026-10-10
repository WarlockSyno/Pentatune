# T-SMEC firmware: how far the processor goes, and what to add

Written 2026-10-09 from the car's firmware source (`Current Tunes/T-SMEC_v19.asm`) and the protect variants under `Claude_Opus_Optimized_TSMEC/`. Nothing in the car's tune files was changed.

## First, what the car is actually running

The car runs **plain v19**, not the protect firmware. Building `Current Tunes/T-SMEC_v19.asm` with the car `.mpt` gives the car BIN exactly, apart from MP Tuner's checksum byte. So the overboost cut, lean protection, peak recorder and rotational idle written in the earlier chat are not in the car yet.

## How far the processor can be pushed

| Resource | Size | Used by v19 on the car | Left |
|---|---|---|---|
| CPU | 68HC11, 2 MHz bus clock (8 MHz crystal), timer at 4 µs per tick | Main loop runs once every 11 ms, then waits | About 30–40% at high rpm (estimate, see below) |
| ROM (program + tune) | 32 KB, 0x8000–0xFFFF | 17.7 KB | **15.0 KB**: 2.1 KB at 0x87A7–0x8FFF, 2.0 KB at 0xB033–0xB5FF, 10.4 KB at 0xD4EA–0xFE9F |
| RAM | 256 bytes, 0x00–0xFF | All of it. 0xDA–0xFF is the stack | **None** |
| On-chip EEPROM | 512 bytes, 0xB600–0xB7FF | Scan-tool area 0xB620–0xB65F | The rest; slow writes (about 10 ms a byte), limited write count |
| Spare hardware timers | OC3, OC4 outputs, IC3 input | No handlers (their vectors point at reset) | All three, if their pins reach anything on the board (not checked) |

**RAM is the real limit, not speed or ROM.** Each new feature needs a byte or two, and every byte is taken. They have to come from code the car doesn't use:

| Feature not used on the car | Bytes it holds | Notes |
|---|---|---|
| EGR (CONFIG has EGR off) | 7 (0xB0–0xB6) | The protect firmware already borrows these |
| Cruise control | about 11 (0x28, 0x2F, 0x30, 0x39–0x3E, 0x40) | Only if cruise isn't fitted or wanted. Rotational idle can use the cruise switch as its input |
| Fuel monitor (dash "Navigator") | 2 (0xAE–0xAF) | Only if the car has no Navigator |

**CPU estimate.** I ran each main-loop routine on the suite's 68HC11 interpreter with cycle counts added, in an idle-like state and a 5000 rpm, 20 psi state. These are inferred, not measured on the car:

- The main-loop routines took about 8,300 bus cycles, about 4.2 ms of the 11 ms frame.
- A housekeeping interrupt runs every 481 µs (alternator, idle motor, scan-tool bytes). It costs about 230–280 cycles each time, so it eats 24–29% of the CPU at all times.
- The distributor, dwell, injector and wastegate interrupts grow with rpm.
- Put together, maybe 6–7 ms of each 11 ms is busy near redline. If the loop ever runs long, it stretches instead of crashing; the watchdog only trips at about 65 ms.
- The real number comes from the protect firmware's `PkLoop` recorder (longest loop, 0.256 ms per count, budget 43). That is one more reason to get it on the car.

**Overclocking isn't worth it.** Every timing in the code assumes a 4 µs tick and a 2 MHz bus: rpm, pulse widths, dwell, the scan-tool and logger baud rates, and the watchdog. The peripheral chips on the board are rated for 2 MHz too. The CPU isn't the bottleneck anyway.

## Enhancements, in the order I'd do them

Costs: ROM in bytes, RAM in bytes. Risk is to the engine if the code is wrong.

### 1. Put the protect firmware on the car (done, needs porting)

Instant overboost cut (`OBABS`), lean protection from the wideband, a peak recorder that survives key-off, and the `PkLoop` CPU meter. It's already written and passes 129 interpreter checks. It needs the car's current tables (MPSHFT 23 psi, the 5-point WSGRPM, stock IDLDEF) moved into the protect `.mpt`; the suite's table transfer can do that. Then follow the bench checklist with every option off first.
ROM done, RAM done (uses EGR's bytes). Risk: low, because it starts with every option off.

### 2. Faster logging: burst mode (new)

The hi-speed logger sends one byte back per request byte. The ECU can answer a byte every 481 µs, which is about 2,000 bytes a second, yet the car showed about 3 samples a second for 18 channels. That fits the USB adapter's default 16 ms latency on each round trip (inferred).

- **Free fix, no firmware:** set the FTDI latency timer to 1 ms on the laptop. That alone should give roughly 5–10 times more samples.
- **Firmware fix:** one request byte makes the ECU send a whole frame, using a channel list stored in the tune, one byte per 481 µs tick. 18 channels then take about 9 ms, so about 100 samples a second whatever the laptop's latency.

ROM about 80. RAM 1, borrowed from the scan-tool bytes, which sit idle while the fast logger runs. Risk: very low, because it only runs in logger mode.

### 3. Read any address through the logger (new)

Today the logger can only read RAM (0x00–0xFF). A two-byte "peek" request would let the suite read the EEPROM, chip registers and the ROM on the Ostrich. That's needed to check which EEPROM bytes are really free before item 6.
ROM about 40, RAM 0. Risk: very low.

### 4. Closed-loop boost (new)

Wastegate duty today is open-loop: a base from MAP, plus an rpm adjustment, plus an extra amount while below target. There is no learning term, so the boost you get varies with weather and heat. Adding a slow, clamped correction (an integral term) would hold the target. It would reset when you lift, freeze on knock or a protection trip, and be limited to a few percent duty.
ROM about 150, RAM 1–2 (cruise bytes). Risk: medium. It needs item 1 as a backstop and should be tested on the low-boost switch first.

### 5. Charge-air temperature sensor (existing, off)

The firmware already supports one: `WSGCHG` pulls boost back as charge temp rises. CONFIG bit 4 is off on the car. With a sensor fitted to the charge-temp input, it's a tune change, not new code.
ROM 0, RAM 0. Needs a sensor and wiring.

### 6. EEPROM black box (new)

When a protection trip, overboost or heavy knock happens, write a short record (MAP, AFR, rpm, knock, coolant, loop time) to the on-chip EEPROM. It survives battery disconnects and is read back with item 3. Records are written only on events, because EEPROM writes are slow and wear out.
ROM about 200, RAM 1–2. Risk: medium. The Ostrich doesn't emulate this EEPROM, so it has to be tested on the real chip, and the free area has to be confirmed first.

### 7. Wideband fuel trim at full throttle (new, later)

A bounded correction (for example ±6%) from the wideband at full throttle, or learned per boost band. The suite's auto-tune already does this offline from logs, which is safer, so this comes last.
ROM about 250, RAM 2–4. Risk: high. A failing sensor would pull fuel in the wrong direction.

### 8. Ethanol sensor or extra inputs (needs hardware)

The free IC3 timer input could read a flex-fuel sensor's frequency, and OC3/OC4 could drive an extra output such as a staged injector, water-meth or a shift light. Whether those CPU pins are wired to anything on the SMEC board has to be checked on the board first. The alcohol code in v19 is commented out.
Effort: high.

## Getting RAM back (added 2026-10-09)

I mapped every RAM byte to the routines that read or write it. Here is what can be reclaimed on your car, cheapest first.

| Source | Bytes | Cost or catch |
|---|---|---|
| **Unused right now:** 0x1C and 0x1D. Nothing reads or writes them. They sit in the battery-backed area, so they survive key-off | 2 | None. Ideal for a learned value such as a boost trim |
| 0xD1, unused in v19 | 1 | The protect firmware takes it |
| T2 wastegate routine (0xC8–0xCA). Your OPTN2 is 0x8D, so T2 boost control is off | 3 | Only valid while T2 stays off; guard with the option bit |
| EGR (0xB0–0xB6). EGR is off in CONFIG | 7 | The protect firmware already uses 5 of these |
| Cruise control | about 8 | Only if cruise is gone. A few cruise-named bytes are also touched by the speed calculation, so each one needs checking |
| Fuel monitor for the dash Navigator (0xAE–0xAF) | 2 | Only if the car has no Navigator |
| Logger-only values: `FinalAdvanceActual` (0xD0), `BaseFuelModifier` (0xD9). The firmware writes them but never reads them | 2 | You lose those two log channels |
| Sharing: scan-tool-only scratch (for example the clear-codes counter at 0x4E) with features that never run during a scan-tool session | 1–3 | Each pair has to be proven never to run at the same time |
| Packing small timers (the A/C timers at 0x97–0x99) into half-bytes | 1–2 | More code and CPU for little gain. Last resort |

That's roughly 20–28 bytes, which is enough for every new feature in this file.

**Don't take bytes from the stack.** It runs from 0xFF down and has 38 bytes reserved (0xDA–0xFF). I worked out the worst case from the code: the main loop goes about 9 bytes deep. The housekeeping interrupt can be interrupted again by the distributor interrupt, since it re-enables interrupts, and those two add about 26 more. That's about 35 of the 38 bytes. A "stack paint" check would confirm it on the car: fill the area with a marker at key-on, then read how far down the marker was overwritten.

**Use the EEPROM for anything slow.** Learned values that change rarely (a boost trim per gear or per boost band, knock history, the black box) belong in the 512-byte on-chip EEPROM, not RAM. Load them into one RAM byte when needed.

## Features from modern ECUs that fit this hardware (added 2026-10-09)

Things your firmware already has, so they aren't listed: injector dead time from battery voltage, per-cylinder knock retard, baro compensation, speed and coolant boost limits, spark and fuel rev limiters, launch control, MAP-failure fallback to throttle position.

| Feature | What it gives you | ROM | RAM | CPU | Risk |
|---|---|---|---|---|---|
| **Soft rev limiter** | Pulls timing as you near the limit, then cuts sparks in a pattern, before fuel cut. Smoother and easier on the turbo. Reuses the launch control spark-cut pattern bytes | ~120 | 0 | small | low |
| **Per-cylinder timing trim** | A small table of timing offsets per cylinder. The spark code already handles each cylinder separately for knock, so this is a short addition | ~40 | 0 | tiny | low |
| **Coolant-based rev limit** | Lower rev limit until the engine is warm | ~40 | 0 | tiny | low |
| **Map switch** | A switch picks a second set of fuel and spark tables (pump gas vs race gas), like the boost switch you already have. ROM has room for whole extra tables | ~150 plus tables | 0 | small | low–medium |
| **Freeze frame** | When a fault sets, keep rpm and MAP from that moment, as OBD-II cars do. Fits in the two free battery-backed bytes, or in the EEPROM | ~80 | 2 | tiny | low |
| **2D fuel (VE) table** | Fuel today is MAP curves times one pump-efficiency curve by rpm. A full rpm × MAP table (for example 16 × 16) lets each cell be tuned on its own, which is how every modern ECU fuels. It also makes the suite's auto-tune much more precise | ~400 plus a 256-byte table | 0–1 | ~400 cycles a loop | medium |
| **Traction control from rpm rise** | If rpm climbs faster than a set rate, the tyres are spinning: pull timing, then cut sparks. Some standalone ECUs do this without wheel-speed sensors. Useful at 20+ psi on front-wheel drive | ~200 | 1 | small | medium |
| **Closed-loop boost** | Learned wastegate correction (item 4 above). With the free battery-backed bytes it can remember its trim between drives | ~150 | 1–2 | small | medium |
| **Full-time wideband closed loop** | Fuel trim against a target-AFR table using the wideband directly, instead of turning it into a fake narrowband signal | ~300 | 2 | small | medium–high |
| **Transient fuel model (wall wetting)** | Models fuel stuck on the port walls for cleaner tip-in and lift-off, instead of the throttle and MAP rate tables | ~300 | 2 | ~300 cycles | medium–high |

### Flex fuel with blending (added 2026-10-09)

**Input.** A flex-fuel sensor (the common GM/Continental type) puts out a 50–150 Hz signal whose frequency gives the ethanol content. The firmware has no free frequency input that's known to be wired. The clean route is a small frequency-to-voltage converter (sold for exactly this) feeding the **charge-temp sensor pin**. Your car has no charge-temp sensor, yet the firmware still reads that pin on every loop into `RawChargeTempVolts` (0x6F), so the input is free. The pin has the ECU's thermistor pull-up on it, so calibrate volts to ethanol % with the sensor in place. The spare IC3 timer input could read the frequency directly, if its pin turns out to be wired.

**Blending.** Keep the current tables as the gasoline set and add an E85 set. On each loop the firmware works out both answers and mixes them by ethanol content: value = gas + (E85 − gas) × E% / 85.
- Fuel: a multiplier curve by ethanol % on the final pulse width (roughly 1.0 at E0 up to about 1.35–1.4 at E85), plus extra cranking and cold enrichment, which E85 needs much more of.
- Spark: blend between the current spark tables and an E85 set.
- Boost: blend the boost target, so the car only gets E85 boost when the tank really has it.

**Safety.** If the sensor reads out of range, keep the last good ethanol value (stored in a battery-backed byte, so it's also known at the next cold start), set a fault code and fall back to low boost. Never fall back to "gasoline" while on E85, because that would run lean.

**Cost.** ROM about 400 bytes plus the E85 tables (plenty of room), RAM 1–2 bytes (the free battery-backed 0x1C covers the ethanol value), CPU small (each blend is one 10-cycle multiply).

**Check before buying parts.** E85 needs about 35–40% more fuel. At 20+ psi the SRT-4 injectors and the fuel pump may run out of capacity first (inferred, not checked against your logs).

**Virtual sensor (Chrysler style).** No hardware needed. E85 needs about 40% more fuel, so a common rich shift across all the existing adaptive fuel cells (0x0F–0x1B) after a fill-up can be read as ethanol content. A vacuum leak or a weak injector shows up unevenly across the cells instead. The wideband makes this more accurate than a narrowband sensor would. It learns slowly (minutes of steady closed loop), so hold low boost after a fill until the estimate settles. Detecting the fill-up needs a "just filled" switch or a jump in the learned fuel, since the SMEC probably doesn't read the fuel gauge (not checked). Recommended setup: the sensor is the main input and the virtual estimate is a cross-check. If they disagree or the sensor fails, set a code and drop to low boost. Extra cost: ROM about 200 bytes, RAM 1–2.

Not possible on this board: sequential injection or per-cylinder fuel trims (the injectors fire in banks), and wheel-speed traction control (there's one speed sensor). Sensors the board doesn't have, such as oil pressure, fuel pressure and EGT, would need one of the unconfirmed spare inputs.

## More ideas (added 2026-10-09)

| Idea | What it gives you | ROM | RAM | Risk |
|---|---|---|---|---|
| **Reuse unused output drivers** | Real driver circuits the car doesn't use: EGR solenoid (`pia1b_EgrSolenoid`, EGR off in CONFIG), cruise vent and vacuum (if cruise goes), maybe purge. Drive relays for: ECU control of both fan speeds (replacing the thermal relay and its cycling), water/meth injection (the "alky" pump code is in v19, commented out), the shift light (`ControlShiftLight_MM`, commented out), an intercooler sprayer, or a second boost solenoid. Check the harness first; the stock car used these, so they should reach the connector (inferred) | ~50–150 each | 0–1 each | low |
| **Gear estimate (automatic)** | rpm ÷ road speed gives the gear; then boost and timing per gear, for example less boost in 1st | ~150 | 1 | low–medium |
| **Injector duty logging and warning** | Duty worked out every loop, logged, CEL flash above about 90%. Key for E85 | ~80 | 1 (or a write-only log byte) | low |
| **Knock enrichment** | Adds fuel as well as pulling timing when knock is heavy in boost | ~80 | 0 | low |
| **Lifetime counters in EEPROM** | Engine hours, time in boost, overboost and knock events, highest boost ever. Survives battery disconnects | ~150 | 0–1 | low–medium (EEPROM writes) |
| **Tune ID through the logger** | A version stamp the suite reads, to confirm which tune is running before live changes | ~20 | 0 | very low |

### Boost by gear, with the suite (added 2026-10-09)

**What the ECU has.** Road speed comes from the transaxle speed sensor. `CalculateVehicleSpeed` turns the pulse period into mph with constants **hard-coded in the code** (`0x036E`, `0xE800`, `0x6EE8`), not tune values, so the ECU's mph is only right for the stock tire size.

**Gear detection doesn't need the tire size.** The sensor sits on the transaxle, so rpm ÷ sensor speed depends only on the gear ratio and final drive. The tire only matters when turning that into true mph. The firmware can compare `EngineRpm_HB` ÷ `VehicleSpeed` against bands that the suite works out from your gear ratios:
- Decide only above about 5 mph, and only when the ratio has been steady for a few loops, so shifts don't flicker the result.
- On the automatic the torque converter slips when unlocked, which raises rpm for a given speed. The bands need a tolerance, but the 3-speed's ratios are far enough apart for that.
- Uses: boost by gear (a short table, one value per gear), timing offset by gear, and a gear channel in the logs.
- Cost: ROM about 150 bytes plus the tables; RAM 1 byte, or 2 bits of a flag byte.

**Tire size (HP Tuners style).** Move the speed constant into the tune (a small firmware change, about 10 bytes). The suite then works it out from tire size. That corrects the ECU's mph, and with it everything that uses speed: the speed boost limit (`MXSBST`), decel fuel cut speed (`DFSMPH`), the fan-by-speed thresholds and the logged mph. Until the firmware change, the suite can correct logged mph on its own.

**Suite side.** A "Drivetrain" page for gear ratios, final drive and tire size. It writes the gear bands and the speed constant into the tune, and draws the expected rpm-vs-mph line for each gear over a log scatter so you can see the detection is right before using it for boost.

### Third round (added 2026-10-09)

| Idea | What it gives you | ROM | RAM | Risk |
|---|---|---|---|---|
| **Misfire detection** | Compare each cylinder's distributor window period with the others; a slow one is a weak fire. Code plus per-cylinder counter. Best at idle and cruise | ~200 | 2–3 | low (detect only) |
| **Boost leak / wastegate fault** | Wastegate duty at maximum but boost well under target for a set time sets a code | ~80 | 1 | low |
| **Wideband health check** | Reading pinned at one end, or flat while throttle changes, sets a code and disables lean protection and wideband learning | ~100 | 1 | low |
| **Learned knock threshold** | Learn background knock-sensor noise per rpm band and react only above it; fewer false retards at high rpm | ~200 plus a small table | 1–2 (learned values kept in EEPROM) | medium |
| **Crank-synchronous MAP sampling** | Sample MAP at the same crank angle each cylinder instead of on the 481 µs timer; steadier MAP for fuel and boost | ~80 | 0–1 | medium (touches the spark interrupt) |
| **Immobilizer / valet mode** | Start allowed only after a code from throttle pumps or a switch at key-on; valet caps boost and rpm | ~150 | 1 | low |
| **Log marker button** | A spare switch input sets a flag in the log to mark a pull | ~20 | 0 (a spare flag bit) | very low |

## Dead code and features to cut (added 2026-10-09)

**Truly dead code is almost nil.** I traced every path from the interrupt vectors, the main loop and the jump tables through the 15.4 KB of code. Only 36 bytes can never run (the tail of `Stop_Routine`). The original author already commented out dead features: 335 lines of commented-out instructions sit in the source but take no ROM.

**Features your car doesn't use** are the real candidates. Sizes are measured from the assembled code:

| Feature | Code | RAM | Runs every loop now? | Cut? |
|---|---|---|---|---|
| Cruise control | 637 B | ~8 B | **Yes, there's no on/off option**; it reads the switch every loop | Yes, if cruise is gone. Careful: `ControlCruiseServo1_MM` also handles a speed-sensor fault, and the speed calculation touches cruise bytes. Those parts stay |
| T2 wastegate routine (OPTN2 bit 6 off) | 488 B | 3 B | No (option check) | Yes; you use the Turbonator T1-style routine |
| EGR (off in CONFIG) | 343 B | 7 B | Option check only | Yes; also frees the EGR output driver |
| Canister purge | 123 B | 0 | Yes | Only if the canister is gone (off-road car) |
| Anti-lag timing (OPTN2 bit 5 off) | 60 B | 0 | Option check | Optional, you might want it later |
| NO2 retard (OPTN1 NO2 bits off) | 38 B | 1 B (0xCD) | Option check | Yes, unless nitrous is planned |
| Switchable boost (OPTN1 bit 0 off) | 33 B | 0 | Option check | Keep; it's tiny and useful |
| Byte-mode code download (factory test) | small | 0 | Only on a scan-tool command | Leave it |

**Keep:** A/C (installed per CONFIG), PTU, launch control, spark scatter, baro read, the thermostat and O2 diagnostics. Also keep the scan-tool (DRB) code and actuator tests: the suite's actuator tests and clear-codes use them.

**What cutting buys:**
- **ROM:** about 1.5 KB (cruise, T2, EGR, NO2, switchable boost), or about 1.7 KB with purge and anti-lag. That matters little, since 15 KB is already free.
- **RAM:** about 19 bytes. This is the real gain, and it's the same list as "Getting RAM back".
- **CPU:** a few hundred cycles a loop, mostly cruise and purge, which run unconditionally. That's a couple of percent.
- **Clarity:** less code to reason about when adding features.

**How to cut.** Don't delete the code. Wrap each feature in an assembler switch (`.if` / `.endif`), the way the source already handles ATX/MTX and 2/3-bar builds. Then they can be switched back on, and the stock build stays reproducible. Only code moves; the calibration area at 0x8000 doesn't, so MP Tuner and the `.mpt` keep working. RAM bytes freed this way are only reused by features built with the matching switch off.

### Small fixes worth folding in

- **Fan cycling.** The two FANTMP pairs make the ECU fan stage cycle (see the fan-setup notes). A few bytes of hysteresis in `ControlFan_MM`, or a tune change.
- **Housekeeping interrupt.** At 24–29% of the CPU it's the biggest single cost. Trimming it is possible, but it touches alternator and idle-motor timing, so only do it if `PkLoop` shows the loop running short of time.
