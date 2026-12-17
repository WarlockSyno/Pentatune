"""Log-replay accuracy harness on a synthetic log and a stub emulator: no
private fixtures, no car data, no ASM (see tests/conftest.py on the
synth_twin mechanism). The fixture-backed twin is tests/test_replay_check.py.

Every expected number below is hand-computed from the invented channel scales
and the log values written in `steady_log`, not read back from the library.
"""
import pytest

from tsmec.emu.replay_check import (OLD_INJPW_FACTOR, OldLogError, UsageError,
                                    build_stimulus, correct_old_finadv,
                                    correct_old_injpw, emulator_limp_in,
                                    format_report, log_limp_in, main,
                                    replay_check, select_segment,
                                    volts_to_counts, eng_to_counts)
from tsmec.emu.scenarios import (AD_AMBIENT, AD_MAP, AD_TPS,
                                 REPLAY_IDLE_DURATION_MS,
                                 TPS_LEARNED_MINIMUM, Scenario,
                                 ScenarioResult, replay_idle)
from tsmec.logger.channels import Channel
from tsmec.logger.logfile import LogWriter


def chan(name, symbol, addr, unit, lo, hi, size=1, signed_scale=None):
    return Channel(name, symbol, addr, unit, lo, hi, size, lo, hi, signed_scale)


# Invented scales, shaped like the real ones: MAP psi and BARO psi are the
# MPScan tags, COOL the linear -40..260 degF coolant transfer, InjPW the
# 0.004 ms word, FINADV the signed 0.5 deg byte.
CHANNELS = {c.name: c for c in [
    chan("RPM", "EngineRpm_HB", 0x5D, "rpm", 0, 8192, 2),
    chan("MAP", "MapValue", 0x63, "psi", 0, 29, 1),
    chan("TPSV", "TpsVolts", 0x61, "V", 0, 5, 1),
    chan("COOL", "CoolantTemp", 0x64, "degF", -40, 260, 1),
    chan("BATV", "BatteryVolts", 0x66, "V", 0, 16, 1),
    chan("BARO", "BaroPressure", 0x0E, "psi", 10, 16, 1),
    chan("VEHSPD", "VehicleSpeed", 0x68, "mph", 0, 255, 1),
    chan("InjPW", "InjectorPulsewidth_HB", 0x5B, "mSec", 0, 262.14, 2),
    chan("FINADV", "FinalAdvanceActual", 0xD0, "deg", -64, 64, 1, signed_scale=0.5),
]}
# The Av* averages the logger stores on some channel sets: AvMAP is the word
# (256x the A/D byte), shaped like the ASM's AverageMAPValue tag.
AV_CHANNELS = dict(CHANNELS)
AV_CHANNELS["AvMAP"] = chan("AvMAP", "AverageMAPValue", 0x61, "psi", 0, 29, 2)
IDLE = Scenario(name="idle", duration_ms=800, rpm=[(0, 750)], mph=[(0, 30)])


def steady_log(path, *, old_scales=False):
    """A synthetic log: 5 s of ramp-down, then 20 s of steady 750 rpm idle at
    hand-picked values (MAPV 2.0 V -> 102 counts, TPSV 0.4 V -> 20, BATV
    12.8 V -> 204, COOL 194 degF -> 199, BARO 14.0 psi -> 170, MAP 11.6 psi,
    InjPW 2.0 ms, FINADV 16 deg). With `old_scales`, the outputs carry the
    pre-189cfa8 decodes instead (InjPW x 187.5, FINADV - 64)."""
    names = ["RPM", "MAPV", "TPSV", "COOL", "BATV", "BARO", "VEHSPD", "InjPW", "FINADV"]
    w = LogWriter(path, names, bin_sha256="", note="synthetic replay log")
    for i in range(250):
        t = i * 0.1
        ramp = 1200.0 - (1200.0 - 750.0) * min(t / 5.0, 1.0)
        rpm = ramp + (2.0 if i % 3 else -2.0)   # small ripple inside the steady stretch
        injpw, finadv = 2.0, 16.0
        if old_scales:
            injpw, finadv = 2.0 * OLD_INJPW_FACTOR, 16.0 - 64.0
        w.write(t, {"RPM": rpm, "MAPV": 2.0, "TPSV": 0.4, "COOL": 194.0, "BATV": 12.8,
                    "BARO": 14.0, "VEHSPD": 0.0, "InjPW": injpw, "FINADV": finadv})
    w.close()
    return path


