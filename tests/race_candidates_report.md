# Interrupt-race candidates: demonstrations and clearances

Ticket 01 (.scratch/interrupt-races). The four candidates the shared-state lint
flagged in T-SMEC v19, each settled on the ticket-04 board model: the real image
on `Chip`, the interrupt injected at an exact instruction boundary, the
interleaving captured as it happened. Demonstrations live in
`src/tsmec/emu/races.py`, tests in `tests/test_race_candidates.py`, verdicts in
`src/tsmec/emu/lint_baseline_verdicts.json` (a sidecar; the baseline itself is
untouched). Every demonstration is open-loop: no randomness, no wall clock, no
timer trains during the surgical runs, so the only interrupts are the injected
ones, and each replay is bit-for-bit identical (asserted by a test).

Timing used throughout: the main loop runs one pass every 10.75 ms (~21,500 E
cycles at 2 MHz); `Counter_MainLoop` wraps every 255 passes, so
`KeyOnOrEngineRunningTime` ticks about every 2.74 s. A four-cylinder engine
fires two distributor events per revolution, so at 750 rpm an edge arrives
every 40 ms and at 5000 rpm every 6 ms.

## Candidate 1: KeyOnOrEngineRunningTime (inc $CB8A vs ISR zeroing) - CONFIRMED

Interleaving (captured, `candidate1_keyon_lost_reset`):

| step | context | pc | what | effect |
|---|---|---|---|---|
| 1 | main | $CB86 | `cmpa $7F` | guard reads 0x05 |
| 2 | main | $CB88 | boundary | window opens (I is clear in main) |
| 3 | IC1 | $CB8A | dispatch | distributor falling edge, start-to-run |
| 4 | IC1 | $BC55 | `staa $7F` | the ISR's reset: 0x05 -> 0x00 |
| 5 | main | $CB8A | `inc $7F` | lands on the reset: 0x00 -> 0x01 |

The start-to-run transition zeroes the engine-run timer (`staa` with A=0 in
HandleFuelStartRunStartTransfer, $BC55). When the edge lands in the ~24-cycle
guard window between the saturate-at-$FF check and the increment, main's
in-flight `inc` lands on the reset: the timer reads one tick instead of zero.
The `inc` itself can never be split (one instruction), so the increment is
never lost; what is lost is the ISR's reset.

Real-world meaning: `KeyOnOrEngineRunningTime` gates the ASD relay drop-off
($2D/$5B comparisons), the battery-verify window and error-code timing. One
count of pollution equals about 2.74 s on a timer that matters at the 125 s
scale. Frequency: the transition happens once per engine start, and the edge
must land inside ~24 cycles of the one prescaler-wrap pass that coincides with
it, roughly 1e-6 per start. Confirmed, but harmless for tuning decisions; the
value is diagnostic only.

Fix (not implemented): wrap the guard-and-increment in a `sei`/`cli` pair in
IncrementLoopCounters_MM, or have the ISR set a "reset pending" byte that main
honours instead of writing the counter directly; either closes the window
without changing the semantics.

## Candidate 2: Pattern_SparkCut (LaunchControl_Off $D337 vs the ISR rotation) - CONFIRMED

Interleaving (captured, `candidate2_sparkcut_lost_reload`):

