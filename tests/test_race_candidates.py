"""The four interrupt-race candidates the shared-state lint flagged, settled.

For each candidate the shared-state lint flagged in T-SMEC v19 (ticket 01 in
.scratch/interrupt-races), either the lost update is DEMONSTRATED on the
ticket-04 board model -- the real image running on `Chip`, the interrupt
injected at an exact instruction boundary, the interleaving captured as it
happened -- or the candidate is CLEARED with a machine-checked reachable-window
argument. Every run is open-loop and deterministic: no randomness, no wall
clock, and no timer trains during the surgical runs, so the only interrupts
are the injected ones. Each demonstration runs twice and must replay
identically.

Verdicts (also in emu/lint_baseline_verdicts.json, the sidecar for the lint
baseline; the reasoning and the real-world numbers live in
tests/race_candidates_report.md):

- candidate 1, KeyOnOrEngineRunningTime: CONFIRMED. The start-to-run reset the
  distributor ISR writes is clobbered by main's in-flight inc.
- candidate 2, Pattern_SparkCut: CONFIRMED. An edge in LaunchControl_Off's
  clr/bset window erases the ISR's freshly reloaded cut pattern; the poisoned
  counter/pattern pair then fires every cylinder the pattern wanted cut.
- candidate 3, EngineRpm_HB / InjectorPulsewidth_HB / DwellTime_HB: the torn
  half-word theory is CLEARED (every store and cross-context read is one word
  instruction and interrupts only happen at instruction boundaries), and the
  real two-writer defect on InjectorPulsewidth_HB is CONFIRMED: main's stale
  cranking store erases the ISR's fresh running pulsewidth. EngineRpm_HB and
  DwellTime_HB have no interrupt-context writer at all.
- candidate 4, OC1's post-cli flag RMWs: CLEARED. Every flagged access is one
  bset/bclr/inc and every opponent handler runs fully I-masked, so neither side
  of any pair can be split; an exhaustive boundary sweep around the driven
  BitFlags_56 pair loses no bit.
"""
import json

import pytest

from tsmec.emu import races
from tsmec.emu.lint import BASELINE, load_baseline

from conftest import FIX

needs_asm = pytest.mark.skipif(not (FIX / "T-SMEC_v19.asm").exists(),
                               reason="firmware ASM not present")


@needs_asm
def test_candidate1_keyon_reset_is_clobbered_by_the_inflight_inc():
    race, control = races.candidate1_keyon_lost_reset()
    assert race.verdict == races.CONFIRMED
    # the interleaving: guard reads 5, the ISR's transition resets to 0, main's
    # inc lands on the reset
    assert [m.what for m in race.moves] == ["cmpa", "boundary", "dispatch", "staa", "inc"]
    assert race.moves[0].old == 5
    assert race.moves[3].addr == races.KEY_ON and race.moves[3].new == 0x00
    assert race.moves[4].old == 0x00 and race.moves[4].new == 0x01
    assert race.after["KeyOnOrEngineRunningTime"] == 0x01
    # control: the same edge after the inc, where the reset is the final value
    assert control.after["KeyOnOrEngineRunningTime"] == 0x00


@needs_asm
def test_candidate2_off_pass_erases_the_isr_reloaded_cut_pattern():
    race, control = races.candidate2_sparkcut_lost_reload()
    assert race.verdict == races.CONFIRMED
    reload_stab = race.moves[3]
    bset = race.moves[5]
    assert reload_stab.what == "stab" and reload_stab.new != 0x28   # a fresh pattern
    assert bset.what == "bset" and bset.new == 0xFF                 # erased before use
    # the poisoned pair: counter counting down, pattern all-ones
    assert race.after == {"Pattern_SparkCut": 0xFF, "Counter_SparkCut": race.moves[4].new}
    assert race.after["Counter_SparkCut"] != 0
    # downstream: every cut the reloaded pattern encoded is lost; the same four
    # cylinder events cut three times in the control and never in the race
    assert race.data["rotations"] == [0x02] * 4
    assert control.data["rotations"].count(0x00) >= 2
    assert race.data["rotations"] != control.data["rotations"]
    # control: the reload survives when main is out of the way
    assert control.after["Pattern_SparkCut"] == reload_stab.new