def stub_run(inj_pw_raw=500, spark_adv_raw=32, rpm_raw=6000, map_counts=None,
             faults="", error=None, stop=False):
    """A stand-in for scenarios.run_scenario: 30 constant main-loop rows keyed
    off the scenario's own stimulus (500 raw = 2.0 ms, 32 raw = 16 deg, 6000
    raw = 750.06 rpm through the word scale)."""
    def run(sc, fw, **kw):
        assert fw is None and isinstance(sc, Scenario)
        res = ScenarioResult(name=sc.name)
        fed_map = sc.ad[AD_MAP][0][1] if map_counts is None else map_counts
        for i in range(30):
            res.rows.append({"loop": i, "t_us": i * 10750.0, "loop_us": 9000.0,
                             "stack_bytes": 20, "inj_pw_raw": inj_pw_raw,
                             "spark_adv_raw": spark_adv_raw, "rpm_raw": rpm_raw,
                             "map_raw": fed_map,
                             "baro_raw": sc.ad[AD_AMBIENT][0][1],
                             "fuel_cut": "", "outputs": "", "faults": faults})
            if faults:
                res.faults_seen.setdefault(faults.split("|")[0], res.rows[-1]["t_us"])
        res.error = error
        res.stop_hit = 1.0 if stop else None
        return res
    return run


# ------------------------------------------------------------------ log side
def test_steady_segment_skips_the_ramp(tmp_path):
    seg = select_segment([{"t": i * 0.1, "RPM": v} for i, v in
                          enumerate([1200 - 3 * i for i in range(50)] + [750.0] * 200)])
    assert len(seg) >= 150                      # the flat 750 rpm stretch, not the ramp
    assert all(abs(r["RPM"] - 750.0) < 1e-9 for r in seg)


def test_steady_segment_falls_back_to_the_whole_log():
    # Geometric, so even the shortest window's spread scales with its mean and
    # no window is ever steady (a linear ramp's tail is, at high rpm).
    rows = [{"t": i * 0.1, "RPM": 500.0 * 1.06 ** i} for i in range(50)]
    assert select_segment(rows) == rows


def test_segment_window_overrides_the_auto_pick(tmp_path):
    path = steady_log(tmp_path / "log.csv")
    from tsmec.logger.logfile import read_log
    seg = select_segment(read_log(path)[1], t_from=0.0, t_to=1.0)
    assert len(seg) == 11 and seg[0]["t"] == 0.0 and seg[-1]["t"] == 1.0


# -------------------------------------------------------------- stimulus side
def test_volts_and_channel_scales_convert_by_hand():
    assert volts_to_counts(2.0) == 102           # 2.0 / 5 * 255
    assert volts_to_counts(0.4) == 20            # 0.4 / 5 * 255 = 20.4
    assert eng_to_counts(CHANNELS["BATV"], 12.8) == 204   # 12.8 / 16 * 255
    assert eng_to_counts(CHANNELS["COOL"], 194.0) == 199  # (194 + 40) / 300 * 255
    assert eng_to_counts(CHANNELS["BARO"], 14.0) == 170   # (14 - 10) / 6 * 255
    assert eng_to_counts(CHANNELS["MAP"], 11.6) == 102    # 11.6 / 29 * 255
    with pytest.raises(UsageError):
        eng_to_counts(CHANNELS["FINADV"], 16.0)  # signed: never stimulus


