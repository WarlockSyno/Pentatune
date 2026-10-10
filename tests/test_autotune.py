from tsmec.cal import curves, fuel
from tsmec.cal.autotune import AutoTune
from tsmec.cal.parser import CalFile


def _rows(cal, which, tps, lean=1.05, n=30, cool=190):
    t = cal.by_name[fuel.TABLES[which]]
    x, _ = curves.points(t)[3]
    m = fuel.point_map_abs(t, x)
    target = fuel.afr_at(fuel.targets(cal, which), m)
    return [{"RPM": 3000, "MAP": m, "AFRatio": target * lean, "TPSV": tps, "COOL": cool} for _ in range(n)]


def test_autotune_corrects_each_table_in_one_step(car_mpt):
    cal = CalFile.load(car_mpt)
    before = {w: [y for _, y in curves.points(cal.by_name[n])] for w, n in fuel.TABLES.items()}
    at = AutoTune(cal)
    for r in _rows(cal, "part", 2.0) + _rows(cal, "full", 4.6, lean=0.95):
        at.feed(r)
    ready = at.ready()
    assert {c.which for c in ready} == {"part", "full"}
    assert at.apply() == 2
    part = [y for _, y in curves.points(cal.by_name["MAPTBL"])]
    full = [y for _, y in curves.points(cal.by_name["WOTTBL"])]
    assert part[3] > before["part"][3]       # ran lean: more fuel
    assert full[3] < before["full"][3]       # ran rich: less fuel
    assert [y for _, y in curves.points(cal.by_name["MAPIDL"])] == before["none"]
    cal.undo()
    assert [y for _, y in curves.points(cal.by_name["MAPTBL"])] == before["part"]


def test_autotune_skips_cold_engine_and_transients(car_mpt):
    cal = CalFile.load(car_mpt)
    at = AutoTune(cal)
    for r in _rows(cal, "part", 2.0, cool=100):
        at.feed(r)
    assert at.used == 0 and at.skipped["engine cold"] == 30
    tps = [1.0, 3.0] * 20  # throttle flapping: never settles
    for i, r in enumerate(_rows(cal, "part", 2.0, n=40)):
        r["TPSV"] = tps[i]
        at.feed(r)
    assert at.used == 0


def test_autotune_guards_lag_filter_and_spread(car_mpt):
    cal = CalFile.load(car_mpt)
    # lag: the AFR of each row belongs to the conditions 0.5 s earlier (35 paired, 4 before settle)
    rows = _rows(cal, "part", 2.0, n=40)
    for i, r in enumerate(rows):
        r["t"] = i * 0.1
        r["AFRatio"] = 99.0 if i < 5 else 13.0   # first 0.5 s of AFR is junk from before
    at = AutoTune(cal, lag=0.5)
    for r in rows:
        at.feed(r)
    assert at.used == 31 and all(a == 13.0 for c in at.cells.values() for a in c.afrs)
    # accept filter
    at = AutoTune(cal, accept=lambda r: r["RPM"] > 4000)
    for r in _rows(cal, "part", 2.0):
        at.feed(r)
    assert at.used == 0 and at.skipped["filtered out"] == 26
    # noisy cell is held back
    at = AutoTune(cal, max_spread=0.5)
    for i, r in enumerate(_rows(cal, "part", 2.0)):
        r["AFRatio"] += 2.0 if i % 2 else -2.0
        at.feed(r)
    assert not at.ready() and len(at.noisy()) == 1
