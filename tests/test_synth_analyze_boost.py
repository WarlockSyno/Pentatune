"""Ticket 49: the "AFR by rpm and boost" grid on logs that record MAPV volts but no MAP psi.

The 2026-12-15 car logs carry MAPV + AvMAP but no MAP column, so analyze() had no
boost to bin and the grid sat silently empty. load_log now derives MAP from MAPV
through the app's own sensor scale (the ECU's ConvertMAPVoltsToValue constants from
cal.convert, or the bar-rated linear channel scale without them) and adds BOOST
(MAP - BARO), and analyze() says what is missing when nothing can be binned at all.
"""
import json

import pytest

from tsmec.analysis.report import analyze, format_report, load_log

# The GM/Delphi 12223861 3-bar constants (MAPMULT 0x07 / MAPADD 0x00F1, 3 bar),
# as fitted by cal.convert.fit_map_constants; 2.0 V -> 102 counts -> byte 105
# -> 105 * 3 * 14.5 / 255 = 17.91 psi.
GM = dict(map_bar=3.0, mult=0x07, add=0x00F1)


def _write_csv(tmp_path, cols, rows, log_header=None):
    p = tmp_path / "log.csv"
    lines = []
    if log_header is not None:
        lines.append("# " + json.dumps(log_header))
    lines.append(",".join(cols))
    for r in rows:
        lines.append(",".join(f"{r[c]:g}" for c in cols))
    p.write_text("\n".join(lines) + "\n")
    return p


def _pull_rows():
    """Two full-throttle samples, MAPV volts only (the old channel set)."""
    return [{"t": 0.0, "RPM": 4000, "MAPV": 2.0, "BARO": 14.0, "AFRatio": 12.8, "TPSV": 4.8, "RT1": 0.0},
            {"t": 0.1, "RPM": 4500, "MAPV": 3.5, "BARO": 14.0, "AFRatio": 11.9, "TPSV": 4.8, "RT1": 0.0}]


def _cols(rows):
    ordered = ["t", "RPM", "MAPV", "MAP", "BARO", "AFRatio", "WBAFR", "TPSV", "RT1"]
    return [c for c in ordered if any(c in r for r in rows)]


# --- MAPV rows produce populated cells and the right values ------------------

def test_mapv_log_derives_map_and_boost(tmp_path):
    p = _write_csv(tmp_path, _cols(_pull_rows()), _pull_rows())
    header, rows = load_log(p, **GM)
    assert header.get("derived") == ["MAP", "BOOST"]
    assert rows[0]["MAP"] == pytest.approx(17.91, abs=0.01)   # 2.0 V through the GM 3-bar constants
    assert rows[0]["BOOST"] == pytest.approx(3.91, abs=0.01)  # MAP - BARO
    assert rows[1]["MAP"] == pytest.approx(31.22, abs=0.01)   # 3.5 V


def test_mapv_log_populates_the_analyze_grid(tmp_path):
    p = _write_csv(tmp_path, _cols(_pull_rows()), _pull_rows())
    _, rows = load_log(p, **GM)
    rep = analyze(rows)
    assert rep.samples == 2
    assert len(rep.cells) == 2                      # two distinct boost bins, both populated
    assert all(c.n == 1 for c in rep.cells.values())
    assert rep.peak_boost == pytest.approx(17.22, abs=0.01)
    assert rep.cells[(8, 8)].afr_mean == pytest.approx(12.8)   # 4000 rpm bin, +8..10 psi bin
    assert not any("nothing to bin" in f for f in rep.findings)


def test_linear_fallback_without_sensor_constants(tmp_path):
    """No tune open: the MAP channel's own 2-bar linear scale stands in."""
    p = _write_csv(tmp_path, _cols(_pull_rows()), _pull_rows())
    header, rows = load_log(p)
    assert header.get("derived") == ["MAP", "BOOST"]
    assert rows[0]["MAP"] == pytest.approx(11.6)    # 2.0 V = 102 counts of 29 psi


def test_boost_added_to_map_bearing_logs_too(tmp_path):
    """A log with MAP keeps it untouched; BOOST is derived so every consumer sees it."""
    rows = _pull_rows()
    for i, r in enumerate(rows):
        del r["MAPV"]
        r["MAP"] = 17.9 + i
    p = _write_csv(tmp_path, _cols(rows), rows)
    header, rows = load_log(p, **GM)
    assert "MAP" not in header.get("derived", [])
    assert rows[0]["MAP"] == 17.9                   # the recorded column, not overwritten
    assert rows[0]["BOOST"] == pytest.approx(3.9, abs=0.01)


# --- a MAP-less AND MAPV-less log says so ------------------------------------

def test_mapless_mapvless_log_names_the_missing_boost(tmp_path):
    rows = _pull_rows()
    for r in rows:
        del r["MAPV"]
    p = _write_csv(tmp_path, _cols(rows), rows)
    _, rows = load_log(p)
    rep = analyze(rows)
    assert rep.cells == {}
    assert "no boost channel (MAP) in this log; nothing to bin" in rep.findings
    assert "no boost channel (MAP) in this log; nothing to bin" in format_report(rep)


def test_missing_rpm_is_named(tmp_path):
    rows = _pull_rows()
    for r in rows:
        del r["RPM"]
        r["MAP"] = 17.9                 # boost is there; rpm is what's missing
    rep = analyze(rows)
    assert "no rpm channel (RPM) in this log; nothing to bin" in rep.findings
    assert not any("boost channel" in f for f in rep.findings)


def test_missing_afr_is_named(tmp_path):
    rows = _pull_rows()
    for r in rows:
        del r["AFRatio"]
        r["MAP"] = 17.9                 # rpm and boost bin; AFR is what's missing
    rep = analyze(rows)
    assert rep.cells                                # samples bin fine, but
    assert "no AFR channel (WBAFR or AFRatio) in this log; nothing to show" in rep.findings


# --- the Analyze tab surfaces the finding instead of a silent grid -----------

def test_analyze_summary_names_the_missing_boost(tmp_path):
    pytest.importorskip("PySide6")
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])  # an app must exist before widgets
    rows = _pull_rows()
    for r in rows:
        del r["MAPV"]
    p = _write_csv(tmp_path, _cols(rows), rows)
    from tsmec.app.logtab import AnalyzeTab
    tab = AnalyzeTab()
    tab.load(str(p))
    assert "no boost channel (MAP) in this log; nothing to bin" in tab.summary.toPlainText()


def test_replay_source_line_marks_the_derived_map(tmp_path):
    pytest.importorskip("PySide6")
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])  # an app must exist before widgets
    p = _write_csv(tmp_path, _cols(_pull_rows()), _pull_rows())
    from tsmec.app.logtab import LogTab
    tab = LogTab(lambda: "")
    tab.replay(str(p))
    assert "MAP derived from MAPV" in tab.source_line()