def test_stimulus_from_the_steady_segment(tmp_path):
    from tsmec.logger.logfile import read_log
    seg = select_segment(read_log(steady_log(tmp_path / "log.csv"))[1])
    stim = build_stimulus(seg, CHANNELS)
    assert stim.rpm == pytest.approx(752.0)     # the ripple's median: 748, 752, 752
    assert stim.ad[AD_MAP] == 102 and stim.ad[AD_AMBIENT] == 170
    assert stim.counts == {"MAP": 102, "TPS": 20, "BATV": 204, "COOL": 199, "BARO": 170}
    assert any("MAPV" in n for n in stim.notes)
    assert stim.map_column == "MAPV" and stim.tps_column == "TPSV"


def test_map_psi_fallback_when_mapv_is_absent(tmp_path):
    path = tmp_path / "log.csv"
    names = ["RPM", "MAP", "TPSV", "COOL", "BATV", "BARO"]
    w = LogWriter(path, names)
    for i in range(30):
        w.write(i * 0.1, {"RPM": 750.0, "MAP": 11.6, "TPSV": 0.4, "COOL": 194.0,
                          "BATV": 12.8, "BARO": 14.0})
    w.close()
    from tsmec.logger.logfile import read_log
    stim = build_stimulus(select_segment(read_log(path)[1]), CHANNELS)
    assert stim.counts["MAP"] == 102             # 11.6 psi back through the cal's scale
    assert any("psi" in n for n in stim.notes)
    assert stim.map_column == "MAP"


def test_missing_channels_name_what_is_needed_and_the_override(tmp_path):
    path = tmp_path / "log.csv"
    w = LogWriter(path, ["RPM", "TPSV"])
    for i in range(30):
        w.write(i * 0.1, {"RPM": 750.0, "TPSV": 0.4})
    w.close()
    from tsmec.logger.logfile import read_log
    seg = select_segment(read_log(path)[1])
    with pytest.raises(UsageError) as e:
        build_stimulus(seg, CHANNELS)
    assert "MAPV" in str(e.value) and "COOL" in str(e.value) and "--cool-count" in str(e.value)


# ------------------------------------------------- AvTPS / AvMAP column fallbacks
# (ticket 28 follow-up: the car's warm log stores the averages, AvTPS/AvMAP,
# not TPSV/MAP psi -- the harness must accept them and say which it used.)
def test_avtps_fallback_when_tpsv_is_absent(tmp_path):
    path = tmp_path / "log.csv"
    w = LogWriter(path, ["RPM", "AvTPS", "MAPV", "COOL", "BATV", "BARO"])
    for i in range(30):
        w.write(i * 0.1, {"RPM": 750.0, "AvTPS": 0.35, "MAPV": 2.0, "COOL": 194.0,
                          "BATV": 12.8, "BARO": 14.0})
    w.close()
    from tsmec.logger.logfile import read_log
    stim = build_stimulus(select_segment(read_log(path)[1]), CHANNELS)
    assert stim.counts["TPS"] == 18              # 0.35 / 5 * 255 = 17.85
    assert stim.tps_column == "AvTPS"
    assert any("AvTPS" in n for n in stim.notes)   # the report says which column


def test_avtps_is_only_a_fallback_tpsv_wins_when_both_exist(tmp_path):
    path = tmp_path / "log.csv"
    w = LogWriter(path, ["RPM", "TPSV", "AvTPS", "MAPV", "COOL", "BATV", "BARO"])
    for i in range(30):
        w.write(i * 0.1, {"RPM": 750.0, "TPSV": 0.4, "AvTPS": 0.35, "MAPV": 2.0,
                          "COOL": 194.0, "BATV": 12.8, "BARO": 14.0})
    w.close()
    from tsmec.logger.logfile import read_log
    stim = build_stimulus(select_segment(read_log(path)[1]), CHANNELS)
    assert stim.counts["TPS"] == 20 and stim.tps_column == "TPSV"


