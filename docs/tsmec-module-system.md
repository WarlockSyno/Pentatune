# T-SMEC Module System (Segment Swap)

Oct 9, 2026 · @Warlock

## The idea in short

Turn the T-SMEC firmware into a set of modules you pick in the suite, the way HP Tuners swaps segments, and let a table in the tune decide which output pin does what. It has four layers:

1. **Modules (build time).** Each feature (cruise, EGR, T2 wastegate, boost by gear, flex fuel...) becomes a module with a manifest: the ROM, RAM, pins and tables it needs and where it hooks in. You tick modules on or off, the suite checks they fit, then assembles the BIN. Turning a module off gives back its RAM, which is the scarce resource.
2. **Output routing (in the tune).** Firmware functions drive logical outputs. A small table in the tune maps each logical output to a physical driver, so the EGR or cruise driver can become "fan high speed" without new code.
3. **User outputs (in the tune).** A few generic rules like "turn pin X on when MAP > 15 psi and RPM > 3000, off below 13 psi". That covers a shift light, water-meth pump or intercooler sprayer with no firmware change per use.
4. **Module segment (segment swap).** Every module's tables live in their own area after the stock calibration, with a header naming the module and its version. Moving a module's settings between tunes is then copying that segment, like HP Tuners' segment swap.

Only layer 1 changes the code. Layers 2 to 4 are tune edits, so they work live on the Ostrich.

How the layers fit at run time:

```mermaid
flowchart LR
  subgraph Firmware["Firmware (layer 1: modules picked at build time)"]
    S[Stock features] --> L
    N[New modules] --> L
    U[User output rules] --> L
    L["Logical output bits<br/>PIA1_A_Buffer, BitFlags_2d"] --> R[OutputRouter]
  end
  subgraph Tune["Tune: module segment 0x87A7-0x8FFF (layer 4)"]
    O["OUTMAP (layer 2)"]
    UR["User rules (layer 3)"]
    MT[Module tables]
  end
  O --> R
  UR --> U
  MT --> N
  R --> PA[PIA1 port A pins]
  R --> PB[PIA1 port B pins]
```

Modules only set bits; the router alone decides which pin each bit drives, using tables that live in the tune.

## What the firmware gives us to work with

The v19 source already has the seams this needs. RAM is the limit, not ROM or CPU.

- **One place drives most outputs.** Eight outputs on PIA1 port A are set as bits in a RAM copy, `PIA1_A_Buffer` (0x2C). `DRB_UpdatePIA1AndCheckOuputs_MM` writes that copy to the chip once per loop and checks the driver fault sense against the `PIAMSK` mask. A routing step fits right there.
- **The main loop is a list of calls.** `MainProgramLoop` is a run of `jsr Something_MM`, so each module can own one call in that list.
- **ROM:** 15 KB free. 2.1 KB of it (0x87A7 to 0x8FFF) sits right after the calibration, a natural home for module tables.
- **RAM:** none free today. About 20 to 28 bytes come back from features the car doesn't use (see the firmware notes): EGR 7, cruise about 8, T2 wastegate 3, the fuel monitor 2, two unused battery-backed bytes (0x1C, 0x1D).

| Driver | Port, bit | Stock use | On your car |
| --- | --- | --- | --- |
| Cruise vent | PIA1 A, 7 | Cruise | Free if cruise goes |
| Check engine light | PIA1 A, 6 | CEL | Keep |
| ASD relay | PIA1 A, 5 | Fuel pump, coils | Keep |
| Fan relay | PIA1 A, 4 | Radiator fan | Keep |
| A/C clutch relay | PIA1 A, 3 | A/C | Keep (A/C fitted) |
| Part throttle unlock | PIA1 A, 2 | Converter lockup | Keep (automatic) |
| Purge solenoid | PIA1 A, 1 | Canister purge | Free if the canister goes |
| Cruise vacuum | PIA1 A, 0 | Cruise | Free if cruise goes |
| EGR solenoid | PIA1 B, 7 | EGR | Free (EGR off in CONFIG) |
| Wastegate solenoid | PIA1 B, 6 | Boost control | Keep |
| Emissions reminder light | PIA1 B, 4 | Dash lamp | Free if the lamp isn't wanted |
| PIA2 A bits 7, 6, 5, 4, 0 | PIA2 A | None named | Unknown; may not reach the connector |

The EGR, cruise and purge drivers are solenoid drivers, so they can switch a relay coil. Whether each one is wired to the harness connector on your car still has to be checked.

## Layer 1: modules picked at build time

Modules are switched at build time, not at run time, because that is the only way to get RAM back. A run-time on/off switch would keep both features' RAM reserved.

**Each feature gets a module file** with its code and a manifest. Existing features are wrapped in `.if MOD_CRUISE` / `.endif` blocks in the v19 source, as the source already does for ATX/MTX and 2/3-bar builds. New features are separate `.asm` files that are included when enabled. Nothing is deleted, so the stock build stays reproducible.

