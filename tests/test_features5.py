"""Watchdog, wastegate and knock tuning, snapshots, dyno, wideband."""
import pytest

from tsmec.analysis import dyno
from tsmec.cal import curves, history
from tsmec.cal.boost import WastegateTune
from tsmec.cal.knock import KnockAdvisor
from tsmec.cal.parser import CalFile
from tsmec.logger import wideband
from tsmec.logger.watchdog import Limits, Watchdog, injector_duty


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
                                       "COOL": 240, "RPM": 6000, "InjPW": 20000}, 0)}
    assert kinds == {"lean", "knock", "coolant", "idc"}   # 10.3 psi < 20: no overboost; WBAFR wins over AFRatio
    assert injector_duty({"RPM": 6000, "InjPW": 10000}) == pytest.approx(100.0)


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
    class Port:
        def __init__(self):
            self.chunks = [b"13.2\n"]

        def read(self, n):
            return self.chunks.pop(0) if self.chunks else b""

        def close(self):
            pass
    r = wideband.WidebandReader(Port(), "aem")
    import time
    for _ in range(50):
        if r.afr:
            break
        time.sleep(0.01)
    assert r.merge({"RPM": 1})["WBAFR"] == 13.2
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