def test_map_column_preference_is_avmap_then_mapv_then_map(tmp_path):
    from tsmec.logger.logfile import read_log
    # All three present: AvMAP wins (6.0 psi -> 13559 word -> >>8 = 52 counts).
    w = LogWriter(tmp_path / "all.csv", ["RPM", "AvMAP", "MAPV", "MAP", "TPSV", "COOL", "BATV", "BARO"])
    for i in range(30):
        w.write(i * 0.1, {"RPM": 750.0, "AvMAP": 6.0, "MAPV": 2.0, "MAP": 11.6, "TPSV": 0.4,
                          "COOL": 194.0, "BATV": 12.8, "BARO": 14.0})
    w.close()
    stim = build_stimulus(select_segment(read_log(tmp_path / "all.csv")[1]), AV_CHANNELS)
    assert stim.counts["MAP"] == 52
    assert stim.map_column == "AvMAP"
    assert any("AvMAP" in n for n in stim.notes)
    # MAPV + MAP, no AvMAP: MAPV wins.
    w = LogWriter(tmp_path / "mv.csv", ["RPM", "MAPV", "MAP", "TPSV", "COOL", "BATV", "BARO"])
    for i in range(30):
        w.write(i * 0.1, {"RPM": 750.0, "MAPV": 2.0, "MAP": 11.6, "TPSV": 0.4,
                          "COOL": 194.0, "BATV": 12.8, "BARO": 14.0})
    w.close()
    stim = build_stimulus(select_segment(read_log(tmp_path / "mv.csv")[1]), AV_CHANNELS)
    assert stim.counts["MAP"] == 102 and stim.map_column == "MAPV"
    # MAP psi only: back through the cal's scale.
    w = LogWriter(tmp_path / "psi.csv", ["RPM", "MAP", "TPSV", "COOL", "BATV", "BARO"])
    for i in range(30):
        w.write(i * 0.1, {"RPM": 750.0, "MAP": 11.6, "TPSV": 0.4,
                          "COOL": 194.0, "BATV": 12.8, "BARO": 14.0})
    w.close()
    stim = build_stimulus(select_segment(read_log(tmp_path / "psi.csv")[1]), AV_CHANNELS)
    assert stim.counts["MAP"] == 102 and stim.map_column == "MAP"


def test_tps_is_raised_to_the_learned_minimum(tmp_path):
    # 0.04 V -> 2 counts, below the 4-count minimum the firmware learns at
    # key-on: the harness clamps it up so the MapStuck limp-in reproduces the
    # car's idle instead of simulating a healthy throttle.
    path = tmp_path / "log.csv"
    w = LogWriter(path, ["RPM", "TPSV", "MAPV", "COOL", "BATV", "BARO"])
    for i in range(30):
        w.write(i * 0.1, {"RPM": 750.0, "TPSV": 0.04, "MAPV": 2.0, "COOL": 194.0,
                          "BATV": 12.8, "BARO": 14.0})
    w.close()
    from tsmec.logger.logfile import read_log
    stim = build_stimulus(select_segment(read_log(path)[1]), CHANNELS)
    assert stim.counts["TPS"] == TPS_LEARNED_MINIMUM == 4
    assert any("learned minimum" in n for n in stim.notes)


# ------------------------------------------------------------- emulator side
def test_replay_table_matches_the_stub_to_the_hand_computed_values(tmp_path):
    report = replay_check(steady_log(tmp_path / "log.csv"), IDLE, CHANNELS, None,
                          run=stub_run())
    assert report.invalid == []
    by = {c.channel: c for c in report.compares}
    assert {c.channel for c in report.compares} == {"InjPW", "FINADV", "RPM", "MAP", "BARO"}
    assert by["InjPW"].logged == pytest.approx(2.0)
    assert by["InjPW"].emulated == pytest.approx(500 * 0.004)
    assert by["FINADV"].logged == pytest.approx(16.0)
    assert by["FINADV"].emulated == pytest.approx(16.0)
    assert by["MAP"].logged == pytest.approx(11.6)
    assert by["MAP"].emulated == pytest.approx(102 / 255 * 29)
    assert by["BARO"].emulated == pytest.approx(14.0)
    assert by["RPM"].emulated == pytest.approx(6000 * 8192 / 65535, rel=1e-6)  # 750.06 rpm
    assert by["RPM"].logged == pytest.approx(752.0)   # the ripple's median: 748, 752, 752
    assert report.ok and report.exit_code == 0
    assert report.verdict == "valid"
    assert all("ok" in line.split()[-1] for line in format_report(report).splitlines()
               if line.startswith(("InjPW", "FINADV", "RPM", "MAP", "BARO")))


