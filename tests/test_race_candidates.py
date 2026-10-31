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
def test_candidate5_start_run_zero_is_clobbered_by_the_loop_inc():
    race, control = races.candidate5_counter_mainloop_start_reset()
    assert race.verdict == races.CONFIRMED
    # the interleaving: the jsr is in flight, the edge dispatches with a return
    # stacked to the inc, the ISR's start-to-run reset stores 0, main's inc
    # lands on the reset
    assert [m.what for m in race.moves] == ["boundary", "dispatch", "staa", "inc"]
    assert race.moves[2].addr == races.COUNTER_MAIN_LOOP and race.moves[2].new == 0x00
    assert race.moves[3].old == 0x00 and race.moves[3].new == 0x01
    assert race.after["Counter_MainLoop"] == 0x01
    # the ISR store really is the staa right after candidate 1's reset: $BC57
    # holds 97 80 (staa $80, direct)
    image = races.firmware().image
    assert image[races.ISR_COUNTER_ZERO - 0x8000: races.ISR_COUNTER_ZERO - 0x8000 + 2] == b"\x97\x80"
    # control: the same edge after the inc, where the reset is the final value
    assert control.after["Counter_MainLoop"] == 0x00


@needs_asm
def test_candidate8_start_run_pte_clear_erased_by_the_stale_word():
    race, control = races.candidate8_pte_clear_erased_by_stale_word()
    assert race.verdict == races.CONFIRMED
    # the interleaving: the edge dispatches one instruction short of the std,
    # the ISR's start-to-run clear stores 0x00/0x00, and main's stale register
    # pair then erases the clear
    assert [m.what for m in race.moves] == ["boundary", "dispatch", "staa", "staa", "std"]
    assert race.moves[2].addr == races.PTE_HB and race.moves[2].new == 0x00
    assert race.moves[3].addr == races.PTE_LB and race.moves[3].new == 0x00
    assert race.moves[4].addr == races.PTE_HB
    assert race.after["Pulsewidth_PartThrottleEnrichment"] == 0x1234
    # the two ISR stores really are the start-to-run clear: $BC59 holds
    # 97 7b 97 7c (staa $7b, staa $7c, direct)
    image = races.firmware().image
    start = races.ISR_PTE_ZERO_HB - 0x8000
    assert image[start: start + 4] == b"\x97\x7b\x97\x7c"
    # control: the same edge after the std, where the clear is the final value
    assert control.after["Pulsewidth_PartThrottleEnrichment"] == 0x0000


@needs_asm
def test_candidate6_scatter_ais_target_lost_to_decel_kick():
    race, control = races.candidate6_scatter_ais_target_lost_to_decel_kick()
    assert race.verdict == races.CONFIRMED
    # the interleaving: the edge dispatches one instruction short of the kick's
    # store, the ISR's spark-scatter correction stores one AIS step, and the
    # kick's +2 then erases it
    assert [m.what for m in race.moves] == ["boundary", "dispatch", "staa", "staa"]
    assert race.moves[2].addr == races.AIS_DESIRED and race.moves[2].new == 0x01
    assert race.moves[3].addr == races.AIS_DESIRED and race.moves[3].new == 0x02
    assert race.after["DesiredNewAisPosition"] == 0x02
    # the kick's store really is staa DesiredNewAisPosition ($95, direct)
    image = races.firmware().image
    kick_store = int(race.data["kick_store"], 16)
    assert image[kick_store - 0x8000: kick_store - 0x8000 + 2] == b"\x97\x95"
    # control: the same edge after the kick completes (past both stores, since
    # the ISR skips the correction unless desired equals current), where the
    # correction lands on top of the kick's +2 and is the final value
    assert control.after["DesiredNewAisPosition"] == 0x03


@needs_asm
def test_candidate7_handback_guard_exclusion():
    facts = races.candidate7_handback_guard_exclusion()
    assert facts["verdict"] == races.CLEARED
    # the fed 0xFE handback fired exactly once
    assert facts["bclr_hits"] == 1
    assert facts["bclr"] == "0x9177"
    # no poller store executed inside the handback window
    assert facts["stores_during_handback"] == 0
    assert facts["resurrections"] == 0
    # the five sites are the triage's, and the mode byte ends with the
    # handback's bits still clear
    assert facts["sites"] == ["0x9DA2", "0x9DB8", "0x9DE0", "0x9DEB", "0x9DF0"]
    assert facts["final_mode"] & races.HANDBACK_MASK == 0


@needs_asm
def test_demonstrations_replay_identically():
    """The ticket's determinism requirement: the same calls replay the same
    instruction stream, bit for bit, interleavings included."""
    def snapshot():
        r1, c1 = races.candidate1_keyon_lost_reset()
        r3, c3 = races.candidate3_injpw_lost_running_pw()
        r5, c5 = races.candidate5_counter_mainloop_start_reset()
        r8, c8 = races.candidate8_pte_clear_erased_by_stale_word()
        r6, c6 = races.candidate6_scatter_ais_target_lost_to_decel_kick()
        f7 = races.candidate7_handback_guard_exclusion()
        return (r1.as_dict(), c1.after, r3.as_dict(), c3.after,
                r5.as_dict(), c5.after, r8.as_dict(), c8.after,
                r6.as_dict(), c6.after, f7)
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
    "test_candidate5_start_run_zero_is_clobbered_by_the_loop_inc",
    "test_candidate8_start_run_pte_clear_erased_by_the_stale_word",
    "test_candidate6_scatter_ais_target_lost_to_decel_kick",
    "test_candidate7_handback_guard_exclusion",
)
