"""Compare-logs overlay clarity (windows-smoke-2026-12 #50): the legend names the files, the
x axis says what it is (and shows the offset), Auto align reports what it did, and a Reset
offset affordance puts it back. Synthetic logs, offscreen Qt; the overlay maths is untouched."""
import math
import os

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _csv(path, rows):
    path.write_text("t,RPM\n" + "".join(f"{t:.2f},{v}\n" for t, v in rows))
    return path


def _wave(t0, n=80):
    """A spiky rpm trace (chirp) starting at t0, so cross-correlation has one sharp peak."""
    return [(t0 + float(i), 1200 + 1500 * math.sin(i / 5.0) + 9 * i) for i in range(n)]


@pytest.fixture
def compare(tmp_path):
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    from tsmec.app.loganalysis import LogCompare

    c = LogCompare()
    a = _csv(tmp_path / "first_log.csv", _wave(0.0))
    b = _csv(tmp_path / "second_log.csv", _wave(-3.0))   # same trace, clock 3 s behind
    from tsmec.analysis.report import load_log

    c.set_rows(load_log(a)[1], str(a))
    c.load_b(str(b))
    yield c, app
    c.deleteLater()


def _labels(c):
    return [s[0] for s in c.plot.series]


def _btn(c, text):
    from PySide6.QtWidgets import QPushButton

    return next(b for b in c.findChildren(QPushButton) if b.text() == text)


def test_legend_names_the_files_not_this_log_second_log(compare):
    c, _ = compare
    labels = _labels(c)
    assert labels[0] == "first_log.csv"
    assert labels[1].startswith("second_log.csv")
    assert "This log" not in labels and "Second log" not in labels


def test_default_overlay_is_unchanged_at_zero_offset(compare):
    c, _ = compare
    from tsmec.analysis import filters

    assert c.offset.value() == 0.0
    assert "offset" not in c.plot.xlabel
    assert "seconds from each log's start" in c.plot.xlabel
    b_times = [t + c.offset.value() for t in filters.times_or_rate(c.b)]
    assert c.plot.series[1][1] == pytest.approx(b_times)


def test_nonzero_offset_marks_second_file_and_axis(compare):
    c, _ = compare
    c.offset.setValue(12.4)
    labels = _labels(c)
    assert labels[1] == "second_log.csv (shifted)"
    assert "offset +12.40 s" in c.plot.xlabel
    assert c.blabel.text().startswith("second_log.csv") and "(shifted)" in c.blabel.text()


def test_reset_offset_sets_zero_and_redraws(compare):
    c, _ = compare
    c.offset.setValue(12.4)
    reset = _btn(c, "Reset offset")
    assert reset.isEnabled()
    reset.click()
    assert c.offset.value() == 0.0
    assert "offset" not in c.plot.xlabel
    assert _labels(c)[1] == "second_log.csv"
    assert "(shifted)" not in c.blabel.text()
    assert not reset.isEnabled()


def test_auto_align_reports_the_offset_it_chose(compare):
    c, _ = compare
    c.auto()
    assert c.offset.value() == pytest.approx(3.0, abs=0.05)
    assert "aligned" in c.stats.text()
    assert "+3.00" in c.stats.text()
    assert _btn(c, "Reset offset").isEnabled()
    assert "offset +3.00 s" in c.plot.xlabel


def test_auto_align_failure_reports_why_in_the_stats_line(compare, monkeypatch):
    c, _ = compare
    c.offset.setValue(5.0)
    import tsmec.app.loganalysis as la

    monkeypatch.setattr(la.logtools, "auto_offset", lambda *a, **k: None)
    c.auto()
    assert c.offset.value() == 5.0            # unchanged
    assert "overlap" in c.stats.text() or "align" in c.stats.text()