def test_medians_come_from_the_last_tail_rows(tmp_path):
    def run(sc, fw, **kw):
        res = stub_run()(sc, fw)
        for r in res.rows[:20]:
            r["inj_pw_raw"] = 250                # warm-up rows: 1.0 ms, must be ignored
        return res
    report = replay_check(steady_log(tmp_path / "log.csv"), IDLE, CHANNELS, None,
                          run=run, tail=10)
    by = {c.channel: c for c in report.compares}
    assert by["InjPW"].emulated == pytest.approx(2.0)   # last 10 rows only


def test_off_tolerance_verdict(tmp_path):
    report = replay_check(steady_log(tmp_path / "log.csv"), IDLE, CHANNELS, None,
                          run=stub_run(inj_pw_raw=1000))   # 4.0 ms vs 2.0 logged
    by = {c.channel: c for c in report.compares}
    assert not by["InjPW"].ok
    assert by["MAP"].ok                          # the other channels still pass
    assert not report.ok and report.exit_code == 1


def test_the_default_run_is_long_enough_to_settle(tmp_path):
    # 8 s (the ticket-28 note's settled idle), still overridable.
    seen = {}

    def run(sc, fw, **kw):
        seen["duration"] = sc.duration_ms
        return stub_run()(sc, fw)

    log = steady_log(tmp_path / "log.csv")
    replay_check(log, IDLE, CHANNELS, None, run=run)
    assert seen["duration"] == REPLAY_IDLE_DURATION_MS == 8000.0
    replay_check(log, IDLE, CHANNELS, None, run=run, duration_ms=500.0)
    assert seen["duration"] == 500.0


# ----------------------------------------------------------------- old scales
def test_old_scale_log_is_refused_then_corrected(tmp_path):
    path = steady_log(tmp_path / "old.csv", old_scales=True)
    with pytest.raises(OldLogError) as e:
        replay_check(path, IDLE, CHANNELS, None, run=stub_run())
    assert "--old-scales" in str(e.value)
    report = replay_check(path, IDLE, CHANNELS, None, run=stub_run(), old_scales=True)
    by = {c.channel: c for c in report.compares}
    assert by["InjPW"].logged == pytest.approx(2.0)   # 375 / 187.5 back to 2.0 ms
    assert by["FINADV"].logged == pytest.approx(correct_old_finadv(-48.0))  # (16 - 64) decoded
    assert correct_old_finadv(-48.0) == pytest.approx(15.9375)  # (-48 + 64) * 255/256
    assert correct_old_injpw(2.0 * OLD_INJPW_FACTOR) == pytest.approx(2.0)


def test_old_scales_flag_forces_the_correction_even_on_a_new_log(tmp_path):
    report = replay_check(steady_log(tmp_path / "log.csv"), IDLE, CHANNELS, None,
                          run=stub_run(), old_scales=True)   # force: divides a new-scale log too
    by = {c.channel: c for c in report.compares}
    assert by["InjPW"].logged == pytest.approx(2.0 / OLD_INJPW_FACTOR)   # 2.0 ms / 187.5