| step | context | pc | what | effect |
|---|---|---|---|---|
| 1 | main | $D334 | `clr $D3` | prescaler for the cut sequence cleared |
| 2 | main | $D336 | boundary | window opens |
| 3 | IC1 | $D337 | dispatch | falling edge, staging still set |
| 4 | IC1 | $D3CC | `stab $D2` | the ISR reloads the pattern: 0x28 -> 0x40 |
| 5 | IC1 | $D3BE | `stab $D3` | and its counter: 0 -> 4 (this tune's SPKFRC base) |
| 6 | main | $D337 | `bset $D2,#$FF` | erases the reload: 0x40 -> 0xFF |

LaunchControl_Off runs whenever the staging conditions read off; the injected
edge lands exactly in its two-instruction window, while the ISR is re-arming
the rotating spark-cut pattern. The result is a state no serialised execution
reaches: counter = base with pattern = $FF. Downstream (captured over the next
four cylinder events, staging re-armed): the race fires all four (allow-spark
[2, 2, 2, 2]); the control, with the same edge but main parked, cuts three of
four per the reloaded 4/5 pattern ([0, 2, 0, 0]). Those are the lost cuts.

Real-world meaning: with a staging-enabled tune, a transient condition dip
(TPS blip, speed spike) makes one main pass take the Off path; an edge in that
~7-cycle window leaves the limiter armed but the pattern blank, so the next
staging event under-cuts until the counter expires and the pattern reloads -
the engine overshoots the launch setpoint for a few cylinder events.
Frequency: the window is ~7 of ~21,500 cycles per pass and Off passes are rare
(transient dips), but edges arrive every 6-40 ms while staging, so a few
tenths of a percent per Off pass; a handful of Off passes per staging event
makes the race plausible over a season of launches. It self-heals at the next
pattern reload. Matters for consistent launches, not for safety.

Fix (not implemented): `sei`/`cli` around the clr/bset pair in LaunchControl_Off
(latency cost: a few cycles of masked distributor edges), or make the pattern
owned exclusively by the ISR - main sets a request flag and the ISR applies the
all-ones pattern on its next entry, so the pair (counter, pattern) is never
torn.

## Candidate 3: EngineRpm_HB / InjectorPulsewidth_HB / DwellTime_HB - torn half-word CLEARED, InjectorPulsewidth two-writer CONFIRMED

Torn half-word: CLEARED, machine-checked (`candidate3_word_atomicity_facts`).
The writer census over the lint's instruction-exact context map shows
`EngineRpm_HB` and `DwellTime_HB` have exactly one writer, main
($CBC0/$CBD2 and $C3DD); no interrupt context writes them, and the ISR sides
are single `ldd`/`subd` reads. `InjectorPulsewidth_HB` has two real writers
(main $AB53, distributor ISR $BBDB) plus the reset-time priming store. No
access anywhere is a split half-byte store of any of the words, every
cross-context read is one word instruction (or a deliberate single-byte
access), and the interrupt hardware - and this model - only takes interrupts
at instruction boundaries, so a store or a word read cannot be observed
half-done. The lint's "16-bit stores are non-atomic" worry is true at the bus
level and unobservable at the instruction level, which is the only level that
exists here.

The genuine defect: InjectorPulsewidth_HB word-granular lost update -
CONFIRMED (`candidate3_injpw_lost_running_pw`):

| step | context | pc | what | effect |
|---|---|---|---|---|
| 1 | main | $AB26 | boundary | the cranking pulsewidth calculation is mid-flight |
| 2 | IC1 | $AB28 | dispatch | rising edge, engine running |
| 3 | IC1 | $BBDB | `std $5B` | the ISR stores the fresh RUNNING pulsewidth: 3500 -> 4274 |
| 4 | main | $AB53 | `std $5B` | the stale CRANKING pulsewidth wins: 4274 -> 6862 |

The engine transitions cranking-to-running while main is still inside
CalculateInjectorPulsewidthForStarting_MM. The distributor's rising edge
computes the running pulsewidth from the tune's tables and stores it; main
resumes, finishes its calculation from RAM, and stores the cranking
pulsewidth over it. The next injection event uses cranking fuel (rich) on a
running engine, and adaptive memory plus the DRB fuel monitor consume the
wrong word until the next distributor edge recomputes it (one cylinder event:
about 10 ms at 1200 rpm, 2.4 ms at 5000 rpm). Frequency: while cranking, main
runs the starting calculation every 10.75 ms pass and the vulnerable window is
most of the routine, a few hundred cycles; the transition edge lands once per
start, so roughly one start in a hundred. Real, worth knowing when logging
pulsewidth at a cold start; not a drivability defect on its own.

Fix (not implemented): have main re-read `BitFlags_54` under `sei` just before
the `std` and skip the store if `b54_Starting` cleared (the transition happened
underneath it), or move the starting pulsewidth into a scratch word that the
ISR promotes after the transition, so the two writers never share the live
variable.

## Candidate 4: OC1's post-cli flag RMWs vs the Speedometer and Distributor ISRs - CLEARED

Two independent arguments, both machine-checked
(`candidate4_static_facts`, `candidate4_oc1_flag_sweep`):

1. Static: all eight flagged accesses ($9062/$9069/$9087/$90C1/$90C9 on
   BitFlags_56, $90C4/$9155 on BitFlags_47, $90F2 on BitFlags_AIS) decode to a
   single `bset`/`bclr`/`inc` instruction each. The 6811 recognises interrupts
   only at instruction boundaries, and the model dispatches only there, so a
   single-instruction read-modify-write cannot be observed half-done. The
   other half of each pair - the speedo ISR's multi-instruction sequence on
   BitFlags_56 ($C65A read .. $C66A write), the distributor ISR's bit ops on
   BitFlags_47 - runs fully I-masked: none of the five opponent handlers
   (speedo, distributor, dwell, OC2 wastegate, PIA) contains a `cli` anywhere
   on its reachable path, so no handler can ever be preempted mid-sequence
   either. With neither side splittable, no interleaving exists that loses a
   bit; the lint's exposure finding (OC1 re-enables interrupts at $9040) is
   real but the exposed instructions are atomic.

2. Dynamic: an exhaustive sweep drives the real OC1 handler down its
   alternator branch (the path that reaches $9062/$9069/$9087) and injects a
   speedometer edge at every one of the 18 instruction boundaries from the
   `cli` to the `bset` - including the decision `brset` that OC1 uses to
   choose the branch, which is the only remaining shape a lost update could
   take here. Each boundary runs on a fresh board with identical primed state;
   the final byte must equal the composition of the two single-cause runs
   (the speedo's whole-byte write, then OC1's flagged ops after the boundary).
   All 18 boundaries compose exactly: the speedo's bad-speedo latch ($08) and
   OC1's alternator bit ($04) both survive every interleaving. Zero losses.

Real-world meaning: none - the flagged OC1 flag accesses are false positives
of "exposed does not mean splittable". No fix needed; the finding stays in the
baseline (the lint is deliberately conservative) with the clearance recorded in
the sidecar.
