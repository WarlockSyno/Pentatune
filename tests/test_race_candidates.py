"""The interrupt-race candidates the shared-state lint flagged, settled.

For each candidate flagged in T-SMEC v19 (ticket 01 in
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

Sanctioned fixes (decision record 2026-11-01): races 2 and 6 are ACCEPTED, and
each accepted repro now runs both ways - stock (the race reproduces, kept as
the proof of what the fix is for) and the patched image (it does not). Race 2
is fixed by a consistency check on the spark-cut pattern before use (a reload
gate at the rotation); race 6 by a read-modify-write on the AIS byte in the
decel kick. Races 1, 3, 5 and 8 are DEFERRED: their repros stay CONFIRMED and
nothing about them changes.
"""

import json
from pathlib import Path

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
    # Stock image is the repro proof: the race is real and its lost cuts match
    # the known consequence.
    stock_race, stock_control = races.candidate2_sparkcut_lost_reload()
    assert stock_race.verdict == races.CONFIRMED
    reload_stab = stock_race.moves[3]
    bset = stock_race.moves[5]
    assert reload_stab.what == "stab" and reload_stab.new != 0x28   # a fresh pattern
    assert bset.what == "bset" and bset.new == 0xFF                 # erased before use
    assert stock_race.after == {"Pattern_SparkCut": 0xFF,
                                "Counter_SparkCut": stock_race.moves[4].new}
    assert stock_race.after["Counter_SparkCut"] != 0
    assert stock_race.data["rotations"] == [0x02] * 4
    assert stock_control.data["rotations"].count(0x00) >= 2
    assert stock_race.data["rotations"] != stock_control.data["rotations"]
    assert stock_control.after["Pattern_SparkCut"] == reload_stab.new

    # The same interleave on a test-time-patched copy of the loaded image must
    # now reload the inconsistent pattern before using it, so no cut is lost.
    patch = races.SPARK_CUT_RELOAD_GATE
    fw = races.firmware()
    fixed = races.patched_image(patch)
    assert fixed != fw.image
    patched_race, patched_control = races.candidate2_sparkcut_lost_reload(fixed)
    assert patched_race.verdict == races.CLEARED
    assert patched_control.verdict == races.CONTROL
    assert patched_race.after["Pattern_SparkCut"] == 0xFF  # the Off pass still re-arms
    assert patched_race.data["rotations"].count(0x00) == stock_control.data["rotations"].count(0x00)
    assert patched_race.data["rotations"].count(0x02) == stock_control.data["rotations"].count(0x02)
    assert patched_race.data["rotations"] != [0x02] * 4
    # The fix restores the table-selected pattern's three cuts in four events.
    # Their phase is one event later than the control because the inconsistent
    # pattern is reloaded on the first event, exactly like the normal zero-count
    # reload path; the intended difference is listed in the proof report.
    assert patched_race.data["rotations"].count(0x00) == 3
    assert patched_race.data["rotations"].count(0x00) == patched_control.data["rotations"].count(0x00)
    assert len(patched_race.data["rotation_stores"]) >= 8
    assert all(v != 0xFF for a, v in patched_race.data["rotation_stores"]
               if a == races.PATTERN_SPARK_CUT)
    assert patch.stock == fw.image[patch.at - 0x8000:patch.at - 0x8000 + len(patch.stock)]
    assert fixed[patch.at - 0x8000:patch.at - 0x8000 + len(patch.site)] == patch.site
    assert fixed[patch.cave_at - 0x8000:patch.cave_at - 0x8000 + len(patch.cave)] == patch.cave
    # Only the intended site and cave bytes differ from stock.
    changed = {i for i, (a, b) in enumerate(zip(fw.image, fixed)) if a != b}
    intended = set(range(patch.at - 0x8000, patch.at - 0x8000 + len(patch.site)))
    intended |= set(range(patch.cave_at - 0x8000, patch.cave_at - 0x8000 + len(patch.cave)))
    assert changed <= intended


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
    # Stock image is the repro proof: the ISR's +1 scatter adjustment is lost
    # when main's blind store writes its +2 kick.
    stock_race, stock_control = races.candidate6_scatter_ais_target_lost_to_decel_kick()
    assert stock_race.verdict == races.CONFIRMED
    assert [m.what for m in stock_race.moves] == ["boundary", "dispatch", "staa", "staa"]
    assert stock_race.moves[2].addr == races.AIS_DESIRED and stock_race.moves[2].new == 0x01
    assert stock_race.moves[3].addr == races.AIS_DESIRED and stock_race.moves[3].new == 0x02
    assert stock_race.after["DesiredNewAisPosition"] == 0x02
    stock_store = int(stock_race.data["kick_store"], 16)
    image = races.firmware().image
    assert image[stock_store - 0x8000: stock_store - 0x8000 + 2] == b"\x97\x95"
    assert stock_control.after["DesiredNewAisPosition"] == 0x03

    # The same edge boundary on a test-time-patched copy of the loaded image
    # must preserve the ISR's correction in the decel-kick target.
    patch = races.AIS_KICK_RMW
    fixed = races.patched_image(patch)
    patched_race, patched_control = races.candidate6_scatter_ais_target_lost_to_decel_kick(fixed)
    assert patched_race.verdict == races.CLEARED
    assert patched_control.verdict == races.CONTROL
    assert [m.what for m in patched_race.moves] == ["boundary", "dispatch", "staa", "bset", "staa"]
    assert patched_race.moves[2].new == 0x01
    assert patched_race.moves[3].old == 0x01 and patched_race.moves[3].new == 0x03
    assert patched_race.moves[4].addr == races.AIS_CURRENT and patched_race.moves[4].new == 0x03
    assert patched_race.after["DesiredNewAisPosition"] == 0x03
    assert patched_control.after["DesiredNewAisPosition"] == 0x03
    assert patch.stock == image[patch.at - 0x8000:patch.at - 0x8000 + len(patch.stock)]
    assert fixed[patch.at - 0x8000:patch.at - 0x8000 + len(patch.site)] == patch.site
    assert fixed[patch.cave_at - 0x8000:patch.cave_at - 0x8000 + len(patch.cave)] == patch.cave
    assert patch.cave[:3] == b"\x14\x95\x02"  # bset DesiredNewAisPosition,#$02
    # Only the intended site and cave bytes differ from stock.
    changed = {i for i, (a, b) in enumerate(zip(image, fixed)) if a != b}
    intended = set(range(patch.at - 0x8000, patch.at - 0x8000 + len(patch.site)))
    intended |= set(range(patch.cave_at - 0x8000, patch.cave_at - 0x8000 + len(patch.cave)))
    assert changed <= intended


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
        r2, c2 = races.candidate2_sparkcut_lost_reload()
        r2p, c2p = races.candidate2_sparkcut_lost_reload(
            races.patched_image(races.SPARK_CUT_RELOAD_GATE))
        r3, c3 = races.candidate3_injpw_lost_running_pw()
        r5, c5 = races.candidate5_counter_mainloop_start_reset()
        r8, c8 = races.candidate8_pte_clear_erased_by_stale_word()
        r6, c6 = races.candidate6_scatter_ais_target_lost_to_decel_kick()
        r6p, c6p = races.candidate6_scatter_ais_target_lost_to_decel_kick(
            races.patched_image(races.AIS_KICK_RMW))
        f7 = races.candidate7_handback_guard_exclusion()
        return (r1.as_dict(), c1.after, r2.as_dict(), c2.after, r2p.as_dict(), c2p.after,
                r3.as_dict(), c3.after, r5.as_dict(), c5.after, r8.as_dict(), c8.after,
                r6.as_dict(), c6.after, r6p.as_dict(), c6p.after, f7)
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
    # The JSON sidecar on disk must carry the same promoted decisions, not only
    # the in-memory helper's verdicts.
    disk = json.loads(Path(races.__file__).with_name("lint_baseline_verdicts.json").read_text())
    assert disk["candidates"] == races.VERDICTS
    assert disk["candidates"][races.CANDIDATE_2] == races.CLEARED
    assert disk["candidates"][races.CANDIDATE_6] == races.CLEARED
    assert disk["candidates"][races.CANDIDATE_1] == races.CONFIRMED
    assert disk["candidates"][races.CANDIDATE_3] == races.CONFIRMED
    assert disk["candidates"][races.CANDIDATE_5] == races.CONFIRMED
    assert disk["candidates"][races.CANDIDATE_8] == races.CONFIRMED
    assert disk["verdicts"]["LaunchControl_MM|0xD337|Pattern_SparkCut|read-modify-write"]["verdict"] == races.CLEARED
    assert disk["verdicts"]["KickUpAisBy2DuringDecel_MM|0x95A7|DesiredNewAisPosition|read-modify-write"]["verdict"] == races.CLEARED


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