# -------------------------------------------------------------------- limp-in
# The car's own idle logs can be in the MapStuck limp-in (logged MAP pinned at
# the TPS-simulated floor while the sensor volts read higher, code 13 stored).
# The harness must recognise that on the log side, compare like with like when
# the emulator limps too, and keep "invalid" for exactly-one-side.
def floor_psi_log(path):
    """A steady idle log whose MAP psi column sits at the 32-count floor
    (3.639 psi on the invented scale), TPSV at the learned minimum."""
    w = LogWriter(path, ["RPM", "MAP", "TPSV", "COOL", "BATV", "BARO", "InjPW", "FINADV"])
    for i in range(30):
        w.write(i * 0.1, {"RPM": 750.0, "MAP": 32 / 255 * 29, "TPSV": 0.08, "COOL": 194.0,
                          "BATV": 12.8, "BARO": 14.0, "InjPW": 2.0, "FINADV": 16.0})
    w.close()
    return path


def test_log_limp_in_when_the_psi_column_disagrees_with_mapv(tmp_path):
    from tsmec.logger.logfile import read_log
    # MAPV says 102 counts, the psi column says 32: the log's MAP is the
    # TPS-simulated value, not the sensor's.
    w = LogWriter(tmp_path / "limp.csv", ["RPM", "MAPV", "MAP", "TPSV", "COOL", "BATV", "BARO"])
    for i in range(30):
        w.write(i * 0.1, {"RPM": 750.0, "MAPV": 2.0, "MAP": 32 / 255 * 29, "TPSV": 0.4,
                          "COOL": 194.0, "BATV": 12.8, "BARO": 14.0})
    w.close()
    seg = select_segment(read_log(tmp_path / "limp.csv")[1])
    stim = build_stimulus(seg, AV_CHANNELS)
    reason = log_limp_in(seg, stim)
    assert reason and "MAPV" in reason
    # A consistent log (MAP psi 11.6 -> 102 = MAPV 2.0 V) is not limp.
    seg = select_segment(read_log(steady_log(tmp_path / "ok.csv"))[1])
    assert log_limp_in(seg, build_stimulus(seg, CHANNELS)) is None


def test_log_limp_in_when_avmap_is_pinned_at_the_simulated_floor(tmp_path):
    from tsmec.logger.logfile import read_log
    w = LogWriter(tmp_path / "limp.csv", ["RPM", "AvMAP", "TPSV", "COOL", "BATV", "BARO"])
    for i in range(30):
        w.write(i * 0.1, {"RPM": 750.0, "AvMAP": 32 / 255 * 29, "TPSV": 0.08,
                          "COOL": 194.0, "BATV": 12.8, "BARO": 14.0})
    w.close()
    seg = select_segment(read_log(tmp_path / "limp.csv")[1])
    stim = build_stimulus(seg, AV_CHANNELS)
    assert stim.counts["MAP"] == 32
    reason = log_limp_in(seg, stim)
    assert reason and "floor" in reason


def test_log_limp_in_via_the_code_13_fault_registers(tmp_path):
    from tsmec.logger.logfile import read_log
    seg = select_segment(read_log(steady_log(tmp_path / "log.csv"))[1])
    stim = build_stimulus(seg, CHANNELS)
    assert log_limp_in(seg, stim, code13_indexes={35: 0x13}) is None   # registers not logged
    w = LogWriter(tmp_path / "c13.csv", ["RPM", "MAPV", "TPSV", "COOL", "BATV", "BARO", "ERS3"])
    for i in range(30):
        w.write(i * 0.1, {"RPM": 750.0, "MAPV": 2.0, "TPSV": 0.4, "COOL": 194.0,
                          "BATV": 12.8, "BARO": 14.0, "ERS3": 35.0})
    w.close()
    seg = select_segment(read_log(tmp_path / "c13.csv")[1])
    stim = build_stimulus(seg, CHANNELS)
    reason = log_limp_in(seg, stim, code13_indexes={35: 0x13})
    assert reason and "13" in reason
    assert log_limp_in(seg, stim, code13_indexes={36: 0x13}) is None   # a different index


