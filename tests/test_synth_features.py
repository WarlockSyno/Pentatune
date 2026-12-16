"""Watchdog limits and tune snapshots (cal/history.py) on the synthetic tune (tests/synth.py). Runs without the
private fixtures; tests/test_features5.py has the same on the car's tune, plus the wastegate and knock tuners and
the firmware spark check, which need the real tune's duty-cycle and timing tables (or the ASM) and stay there."""
import json
import time

import pytest

from tsmec.cal import history
from tsmec.cal.parser import CalFile
from tsmec.logger.watchdog import Limits, Watchdog, injector_duty


def test_watchdog_needs_hold_and_repeats_slowly(synth_lf):
    cal = CalFile.load(synth_lf)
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


def test_snapshots_save_list_restore(synth_lf):
    cal = CalFile.load(synth_lf)
    first = history.save(cal, "start")
    assert history.save(cal) is None                     # unchanged: skipped
    t = cal.by_name["MPSHFT"]
    cal.set_raw(t, 0, 0x60)
    cal.save()
    second = history.save(cal, "more boost")
    assert [s.note for s in history.snapshots(synth_lf)] == ["more boost", "start"]
    assert history.restore(cal, first) == 1 and t.data[0].value == 0x89
    cal.undo()
    assert t.data[0].value == 0x60
    assert second.path.parent.name == "synth.mpt.history"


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


def test_snapshots_in_one_millisecond_stay_distinct(synth_lf, monkeypatch):
    _frozen_clock(monkeypatch, 1_600_000_123.456)       # both saves, same ms
    cal = CalFile.load(synth_lf)
    first = history.save(cal, "start")
    t = cal.by_name["MPSHFT"]
    cal.set_raw(t, 0, 0x60)
    second = history.save(cal, "more boost")
    assert first.path != second.path                    # no silent overwrite
    assert first.path.is_file() and second.path.is_file()
    order = [b.path for b in history.snapshots(synth_lf)]
    assert [s.note for s in history.snapshots(synth_lf)] == ["more boost", "start"]
    for _ in range(3):                                  # total order, not glob order
        assert [s.path for s in history.snapshots(synth_lf)] == order == [second.path, first.path]


def test_snapshot_keep_truncates_oldest_not_newest(synth_lf, monkeypatch):
    _frozen_clock(monkeypatch, 1_600_000_123.456)       # every save in one ms
    monkeypatch.setattr(history, "KEEP", 3)
    cal = CalFile.load(synth_lf)
    t = cal.by_name["MPSHFT"]
    for i in range(5):
        if i:
            cal.set_raw(t, 0, (t.data[0].value + 1) & 0xFF)
        history.save(cal, f"s{i}")
    listed = history.snapshots(synth_lf)
    assert [s.note for s in listed] == ["s4", "s3", "s2"]       # newest survives, newest first
    d = history.folder(synth_lf)
    files = {f.name for f in d.glob("*.mpt")}
    idx = json.loads((d / "index.json").read_text(encoding="utf-8"))
    assert files == set(idx) == {s.path.name for s in listed}   # one entry per file, exactly KEEP


def test_snapshot_index_never_orphans_entries_or_files(synth_lf, monkeypatch):
    _frozen_clock(monkeypatch, 1_600_000_123.456, step=60.0)
    cal = CalFile.load(synth_lf)
    keep = history.save(cal, "keep")
    t = cal.by_name["MPSHFT"]
    cal.set_raw(t, 0, 0x60)
    doomed = history.save(cal, "doomed")
    doomed.path.unlink()                        # snapshot file deleted by hand
    d = history.folder(synth_lf)
    stray = d / "19900101-000000-000.mpt"       # file the index never saw
    stray.write_bytes(keep.path.read_bytes())
    history.save(cal, "next")
    idx = json.loads((d / "index.json").read_text(encoding="utf-8"))
    assert set(idx) == {f.name for f in d.glob("*.mpt")}
    assert doomed.path.name not in idx          # no entry without a file
    listed = history.snapshots(synth_lf)
    assert stray.name in {s.path.name for s in listed}      # file adopted, not shadowed
    assert [s.note for s in listed if s.note] == ["next", "keep"]


def test_snapshots_load_an_index_written_by_the_old_code(synth_lf, monkeypatch):
    _frozen_clock(monkeypatch, 1_600_000_123.456, step=60.0)
    cal = CalFile.load(synth_lf)
    history.save(cal, "older")
    t = cal.by_name["MPSHFT"]
    cal.set_raw(t, 0, 0x60)
    history.save(cal, "newer")
    d = history.folder(synth_lf)
    ip = d / "index.json"
    old = {k: {kk: vv for kk, vv in v.items() if kk != "seq"}      # strip the new field
           for k, v in json.loads(ip.read_text(encoding="utf-8")).items()}
    ip.write_text(json.dumps(old, indent=1), encoding="utf-8")
    assert [s.note for s in history.snapshots(synth_lf)] == ["newer", "older"]
