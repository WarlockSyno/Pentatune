"""Watchdog, wastegate and knock tuning, snapshots, dyno, wideband."""
import json
import time

import pytest

from tsmec.analysis import dyno
from tsmec.cal import curves, history
from tsmec.cal.boost import WastegateTune
from tsmec.cal.knock import KnockAdvisor
from tsmec.cal.parser import CalFile
from tsmec.logger import wideband
from tsmec.logger.watchdog import Limits, Watchdog, injector_duty


@pytest.mark.synth_twin("test_synth_features.py::test_watchdog_needs_hold_and_repeats_slowly")
def test_watchdog_needs_hold_and_repeats_slowly(car_mpt):
    cal = CalFile.load(car_mpt)
    lim = Limits.from_cal(cal)
    assert lim.overboost_psi == pytest.approx(cal.value("MPSHFT"))
    w = Watchdog(lim)
    over = {"MAP": 14.7 + lim.overboost_psi + 2, "BARO": 14.7, "AFRatio": 11.5}
    assert w.check(over, 0.0) == [] and w.check(over, 0.1) == []
    a = w.check(over, 0.2)
    assert [x.kind for x in a] == ["overboost"]
    assert w.check(over, 1.0) == []              # repeat_s not up yet
    assert [x.kind for x in w.check(over, 6.0)] == ["overboost"]
    w2 = Watchdog(Limits(hold=1))
    kinds = {x.kind for x in w2.check({"MAP": 25, "BARO": 14.7, "WBAFR": 13.5, "AFRatio": 11, "RT2": 4,
                                       "COOL": 240, "RPM": 6000, "InjPW": 20}, 0)}
    assert kinds == {"lean", "knock", "coolant", "idc"}   # 10.3 psi < 20: no overboost; WBAFR wins over AFRatio
    assert injector_duty({"RPM": 6000, "InjPW": 10}) == pytest.approx(100.0)   # 10 ms at 6000 rpm, batch fire


def _wot(target, boost, rpm=4500, n=20):
    rows = [{"TPSV": 4.6, "RPM": rpm, "MAP": 14.7 + boost, "BARO": 14.7, "BSTT": target} for _ in range(n)]
    return [{"TPSV": 1.0}] + rows


def test_wastegate_tune_raises_duty_where_boost_is_short(car_mpt):
    cal = CalFile.load(car_mpt)
    t = cal.by_name["DCWOT"]
    before = curves.points(t)
    target = t.xaxis.to_eng(before[2][0])
    wg = WastegateTune(cal)
    assert wg.direction == 1
    for r in _wot(target, target - 2):
        wg.feed(r)
    assert [p.point for p in wg.ready()] == [2]
    assert wg.change(wg.points[2]) == pytest.approx(3.0)
    assert wg.apply() == 1
    after = curves.points(t)
    assert after[2][1] > before[2][1] and after[1] == before[1]
    assert not curves.slope_mismatches(t)
    cal.undo()
    assert curves.points(t) == before


def test_wastegate_tune_respects_inverted_table(car_mpt):
    cal = CalFile.load(car_mpt)
    wg = WastegateTune(cal, "T2DCWOT")
    assert wg.direction == -1
    tgt = wg.points[1].target_psi
    for r in _wot(tgt, tgt + 4):     # overshoot -> more duty on an inverted table
        wg.feed(r)
    assert wg.change(wg.points[1]) == pytest.approx(5.0)   # capped


def test_knock_pulls_timing_at_the_knocking_point(car_mpt):
    cal = CalFile.load(car_mpt)
    k = KnockAdvisor(cal)
    p = k.points["WOTMAP"][3]
    for v in (1.5, 3.0, 2.0):
        k.feed({"TPSV": 4.6, "RPM": 5000, "MAP": 14.7 + p.map_psi, "BARO": 14.7, "RT3": v})
    k.feed({"TPSV": 4.6, "MAP": 20, "RT1": 0.5})        # below min_knock
    s = k.suggestions()
    assert [(x.table, x.point) for x in s] == [("WOTMAP", 3)] and s[0].retard == 2.0
    before = p.advance
    assert k.apply() == 1
    y = curves.points(cal.by_name["WOTMAP"])[3][1]
    assert (y - 256 if y > 127 else y) / 2 == before - 2.0
    assert not curves.slope_mismatches(cal.by_name["WOTMAP"])


