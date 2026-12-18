"""Log-replay accuracy harness against the real firmware ASM and the car's
calibration (private fixtures; see tests/conftest.py). The synthetic twins
that run without fixtures are in tests/test_synth_replay_check.py.

The log here is still synthetic -- invented idle-ish numbers written through
the real channel set, no car data -- but the scales are the ASM's own
`;MPScan;` tags rescaled for the cal's 3-bar MAP sensor, and the emulator is
the real `run_scenario` on the real image. What these twins prove that the
synthetic tests cannot: the harness's stimulus actually drives the firmware
(the MAP channel lands on the fed counts or limps in exactly like the ticket-28
trace note measured), the produced table is the real one, and the replay_idle
builder reproduces the car's limp-in idle on the real image. InjPW and FINADV
are deliberately NOT asserted to match: the remaining ~1.4x pulsewidth gap is
ticket 28's open question, and the harness exists to measure it.
"""
from pathlib import Path

import pytest

from conftest import FIX, skip_without_fixtures
from tsmec.cal.parser import CalFile
from tsmec.emu.firmware import Firmware
from tsmec.emu.replay_check import DEFAULT_TOLERANCES, replay_check
from tsmec.emu.scenarios import run_scenario
from tsmec.logger.channels import load_channels
from tsmec.logger.logfile import LogWriter

ASM = FIX / "T-SMEC_v19.asm"
CAL = FIX / "car_3bar.mpt"


@pytest.fixture(scope="module")
def replay_fw():
    skip_without_fixtures("T-SMEC_v19.asm", "car_3bar.mpt")
    return Firmware(ASM, CalFile.load(CAL))


@pytest.fixture(scope="module")
def replay_channels():
    skip_without_fixtures("T-SMEC_v19.asm", "car_3bar.mpt")
    return {c.name: c for c in load_channels(ASM, CalFile.load(CAL).map_bar)}


@pytest.fixture
def replay_idle():
    skip_without_fixtures("T-SMEC_v19.asm", "car_3bar.mpt")
    from tsmec.emu.scenarios import default_scenarios
    return {s.name: s for s in default_scenarios(CalFile.load(CAL))}["idle"]


def steady_idle_log(path: Path, channels: dict) -> Path:
    """A synthetic steady idle segment in the real channels' engineering
    units (MAP psi on the cal's 3-bar scale, decoded the same way a real log
    would be). Warm 194 degF, 13.8 V, 2.0 ms, 16 deg."""
    names = ["RPM", "MAP", "TPSV", "COOL", "BATV", "BARO", "InjPW", "FINADV"]
    w = LogWriter(path, names, bin_sha256="", note="synthetic steady idle")
    map_psi = channels["MAP"].to_eng(68)         # a plausible idle vacuum count
    for i in range(30):
        w.write(i * 0.1, {"RPM": 750.0, "MAP": map_psi, "TPSV": 0.4, "COOL": 194.0,
                          "BATV": 13.8, "BARO": 14.0, "InjPW": 2.0, "FINADV": 16.0})
    w.close()
    return path


def limp_idle_log(path: Path, channels: dict) -> Path:
    """The car's actual idle state (ticket 25/28): the MapStuck limp-in, with
    the logged MAP pinned at the 32-count TPS-simulated floor and TPS at the
    learned minimum -- invented values, the car's shape."""
    names = ["RPM", "MAP", "TPSV", "COOL", "BATV", "BARO", "InjPW", "FINADV"]
    w = LogWriter(path, names, bin_sha256="", note="synthetic limp-in idle")
    for i in range(30):
        w.write(i * 0.1, {"RPM": 750.0, "MAP": channels["MAP"].to_eng(32), "TPSV": 0.08,
                          "COOL": 194.0, "BATV": 13.8, "BARO": 14.0,
                          "InjPW": 2.0, "FINADV": 16.0})
    w.close()
    return path


@pytest.mark.synth_twin("test_synth_replay_check.py::test_replay_table_matches_the_stub_to_the_hand_computed_values",
                        "test_synth_replay_check.py::test_stimulus_from_the_steady_segment",
                        "test_synth_replay_check.py::test_old_scale_log_is_refused_then_corrected",
                        "test_synth_replay_check.py::test_fault_code_beyond_the_model_artifacts_marks_it_invalid",
                        "test_synth_replay_check.py::test_both_in_limp_in_compares_and_stays_valid",
                        "test_synth_replay_check.py::test_exactly_one_side_in_limp_in_stays_invalid",
                        "test_synth_replay_check.py::test_the_default_run_is_long_enough_to_settle")