```yaml
module: boost_by_gear
version: 1
needs_firmware: T-SMEC v19
hooks:
  main_loop: BoostByGear_MM                    # the build adds this jsr to the main-loop list
  boost_target: BoostByGearAdjust              # called where the boost target is set
ram:
  CurrentGear: 1                               # bytes, placed by the build
rom_estimate: 150
tables: [GEARBD, GEARBST]                      # live in the module segment (layer 4)
outputs: []
requires: []
conflicts: []
log_channels:
  - {name: Gear, symbol: CurrentGear}
```

**The build works in four steps:**

1. Start from the RAM map: which bytes each stock module owns.
2. Free the bytes of every module that is switched off. Put them in a pool.
3. Give each enabled new module the bytes it asks for from the pool, and write them as equates (`CurrentGear == 0x00B0`).
4. Assemble, then run the checks in the Safety section.

**Hook points** are named places in the stock code where a module may add a call. Examples are a main-loop slot, the boost target, the final spark advance, the final pulse width, and the output step (layer 2). A hook that no module uses costs nothing, because the call is only assembled when a module claims it.

**Manifests for the stock features come from the code, not by hand.** An analyser walks each feature's routines from its main-loop call and records its ROM bytes, the RAM it reads and writes, the tables it reads, the output bits it drives, the fault codes it tests, and its cycles per loop (from the emulator). It flags shared RAM, for example when cruise writes a byte the speed calculation reads, so nothing is removed that something else needs. Fuel, spark, idle, ASD, sync, the drivers, MAP and coolant and core diagnostics are locked on.

**Regression rule:** with every stock module on and no new ones, the build must give your car's BIN byte for byte, apart from MP Tuner's checksum byte. That proves the wrapping changed nothing.

## Layer 2: output routing table

Features stop driving pins directly. They set **logical outputs** (FAN\_LO, FAN\_HI, AC, PTU, PURGE, EGR, SHIFT, METH...), and one routine, `OutputRouter`, turns them into the physical port bytes using a tune table, **OUTMAP**.

- **Where it runs:** in `DRB_UpdatePIA1AndCheckOuputs_MM`, at the point that today loads `PIA1_A_Buffer` and writes it to the chip. Port A's eight functions keep using `PIA1_A_Buffer` as their logical byte, so they cost no new RAM. Port B functions (EGR, emissions lamp) and new ones (fan high, shift light, meth) share one new logical byte.
- **OUTMAP:** one byte per routable driver. 5 bits pick the function, 1 bit inverts it, 1 bit sets the safe state used when the function's module isn't built in. About 10 bytes in the module segment.
- **Fault checks follow the pin.** The driver fault mask (`PIAMSK`) is rebuilt from OUTMAP, so moving a function doesn't set a false open-circuit code. Functions removed with their hardware (EGR, purge) have their fault codes masked.
- **Not routable:** injectors, coils, idle stepper (AIS) and the wastegate solenoid, which are timed in interrupts, plus ASD and the check engine light for safety.
- **Stock OUTMAP is identity,** so the car behaves exactly as now. The proof is in the emulator: run the stock build and the router build side by side over your logs and compare both port bytes on every loop.

**Example, your 2-speed fan:**

| Driver | Today | With OUTMAP |
| --- | --- | --- |
| EGR solenoid | EGR (off in CONFIG) | Fan low speed |
| Fan relay | Single fan stage | Fan high speed |

The EGR driver wire goes to the low-speed relay coil. The fan module then runs both speeds with real hysteresis, which also fixes the cycling from the two FANTMP pairs, and the head thermal switch becomes a backup instead of the only control.

Once the router is in the firmware, moving a function is a tune edit. It works live over the Ostrich, and the suite only offers routes a driver can do (on/off only, and the right fault check).

## Layer 3: user-defined outputs

Four generic rules in the tune drive four logical outputs, USER1 to USER4, which OUTMAP sends to any free driver. Simple on/off accessories then need no firmware change, much like HP Tuners' user-defined outputs.

Each rule is 8 bytes:

- a **channel** (any RAM value the logger knows: MAP, RPM, coolant, TPS, AFR, knock, gear...);
- an **on** threshold and an **off** threshold, which give hysteresis;
- an optional **second condition** (channel and threshold) that must also hold;
- an **on delay** in main loops, so a short spike doesn't trigger it.

The output's own bit holds the on/off state, so the rules need only the logical output bits plus one byte for the on-delay counters (two bits per rule, counting in steps of 8 loops). The code is about 100 bytes and about 40 cycles per rule per loop (estimate).

| Use | Rule | Driver |
| --- | --- | --- |
| Shift light | RPM above 6200 | Emissions reminder lamp |
| Water/meth pump | MAP above 15 psi and RPM above 3000, off below 13 psi | Purge solenoid driver |
| Intercooler sprayer | MAP above 18 psi for 1 s | Cruise vent driver |
| Warning lamp | Coolant above 230 °F, off below 220 °F | Cruise vacuum driver |

Anything that has to protect the engine, such as cutting boost when the meth tank runs dry, is a proper module with its own checks, not a user rule.

## Layer 4: the module segment and segment swap