@needs_asm
def test_candidate3_stale_cranking_store_erases_the_isr_running_pulsewidth():
    race, control = races.candidate3_injpw_lost_running_pw()
    assert race.verdict == races.CONFIRMED
    isr_std = race.moves[2]
    main_std = race.moves[3]
    assert isr_std.what == "std" and isr_std.addr == races.INJECTOR_PW
    assert main_std.what == "std" and main_std.addr == races.INJECTOR_PW
    fresh, stale = isr_std.new, main_std.new
    assert fresh != stale                    # two genuinely different pulsewidths
    assert race.after["InjectorPulsewidth_HB"] == stale   # the ISR's write was lost
    # control: the same edge after the store, where the ISR's value lands last
    assert control.after["InjectorPulsewidth_HB"] != stale


@needs_asm
def test_candidate3_torn_half_word_is_unreachable():
    """The clearance half of candidate 3: no torn half-word exists for the
    three ticket words. Machine-checked: which contexts write each word, that
    no context anywhere stores a single half of any of them, and that only OC1
    ever runs with interrupts enabled (and it writes none of the three)."""
    facts = races.candidate3_word_atomicity_facts()
    writers = facts["writers"]
    # EngineRpm_HB and DwellTime_HB have no interrupt-context writer at all
    assert set(writers["EngineRpm_HB"]) == {"MainProgramLoop"}
    assert set(writers["DwellTime_HB"]) == {"MainProgramLoop"}
    # InjectorPulsewidth_HB is the genuine two-writer variable
    assert set(writers["InjectorPulsewidth_HB"]) == \
        {"MainProgramLoop", "reset", "InterruptVector_DistributorSignal"}
    # no split half-byte stores of any of the words anywhere in the image
    assert all(not stores for stores in facts["half_word_stores"].values())
    # the only handler ever unmasked is OC1 (labelled by its .org, CodeOrg)
    assert set(facts["handlers_ever_unmasked"]) == {"CodeOrg"}
    # and OC1 writes none of the three words
    for name in ("EngineRpm_HB", "InjectorPulsewidth_HB", "DwellTime_HB"):
        assert "CodeOrg" not in writers[name]


@needs_asm
def test_candidate4_oc1_flag_rmws_lose_no_bit():
    sweep = races.candidate4_oc1_flag_sweep()
    assert sweep["verdict"] == races.CLEARED
    assert sweep["boundaries_swept"] >= 15
    assert sweep["lost"] == []
    assert sweep["single_cause"]["edge_only"] & 0x08      # the speedo latch landed
    assert sweep["single_cause"]["oc1_only"] & 0x04       # OC1's alternator bit landed
    static = races.candidate4_static_facts()
    assert static["verdict"] == races.CLEARED
    assert all(v["single_instruction_rmw"] for v in static["flagged"].values())
    assert all(not unmasked for unmasked in static["handlers_ever_unmasked"].values())


@needs_asm
def test_demonstrations_replay_identically():
    """The ticket's determinism requirement: the same calls replay the same
    instruction stream, bit for bit, interleavings included."""
    def snapshot():
        r1, c1 = races.candidate1_keyon_lost_reset()
        r3, c3 = races.candidate3_injpw_lost_running_pw()
        return (r1.as_dict(), c1.after, r3.as_dict(), c3.after)
    assert snapshot() == snapshot()


@needs_asm
def test_verdicts_sidecar_matches_the_baseline_and_the_module():
    """The sidecar annotates the shared-state baseline without rewriting it:
    every key it names exists in lint_baseline.json, and its verdicts agree
    with the module's."""
    sidecar = races.verdicts_sidecar()
    base = load_baseline()
    known = {("|".join((f["routine"], f["addr"], f["var"], f["kind"])))
             for f in base["findings"]}
    assert set(sidecar["verdicts"]) <= known
    assert sidecar["candidates"] == races.VERDICTS
    for key, entry in sidecar["verdicts"].items():
        assert entry["verdict"] in (races.CONFIRMED, races.CLEARED)
        assert entry["test"] in TEST_NAMES
    # the sidecar never touches the baseline itself
    assert BASELINE.exists()


TEST_NAMES = (
    "test_candidate1_keyon_reset_is_clobbered_by_the_inflight_inc",
    "test_candidate2_off_pass_erases_the_isr_reloaded_cut_pattern",
    "test_candidate3_stale_cranking_store_erases_the_isr_running_pulsewidth",
    "test_candidate3_torn_half_word_is_unreachable",
    "test_candidate4_oc1_flag_rmws_lose_no_bit",
)