def test_emulator_limp_in_from_the_map_landing_or_code_13(tmp_path):
    from tsmec.logger.logfile import read_log
    seg = select_segment(read_log(steady_log(tmp_path / "log.csv"))[1])
    stim = build_stimulus(seg, CHANNELS)

    def res_with(faults=(), map_raw=0):
        res = ScenarioResult(name="stub")
        for f in faults:
            res.faults_seen.setdefault(f, 0.0)
        return res

    reason = emulator_limp_in(res_with(), stim, {"MAP": 0x55})   # the latch default, not fed 102
    assert reason and "stuck-sensor" in reason
    reason = emulator_limp_in(res_with(faults=("13",)), stim, {"MAP": 102})   # landed, code 13
    assert reason and "13" in reason
    assert emulator_limp_in(res_with(), stim, {"MAP": 102}) is None


def test_both_in_limp_in_compares_and_stays_valid(tmp_path):
    report = replay_check(floor_psi_log(tmp_path / "log.csv"), IDLE, CHANNELS, None,
                          run=stub_run(faults="13", map_counts=33))   # the sim floor, 33
    by = {c.channel: c for c in report.compares}
    assert report.log_limp_in and report.emu_limp_in
    assert report.invalid == []
    assert report.verdict == "both in limp-in"
    assert report.exit_code == 0
    assert by["MAP"].ok      # the emulated limp-in MAP sits where the car's does
    assert "verdict: both in limp-in" in format_report(report)


def test_exactly_one_side_in_limp_in_stays_invalid(tmp_path):
    # Emulator only: a healthy log, an emulator that threw code 13.
    report = replay_check(steady_log(tmp_path / "log.csv"), IDLE, CHANNELS, None,
                          run=stub_run(faults="13", map_counts=0x55))
    assert report.invalid and any("emulator is in limp-in" in r for r in report.invalid)
    assert report.verdict == "invalid" and report.exit_code == 2
    # Log only: the log's MAP disagrees with its own MAPV volts, the emulator
    # is healthy (lands on the fed counts, no limp-in faults).
    w = LogWriter(tmp_path / "limp.csv", ["RPM", "MAPV", "MAP", "TPSV", "COOL", "BATV", "BARO"])
    for i in range(30):
        w.write(i * 0.1, {"RPM": 750.0, "MAPV": 2.0, "MAP": 32 / 255 * 29, "TPSV": 0.4,
                          "COOL": 194.0, "BATV": 12.8, "BARO": 14.0})
    w.close()
    report = replay_check(tmp_path / "limp.csv", IDLE, AV_CHANNELS, None,
                          run=stub_run())
    assert report.log_limp_in and not report.emu_limp_in
    assert report.invalid and any("LOG shows the car in limp-in" in r for r in report.invalid)
    assert report.verdict == "invalid" and report.exit_code == 2


def test_code_13_alone_on_a_healthy_log_is_still_invalid(tmp_path):
    # Code 13 is the limp-in marker, not a tolerated artifact: healthy log ->
    # exactly one side (the emulator) limp -> invalid, not valid.
    report = replay_check(steady_log(tmp_path / "log.csv"), IDLE, CHANNELS, None,
                          run=stub_run(faults="13"))
    assert report.invalid and report.exit_code == 2


# -------------------------------------------------------------------- validity
def test_fault_code_beyond_the_model_artifacts_marks_it_invalid(tmp_path):
    report = replay_check(steady_log(tmp_path / "log.csv"), IDLE, CHANNELS, None,
                          run=stub_run(faults="45"))
    assert report.invalid and any("limp-in" in r for r in report.invalid)
    assert report.exit_code == 2
    assert all("invalid" in line.split()[-1] for line in format_report(report).splitlines()
               if line.startswith(("InjPW", "FINADV", "RPM", "MAP", "BARO")))


def test_model_artifact_faults_alone_stay_valid(tmp_path):
    report = replay_check(steady_log(tmp_path / "log.csv"), IDLE, CHANNELS, None,
                          run=stub_run(faults="43"))
    assert report.invalid == [] and report.exit_code == 0