@pytest.mark.synth_twin("test_synth_features.py::test_snapshots_save_list_restore")
def test_snapshots_save_list_restore(car_mpt):
    cal = CalFile.load(car_mpt)
    first = history.save(cal, "start")
    assert history.save(cal) is None                     # unchanged: skipped
    t = cal.by_name["MPSHFT"]
    cal.set_raw(t, 0, 0x60)
    cal.save()
    second = history.save(cal, "more boost")
    assert [s.note for s in history.snapshots(car_mpt)] == ["more boost", "start"]
    assert history.restore(cal, first) == 1 and t.data[0].value == 0x4F
    cal.undo()
    assert t.data[0].value == 0x60
    assert second.path.parent.name == "car.mpt.history"


def _frozen_clock(monkeypatch, start, step=0.0):
    """Swap history's clock so tests, not the wall, set snapshot times."""
    t = [start]

    class Frozen:
        def time(self):
            now = t[0]
            t[0] += step
            return now

        def strftime(self, fmt, *a):
            return time.strftime(fmt, *a)

        def localtime(self, sec=None):
            return time.localtime(sec)

    monkeypatch.setattr(history, "time", Frozen())


@pytest.mark.synth_twin("test_synth_features.py::test_snapshots_in_one_millisecond_stay_distinct")
def test_snapshots_in_one_millisecond_stay_distinct(car_mpt, monkeypatch):
    _frozen_clock(monkeypatch, 1_600_000_123.456)       # both saves, same ms
    cal = CalFile.load(car_mpt)
    first = history.save(cal, "start")
    t = cal.by_name["MPSHFT"]
    cal.set_raw(t, 0, 0x60)
    second = history.save(cal, "more boost")
    assert first.path != second.path                    # no silent overwrite
    assert first.path.is_file() and second.path.is_file()
    order = [b.path for b in history.snapshots(car_mpt)]
    assert [s.note for s in history.snapshots(car_mpt)] == ["more boost", "start"]
    for _ in range(3):                                  # total order, not glob order
        assert [s.path for s in history.snapshots(car_mpt)] == order == [second.path, first.path]


@pytest.mark.synth_twin("test_synth_features.py::test_snapshot_keep_truncates_oldest_not_newest")
def test_snapshot_keep_truncates_oldest_not_newest(car_mpt, monkeypatch):
    _frozen_clock(monkeypatch, 1_600_000_123.456)       # every save in one ms
    monkeypatch.setattr(history, "KEEP", 3)
    cal = CalFile.load(car_mpt)
    t = cal.by_name["MPSHFT"]
    for i in range(5):
        if i:
            cal.set_raw(t, 0, (t.data[0].value + 1) & 0xFF)
        history.save(cal, f"s{i}")
    listed = history.snapshots(car_mpt)
    assert [s.note for s in listed] == ["s4", "s3", "s2"]       # newest survives, newest first
    d = history.folder(car_mpt)
    files = {f.name for f in d.glob("*.mpt")}
    idx = json.loads((d / "index.json").read_text(encoding="utf-8"))
    assert files == set(idx) == {s.path.name for s in listed}   # one entry per file, exactly KEEP


@pytest.mark.synth_twin("test_synth_features.py::test_snapshot_index_never_orphans_entries_or_files")
def test_snapshot_index_never_orphans_entries_or_files(car_mpt, monkeypatch):
    _frozen_clock(monkeypatch, 1_600_000_123.456, step=60.0)
    cal = CalFile.load(car_mpt)
    keep = history.save(cal, "keep")
    t = cal.by_name["MPSHFT"]
    cal.set_raw(t, 0, 0x60)
    doomed = history.save(cal, "doomed")
    doomed.path.unlink()                        # snapshot file deleted by hand
    d = history.folder(car_mpt)
    stray = d / "19900101-000000-000.mpt"       # file the index never saw
    stray.write_bytes(keep.path.read_bytes())
    history.save(cal, "next")
    idx = json.loads((d / "index.json").read_text(encoding="utf-8"))
    assert set(idx) == {f.name for f in d.glob("*.mpt")}
    assert doomed.path.name not in idx          # no entry without a file
    listed = history.snapshots(car_mpt)
    assert stray.name in {s.path.name for s in listed}      # file adopted, not shadowed
    assert [s.note for s in listed if s.note] == ["next", "keep"]