The stock calibration at 0x8000 stays exactly where it is, so MP Tuner and the existing `.mpt` files keep working. Everything new goes into a **module segment** in the free 2.1 KB right after it (0x87A7 to 0x8FFF).

| Part | Size | Holds |
| --- | --- | --- |
| Segment header | 8 bytes | Marker, firmware ID (a hash of the module set and versions), module count |
| Module directory | 4 bytes per module | Module number, version, offset, length |
| OUTMAP | about 10 bytes | Layer 2 |
| User output rules | 32 bytes | Layer 3 |
| Each module's tables | as needed | For example GEARBD and GEARBST for boost by gear |

The firmware reads its tables at addresses fixed when it's built. The header and directory are for the suite: they say what the tune contains, so a tune can never be paired with the wrong firmware unnoticed.

**Segment swap** then works at two levels:

- **Calibration segments.** Copy whole groups (fuel, spark, boost, idle, a module's tables) from another tune. The suite's Copy tables already does this by name; it gains a "segment" picker.
- **Module segments.** Copy one module's settings to another tune when the module number and version match. If the target firmware lacks the module, the suite offers to rebuild it with the module added, then carries every other table over by name.

**Firmware ID check.** The ID is stamped at a fixed address. The suite reads it on connect and refuses to live-sync a tune built for a different module set, the same way it refuses a layout mismatch today.

## In the suite: a Firmware modules page

A new page (Tools > Firmware modules) shows:

- **The module list,** stock and new, each with a tick box, its ROM, RAM and CPU cost, and the tables and outputs it brings. Locked core modules are greyed out.
- **Budget bars** for ROM, RAM and CPU per loop that update as you tick. RAM goes red the moment the pool runs out.
- **The output grid:** one row per routable driver, with a dropdown for its function (from OUTMAP) and the user rules beside it.
- **Problems,** in plain words: "Boost by gear needs 1 byte of RAM; turn off cruise or the fuel monitor to free some."

**Build** then runs these steps:

1. Write the main-loop call list and the `.if` switches for the ticked modules.
2. Place module RAM from the freed pool and write the equates.
3. Assemble with the suite's own assembler.
4. Write the new template (`.tpl` / `.mpt`) and carry every kept table's value across by name. New module tables start at the module's safe defaults.
5. Mask the fault codes of removed hardware.
6. Stamp the firmware ID, fix the checksum.
7. Run the safety checks below. The BIN is offered for the Ostrich only if all of them pass.

The same steps are available on the command line as `pentatune modules list | check | build`.

## Safety checks before a build is offered

| Check | How | Catches |
| --- | --- | --- |
| No RAM overlap | Every RAM read and write in the assembled code is mapped to its module; two enabled modules may not touch one byte | A new module reusing a byte something still reads |
| Stack headroom | Worst-case depth (about 35 of 38 bytes today) recomputed with the new hooks | Hooks that push the stack into module RAM |
| ROM ranges | Code stays out of the calibration, the EEPROM window 0xB600 to 0xB7FF and the vectors | Overlaps the assembler wouldn't flag |
| Regression | All stock modules on gives the car's BIN byte for byte | Mistakes in the wrapping |
| Output identity | Stock and router builds give the same port bytes on every loop over your logs | Router bugs before they reach the car |
| Emulator smoke test | Thousands of main loops with log data fed in: no unknown opcodes, no runaway, loop time inside 10.75 ms | Crashes and slow loops |
| Module tests | Each new module ships with emulator tests, as the 129 protect checks did | Logic errors in the module |
| Live sync guard | Firmware ID and layout must match before any Ostrich write | Sending a tune to the wrong firmware |

On the car, every new build starts with its new modules' tables at safe defaults (off), and the first drive is a logging run.

## Build order and open questions

Each step is useful on its own, and nothing touches the car until step 2's emulator proof passes.

1. **Analyser and footprint report.** Read only. Lists every stock feature's ROM, RAM, tables, outputs, faults and cycles, and how much RAM each removal frees.
2. **Output router with the identity map.** Proven in the emulator, then on the car with no visible change. First real use: the 2-speed fan.
3. **Wrap the unused stock features** (cruise, EGR, T2 wastegate, purge, NO2) in switches. Regression build checked byte for byte.
4. **Module segment, firmware ID and the Firmware modules page,** with segment swap in Copy tables.
5. **New modules:** user outputs, boost by gear (with the Drivetrain page), shift light (already in v19, commented out), water/meth with a boost cut, flex fuel, and later the One ROM logging.

**Questions only you can answer:**

- [ ] Which of these drivers reach the harness connector on your car: EGR, purge, cruise vent, cruise vacuum, emissions lamp?
- [ ] Is cruise fitted, and do you want to keep it? It holds the most RAM.
- [ ] Is the evap canister still fitted?
- [ ] For the 2-speed fan: are you happy to run a wire from the EGR driver to the low-speed relay coil?
- [ ] Must module tables be editable in MP Tuner, or is the suite enough? MP Tuner can only see them if the generated template carries their tags.
