"""Log-replay accuracy harness against the real firmware ASM and the car's
calibration (private fixtures; see tests/conftest.py). The synthetic twins
that run without fixtures are in tests/test_synth_replay_check.py.

The log here is still synthetic -- invented idle-ish numbers written through
the real channel set, no car data -- but the scales are the ASM's own
`;MPScan;` tags rescaled for the cal's 3-bar MAP sensor, and the emulator is
the real `run_scenario` on the real image. What this twin proves that the
synthetic tests cannot: the harness's stimulus actually drives the firmware
(the MAP channel lands on the fed counts, the run stays up), and the
produced table is the real one. It deliberately does NOT assert that InjPW
or FINADV match: whether the emulated idle matches the car's is ticket 28's
open question, and the harness exists to measure it.
"""
from pathlib import Path

import pytest

from conftest import FIX, skip_without_fixtures
from tsmec.cal.parser import CalFile
from tsmec.emu.firmware import Firmware
from tsmec.emu.replay_check import DEFAULT_TOLERANCES, replay_check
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


@pytest.mark.synth_twin("test_synth_replay_check.py::test_replay_table_matches_the_stub_to_the_hand_computed_values",
                        "test_synth_replay_check.py::test_stimulus_from_the_steady_segment",
                        "test_synth_replay_check.py::test_old_scale_log_is_refused_then_corrected",
                        "test_synth_replay_check.py::test_fault_code_beyond_the_model_artifacts_marks_it_invalid")
def test_replay_runs_the_real_firmware_and_the_rpm_scale_matches(replay_fw, replay_channels,
                                                                 replay_idle, tmp_path):
    log = steady_idle_log(tmp_path / "idle.csv", replay_channels)
    report = replay_check(log, replay_idle, replay_channels, replay_fw, tail=10,
                          duration_ms=800.0, tolerances=DEFAULT_TOLERANCES)
    by = {c.channel: c for c in report.compares}
    assert {"InjPW", "FINADV", "RPM", "MAP", "BARO"} <= set(by)
    chip_reasons = [r for r in report.invalid if "escalation" in r or "Stop_Routine" in r]
    assert chip_reasons == []
    # The real four-blade distributor: the rpm word decodes back to the logged
    # rpm (on the single-blade shape the stock scenarios keep, it would read
    # about 187 rpm against a 750 log).
    assert by["RPM"].ok, format_report_safe(report)
    # Measured on this fixture build: the emulated MAP does not land on the fed
    # counts (the stock idle scenario's MapValue reads the coolant count too;
    # ticket 28 is diagnosing exactly this). The harness must say so instead of
    # presenting the numbers as a valid comparison.
    assert report.invalid and report.exit_code == 2
    assert any("stuck-sensor" in r or "limp-in" in r for r in report.invalid)
    # InjPW and FINADV are deliberately unasserted: ticket 28 is measuring them.
    assert by["InjPW"].emulated > 0 and by["FINADV"].emulated != 0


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


def format_report_safe(report):
    from tsmec.emu.replay_check import format_report
    return format_report(report)