@pytest.mark.synth_twin("test_synth_features.py::test_snapshots_load_an_index_written_by_the_old_code")
def test_snapshots_load_an_index_written_by_the_old_code(car_mpt, monkeypatch):
    _frozen_clock(monkeypatch, 1_600_000_123.456, step=60.0)
    cal = CalFile.load(car_mpt)
    history.save(cal, "older")
    t = cal.by_name["MPSHFT"]
    cal.set_raw(t, 0, 0x60)
    history.save(cal, "newer")
    d = history.folder(car_mpt)
    ip = d / "index.json"
    old = {k: {kk: vv for kk, vv in v.items() if kk != "seq"}      # strip the new field
           for k, v in json.loads(ip.read_text(encoding="utf-8")).items()}
    ip.write_text(json.dumps(old, indent=1), encoding="utf-8")
    assert [s.note for s in history.snapshots(car_mpt)] == ["newer", "older"]


def test_dyno_power_from_acceleration():
    car = dyno.Car(weight_lb=3000, cda=0, crr=0)
    times = [i * 0.1 for i in range(50)]
    a = 3.0   # m/s2
    rows = [{"TPSV": 4.6, "RPM": 3000 + 60 * i, "VEHSPD": (10 + a * t) / dyno.MPH} for i, t in enumerate(times)]
    assert dyno.pulls(rows) == [(0, 50)]
    pts = dyno.run(rows, times, car)
    p = pts[20]
    m = 3000 * dyno.LB
    assert p.hp == pytest.approx(m * a * (10 + a * p.t) / dyno.HP, rel=1e-3)
    assert p.tq == pytest.approx(p.hp * 5252 / p.rpm)
    assert dyno.peak(pts)[0] is pts[-1] and pts[0].t == times[3]


def test_wideband_parsers():
    aem = wideband.AemParser()
    assert aem.feed(b"14.7\r\n12") == [14.7]
    assert aem.feed(b".5\r\n1.00\r\nxx\r\n") == [12.5, 14.7]
    inn = wideband.InnovateParser()
    lam = 1000 - 500       # lambda 1.0
    af = 147
    w0 = (0b010 << 13) | (0 << 10) | (1 << 9) | ((af >> 7) << 8) | (af & 0x7F)
    w1 = ((lam >> 7) << 8) | (lam & 0x7F)
    pkt = bytes([0xB2, 0x82, w0 >> 8, w0 & 0xFF, w1 >> 8, w1 & 0xFF])
    assert inn.feed(b"\x00\x13" + pkt[:3]) == []
    assert inn.feed(pkt[3:]) == [pytest.approx(14.7)]


def test_wideband_reader_merges_latest():
    import threading

    class Port:
        """Hands over one chunk, then signals on the *next* read. The reader stores the parsed value before it
        reads again, so once `consumed` is set the value is in place: no polling and no sleeping."""
        def __init__(self):
            self.chunks = [b"13.2\n"]
            self.consumed = threading.Event()

        def read(self, n):
            if self.chunks:
                return self.chunks.pop(0)
            self.consumed.set()
            return b""

        def close(self):
            pass
    port = Port()
    r = wideband.WidebandReader(port, "aem")
    try:
        assert port.consumed.wait(timeout=10), "the reader thread never came back for more data"
        assert r.merge({"RPM": 1})["WBAFR"] == 13.2
    finally:
        r.close()


def test_firmware_spark_matches_timing_model(car_mpt):
    from conftest import FIX
    if not (FIX / "T-SMEC_v19.asm").exists():
        pytest.skip("firmware ASM not in fixtures")
    from tsmec.emu.firmware import Firmware, spark_check
    cal = CalFile.load(car_mpt)
    fw = Firmware(FIX / "T-SMEC_v19.asm", cal)
    for full in (True, False):
        assert spark_check(fw, cal, full, rpm_step=1000, map_step=4).mismatches == []
    r = fw.run("SparkAdvance_TempAboveTMPSWP", {"EngineRpm_HB": 125, "MapValue": 116, "BitFlags_4f": 0x81},
               ["CalculatedSparkAdvance"])
    assert ("CalculatedSparkAdvance", r.ram["CalculatedSparkAdvance"]) in r.writes