@pytest.mark.slow      # a near-real-time emulator replay of the real idle log, ~30 s (#56)
def test_replay_of_a_limp_in_idle_log_compares_anyway(replay_fw, replay_channels,
                                                      replay_idle, tmp_path):
    """The car's idle log IS in the MapStuck limp-in (logged MAP at the 32-count
    TPS-simulated floor, code 13 stored). Fed the same floor counts with TPS at
    the learned minimum, the firmware limps the same way (simulated MAP 33
    against the car's 32) and throws code 13 -- so the harness must report
    'both in limp-in' and compare the MAP instead of declaring the run invalid."""
    log = limp_idle_log(tmp_path / "idle.csv", replay_channels)
    report = replay_check(log, replay_idle, replay_channels, replay_fw, tail=10,
                          tolerances=DEFAULT_TOLERANCES)
    by = {c.channel: c for c in report.compares}
    assert {"InjPW", "FINADV", "RPM", "MAP", "BARO"} <= set(by)
    chip_reasons = [r for r in report.invalid if "escalation" in r or "Stop_Routine" in r]
    assert chip_reasons == []
    # Both sides recognised as limp-in, and the comparison kept.
    assert report.log_limp_in and report.emu_limp_in
    assert report.verdict == "both in limp-in"
    assert report.invalid == []
    # The rpm word decodes back to the logged rpm, and the emulated limp-in MAP
    # sits where the car's does.
    assert by["RPM"].ok, report.invalid
    assert by["MAP"].ok, report.invalid
    # InjPW and FINADV remain OFF (the ticket-28 gap) but nothing is invalid:
    # exit 1, not 2.
    assert report.exit_code == 1


@pytest.mark.synth_twin("test_synth_replay_check.py::test_avtps_fallback_when_tpsv_is_absent",
                        "test_synth_replay_check.py::test_map_column_preference_is_avmap_then_mapv_then_map")
@pytest.mark.needs_fixtures("T-SMEC_v19.asm", "car_3bar.mpt")
def test_av_map_columns_exist_and_replay_as_stimulus(replay_channels, tmp_path):
    """The real channel set carries the AvTPS/AvMAP averages some logs store
    instead of TPSV/MAPV -- a warm-log-shaped CSV (no TPSV, no MAP psi) must
    build a stimulus, and the report must name the columns it used."""
    assert "AvTPS" in replay_channels and "AvMAP" in replay_channels
    names = ["RPM", "AvMAP", "AvTPS", "COOL", "BATV", "BARO"]
    w = LogWriter(tmp_path / "warm.csv", names, bin_sha256="", note="synthetic warm log")
    avmap_psi = replay_channels["AvMAP"].to_eng(41 << 8)     # 41 A/D counts, word scale
    for i in range(30):
        w.write(i * 0.1, {"RPM": 750.0, "AvMAP": avmap_psi, "AvTPS": 0.4, "COOL": 194.0,
                          "BATV": 13.8, "BARO": 14.0})
    w.close()
    from tsmec.emu.replay_check import build_stimulus
    from tsmec.logger.logfile import read_log
    from tsmec.emu.replay_check import select_segment
    stim = build_stimulus(select_segment(read_log(tmp_path / "warm.csv")[1]), replay_channels)
    assert stim.tps_column == "AvTPS" and stim.map_column == "AvMAP"
    assert stim.counts["TPS"] == 20 and stim.counts["MAP"] == 41
    assert any("AvTPS" in n for n in stim.notes) and any("AvMAP" in n for n in stim.notes)


@pytest.mark.synth_twin("test_synth_replay_check.py::test_replay_idle_builder_uses_the_real_distributor_and_constant_stimulus",
                        "test_synth_replay_check.py::test_replay_idle_builder_keeps_a_logged_tps_above_the_minimum")
@pytest.mark.needs_fixtures("T-SMEC_v19.asm", "car_3bar.mpt")
@pytest.mark.slow      # a near-real-time replay driving the real image to idle, ~20 s (#56)
def test_replay_idle_drives_the_real_firmware_to_the_trace_note_idle(replay_fw):
    """The ticket-28 trace note's smallest working stimulus, through the
    replay_idle builder, on the real image: map 33 (the car's limp-in 32),
    inj 750 raw (the car ~635 -- the open gap), spark 2 (the car's warm value),
    faults including the car's stored pair 24|13."""
    from tsmec.emu.scenarios import replay_idle
    sc = replay_idle(rpm=1370, mph=30, map_counts=41, tps_counts=4, battery_counts=215,
                     coolant_counts=0x90, ambient_counts=49)
    assert sc.duration_ms == 8000.0
    r = run_scenario(sc, replay_fw)
    last = r.rows[-1]
    assert last["map_raw"] == 33
    assert last["spark_adv_raw"] == 2
    assert {"24", "13"} <= set(r.fault_codes)
    assert 700 <= last["inj_pw_raw"] <= 800
    assert last["baro_raw"] == 49      # the key-on baro read samples the MAP channel


@pytest.mark.synth_twin("test_synth_replay_check.py::test_old_scale_log_is_refused_then_corrected")
def test_replay_refuses_an_old_scale_log_on_the_real_scales(replay_fw, replay_channels,
                                                            replay_idle, tmp_path):
    from tsmec.emu.replay_check import OldLogError
    log = tmp_path / "old.csv"
    w = LogWriter(log, ["RPM", "MAP", "TPSV", "COOL", "BATV", "BARO", "InjPW", "FINADV"])
    map_psi = replay_channels["MAP"].to_eng(68)
    for i in range(30):
        w.write(i * 0.1, {"RPM": 750.0, "MAP": map_psi, "TPSV": 0.4, "COOL": 194.0,
                          "BATV": 13.8, "BARO": 14.0, "InjPW": 375.0, "FINADV": -48.0})
    w.close()
    with pytest.raises(OldLogError):
        replay_check(log, replay_idle, replay_channels, replay_fw)
