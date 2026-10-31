# Interrupt-race candidates: demonstrations and clearances

Ticket 01 (.scratch/interrupt-races). The interrupt-race candidates flagged by
shared-state lint in T-SMEC v19, settled on the ticket-04 board model: the real image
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

## Candidate 2: Pattern_SparkCut (LaunchControl_Off $D337 vs the ISR rotation) - STOCK CONFIRMED / PATCHED CLEARED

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

**Accepted fix (decision record 2026-11-01): consistency check / reload gate before
using the spark-cut pattern.** The image loaded from the stock fixture is patched
in memory at test time only. A four-byte trampoline at $D37F enters the unused
$D4EA ROM cave. The gate preserves the existing zero-counter reload path and
also sends a nonzero counter with the impossible all-ones pattern ($FF) through
the existing `SetBaseandPattern` table reload. The poisoned pattern is therefore
never rotated. The fixture is not modified; the patch asserts stock bytes at the
site and in the cave before applying.

**Replay proof (`test_candidate2_off_pass_erases_the_isr_reloaded_cut_pattern`):**

| Image | race verdict | post-interleave state | four following cylinder events (AllowSpark) |
|---|---|---|---|
| stock | CONFIRMED | counter 4, pattern $FF | [2, 2, 2, 2] (all four fire; the intended three cuts are lost) |
| patched | CLEARED | counter 4, pattern $FF until the next edge | [0, 0, 2, 0] (three cuts, one fire; $FF is reloaded before use) |
| stock control | control | fresh table pattern $40, base 4 | [0, 2, 0, 0] (three cuts, one fire) |
| patched control | control | same table reload path | three cuts, one fire |

The repaired race matches the control's cut count and differs only by a one-event
phase shift: the gate reloads the bad pattern on the first event, just as the
ordinary zero-counter path reloads and returns without rotating that event. The
next three events consume the table pattern. Deterministic replay compares both
stock and patched images; the test also proves that only the site/cave bytes
differ from stock. The static candidate verdict is now CLEARED for the patched
image; the stock repro remains CONFIRMED as the before-fix proof.

**Playbook proof level: intended.** The measured stock golden check passes all five
pairs: `5 of 5 identical`, Python assembler, with only the standard checksum
bytes masked ($800C and $FF50). The golden gate assembles the unpatched source;
the replay separately compares each test-time patched image with stock and
proves no differing byte outside the $D37F site and $D4EA cave. Intended
behavioral difference: the race no longer permits four consecutive fires;
table-selected three-of-four cutting is restored, with a one-event phase shift
during the recovery edge.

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

## Candidate 5: Counter_MainLoop (inc $CB7F vs the start-to-run reset $BC57) - CONFIRMED

Added 2026-10-30 (interrupt-races 03; the second shared-state lint pass). The
start-to-run block in the distributor ISR zeroes `KeyOnOrEngineRunningTime`
(candidate 1) and then `Counter_MainLoop` on the very next store, and main's
`inc Counter_MainLoop` ($CB7F) is the FIRST instruction of
`IncrementLoopCounters_MM`. Exactly the confirmed candidate-1 mechanism, one
store over.

Interleaving (captured, `candidate5_counter_mainloop_start_reset`):

| step | context | pc | what | effect |
|---|---|---|---|---|
| 1 | main | call site | boundary | `jsr IncrementLoopCounters_MM` in flight |
| 2 | IC1 | $CB7F | dispatch | distributor falling edge, start-to-run |
| 3 | IC1 | $BC57 | `staa $80` | the ISR's phase reset: 0x40 -> 0x00 |
| 4 | main | $CB7F | `inc $80` | lands on the reset: 0x00 -> 0x01 |

Control: the same edge injected one instruction later (after the inc) leaves
0x00 as the final value. Race replays bit-for-bit identical
(`test_demonstrations_replay_identically` now covers it).

Real-world meaning: cosmetic but real. The counter reading 1 instead of 0
shifts the loop-schedule phase (the A2D channel rotation's `bita #0x03` at
L7418 and every other `Counter_MainLoop`-gated branch) by one 10.75 ms pass,
once per start-to-run transition. No fuel, spark or protection consequence.
Fix decision parked with the owner alongside the other confirmed firmware
races (interrupt-races 02): firmware is out of scope for the suite.