def test_map_not_landing_on_the_fed_counts_is_invalid(tmp_path):
    report = replay_check(steady_log(tmp_path / "log.csv"), IDLE, CHANNELS, None,
                          run=stub_run(map_counts=0x55))    # the latch default, not 102
    assert report.invalid and any("stuck-sensor" in r for r in report.invalid)
    assert report.exit_code == 2


def test_chip_escalation_is_invalid(tmp_path):
    report = replay_check(steady_log(tmp_path / "log.csv"), IDLE, CHANNELS, None,
                          run=stub_run(error="unknown opcode"))
    assert report.invalid and report.exit_code == 2


# ------------------------------------------------- replay_idle scenario builder
def test_replay_idle_builder_uses_the_real_distributor_and_constant_stimulus():
    sc = replay_idle(rpm=1254, mph=30, map_counts=34, tps_counts=2, battery_counts=215,
                     coolant_counts=0x90, ambient_counts=142)
    assert sc.dist_pulses == 4 and sc.dist_sync is True    # the real 4-blade distributor
    assert sc.duration_ms == REPLAY_IDLE_DURATION_MS == 8000.0
    assert sc.rpm == [(0, 1254)] and sc.mph == [(0, 30)]
    for points in sc.ad.values():
        assert len(points) == 1 and points[0][0] == 0      # every channel constant from t=0
    assert sc.ad[AD_MAP] == [(0, 34)]
    assert sc.ad[AD_TPS] == [(0, TPS_LEARNED_MINIMUM)]     # clamped up to the learned minimum


def test_replay_idle_builder_keeps_a_logged_tps_above_the_minimum():
    assert replay_idle(rpm=750, tps_counts=30).ad[AD_TPS] == [(0, 30)]


# ------------------------------------------------------------------------ CLI
def test_cli_end_to_end(tmp_path, capsys):
    log = steady_log(tmp_path / "log.csv")
    code = main([str(tmp_path / "fake.asm"), str(tmp_path / "fake.mpt"), str(log)],
                run=stub_run(), build_fw=lambda asm, cal: None,
                channels=CHANNELS, idle=IDLE)
    out = capsys.readouterr().out
    assert code == 0
    assert "channel" in out and "InjPW" in out and "verdict" in out
    assert "MAP fed from the MAPV column" in out


def test_cli_usage_error_exit(tmp_path, capsys):
    path = tmp_path / "log.csv"
    w = LogWriter(path, ["RPM"])
    for i in range(30):
        w.write(i * 0.1, {"RPM": 750.0})
    w.close()
    code = main([str(tmp_path / "a.asm"), str(tmp_path / "a.mpt"), str(path)],
                run=stub_run(), build_fw=lambda asm, cal: None,
                channels=CHANNELS, idle=IDLE)
    assert code == 3
    assert "missing needed channel" in capsys.readouterr().err


def test_cli_bad_tol_spec(tmp_path, capsys):
    log = steady_log(tmp_path / "log.csv")
    code = main([str(tmp_path / "a.asm"), str(tmp_path / "a.mpt"), str(log),
                 "--tol", "Nope=1"], run=stub_run(), build_fw=lambda asm, cal: None,
                channels=CHANNELS, idle=IDLE)
    assert code == 3
    assert "CHANNEL=ABS" in capsys.readouterr().err


def test_cli_tol_override(tmp_path, capsys):
    log = steady_log(tmp_path / "log.csv")
    code = main([str(tmp_path / "a.asm"), str(tmp_path / "a.mpt"), str(log),
                 "--tol", "FINADV=0.5"], run=stub_run(spark_adv_raw=34),
                build_fw=lambda asm, cal: None, channels=CHANNELS, idle=IDLE)
    out = capsys.readouterr().out
    # 17 deg emulated vs 16 logged: abs 1.0 is inside the default 5 deg, so the
    # override is what flips the verdict (FINADV has no percent leg).
    assert code == 1
    assert "FINADV abs 0.5" in out
    assert any(line.startswith("FINADV") and line.rstrip().endswith("OFF")
               for line in out.splitlines())