## Candidate 6: DesiredNewAisPosition (spark-scatter adjust $C583 vs the decel kick's +2 store $95AF) - STOCK CONFIRMED / PATCHED CLEARED

Added 2026-10-30 (interrupt-races 04). Per spark event, `HandleSparkScatter`
($C502 entry, reached from the spark ISR after the advance calc) can adjust
`DesiredNewAisPosition` through the fine-tune clamp (`SaveDesiredAisPosition`,
$C583 `staa $95`), the T-SMEC spark-scatter idle-control mod; main's stock
decel kick (`KickUpAisBy2DuringDecel_MM`, entry $9595) stores its +2 target
into the same byte ($95AF `staa $95`, after `ldaa/oraa` both-zero checks). The
sidecar flags the idiom's read site ($95A7).

Interleaving (captured by the write watch, `candidate6_scatter_ais_target_lost_to_decel_kick`):

| step | context | pc | what | effect |
|---|---|---|---|---|
| 1 | main | $95AD | boundary | one instruction short of the kick's staa |
| 2 | IC1 | $C583 | dispatch | distributor falling edge, spark event |
| 3 | IC1 | $C583 | `staa $95` | the scatter correction: one AIS step (0x01) |
| 4 | main | $95AF | `staa $95` | the decel kick erases it: +2 |

Control: the same edge parked past both kick stores (the ISR adjusts only when
desired equals current) lands the correction on top — watch captures 0x02, 0x02
then the ISR's 0x03, and 3 is the final value.

Steering notes (all demonstrated on the board model): the engine-running pass
dirties every ISR gate RAM byte between park and boundary (off-idle $4F.0x80,
fall-to-idle $50.0x04, AIS change-gear + feedback timer, the pulse-overflow
count over SSIPRD 51, the filtered coolant, the idle targets), so the boundary
restores them before the edge; rpm is held BELOW the idle target so the scatter
lookup walks the SPKADD advance table — the SPKRET retard path returns a
negative correction that can never V-overflow a positive scatter add and always
branches away at the `bvc`. The kick fires only when `Counter_MainLoop &
0x7F == 0` and both AIS bytes are zero, so this collision is rare in service —
but the same two-writer shape exists on every AIS-control write while the mod
is armed. Replays bit-for-bit identically.

**Accepted fix (decision record 2026-11-01): read-modify-write on the AIS byte
in the decel kick.** The test-time image patch replaces the four bytes at
$95AD (`adda #2; staa $95`) with a jump to free ROM at $D4FA. The cave performs
`bset $95,#$02` (one atomic read-modify-write), reloads A from
`DesiredNewAisPosition`, and jumps back to the existing `staa $0D` at $95B1,
preserving the kick's Current := Desired behavior. The gate above the patch site
has already proved the desired and current bytes are zero; if the ISR's +1
correction lands first, BSET produces 3 instead of overwriting it with 2. The
patch asserts the stock bytes and free cave before writing; no fixture or
checked-in binary is changed.

**Replay proof (`test_candidate6_scatter_ais_target_lost_to_decel_kick`):**

| Image | race verdict | captured AIS writes at the boundary | final DesiredNewAisPosition |
|---|---|---|---|
| stock | CONFIRMED | ISR correction 0→1; blind kick store 1→2 | 2 (correction lost), control = 3 |
| patched | CLEARED | ISR correction 0→1; atomic BSET 1→3; Current := 3 | 3 (correction preserved), control = 3 |

The same instruction-boundary edge is used for both images; the stock run is
still CONFIRMED and the patched run is CLEARED. The decoded write watch verifies
the writers and order, and the replay test asserts exact final values plus a
stock/patched byte diff limited to the $95AD site and $D4FA cave. The patched
trace's final `staa $0D` confirms Current tracks the resulting target. The
repro specifically proves the edge before the kick's RMW store; the second
lint-invisible idiom noted at L1944-1953 is not changed or promoted by this
repro.

**Playbook proof level: intended.** The measured stock golden check passes all five
pairs: `5 of 5 identical`, Python assembler, with only the standard checksum
bytes masked ($800C and $FF50). The golden gate assembles the unpatched source;
the replay separately proves that the derived image differs from stock only at
the $95AD site and $D4FA cave. Intended behavioral difference: the patched race
yields DesiredNewAisPosition = 3 rather than 2, retaining the ISR's +1 scatter
correction in the kicked target. The stock image remains unmodified, and its
confirmed replay remains in the same test.


## Candidate 7: DRBSerialMode (logger 0xFE handback vs the DRB poller's five whole-byte stores) - CLEARED

Added 2026-10-30 (interrupt-races 05). The triage feared that a stale
whole-byte `DRBSerialMode` store (the DRB poller's five `stab $be` sites,
$9DA2/$9DB8/$9DE0/$9DEB/$9DF0) landing after the logger's 0xFE handback
(`bclr $be,#$B0` at $9177, in the OC1 AIS-drive routine's serial block) would
resurrect the FastSerial/TestType bits and hang the logger-to-DRB handback.

**Cleared by structural exclusion, demonstrated dynamically.** The handback's
own gate (the `brclr $be,#$80` at $9158) and the poller's guard (the
`bitb #$C0` at $9D79) are complementary on the FastSerial bit:

- the handback only fires while FastSerial is set — exactly when the poller's
  guard early-exits and none of the five stores can execute;
- once the handback clears the byte, every poller read sees the cleared value,
  so no store can carry the cleared bits.

Walked on the board model with one 0xFE fed through the model's serial input
(`feed_serial`) and nine passes recorded: the bclr fired exactly once (0xB1 →
0x01, the counter bits kept), no poller store executed inside the handback
window (the first store lands ~2900 steps later), and no `DRBSerialMode` write
after the handback carried any of the cleared bits — the byte ends at 0x03
(counter ticking, mode bits clear). The five store addresses in the image match
the triage's exactly, and the walk replays bit-for-bit identically.

The triage's FastSerial-resurrection framing overstated the reachable harm: the
poller cannot touch the byte while the logger owns it, so the stale value it
could store is always the post-handback one. Diagnostic-session blast radius:
none demonstrated. Verdict: CLEARED (guard/gate mutual exclusion on
FastSerial), with the single-bit findings on this byte already benign.

## Candidate 8: Pulsewidth_PartThrottleEnrichment (start-to-run clear $BC59/$BC5B vs main's word stores $B950/$AAEC) - CONFIRMED (TransFuel store)

Added 2026-10-30 (interrupt-races 06; the second shared-state lint pass). The
same start-to-run block as candidate 5, two stores further down: after the
counter reset the ISR zeroes the PTE pulsewidth word ($BC59 `staa $7b`, $BC5B
`staa $7c`), while main stores its computed transient-fuel word in two places
($B950 std $7b in the TransFuel tail, $AAEC std $7b in the start calc).

Interleaving (captured, `candidate8_pte_clear_erased_by_stale_word`, raced at
the $B950 TransFuel store):

| step | context | pc | what | effect |
|---|---|---|---|---|
| 1 | main | $B94E | boundary | one instruction short of the std |
| 2 | IC1 | $B950 | dispatch | distributor falling edge, start-to-run |
| 3 | IC1 | $BC59 | `staa $7b` | the ISR's clear: HB 0x00 |
| 4 | IC1 | $BC5B | `staa $7c` | the ISR's clear: LB 0x00 |
| 5 | main | $B950 | `std $7b` | the stale word erases the clear: 0x1234 |

Control: the same edge after the std leaves 0x0000 as the final value. The
stale word is a forged register pair (0x1234) so the erased value is visible
regardless of what the cal computes at this state. Replays bit-for-bit
identically.

Real-world meaning: one transient-fuel recompute carries stale enrichment for
one 10.75 ms pass, once per start-to-run transition; the next recompute
overwrites it (self-healing). Document-only; the fix decision parks with the
owner (firmware out of scope). The $AAEC start-calc store shares the mechanism
and stays tagged until separately demonstrated.
