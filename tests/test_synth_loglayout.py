"""Geometry and Log-tab usability tests (tickets 36, 41, 38).

36: the main window's minimum must fit a 1366x768 laptop for every tab (scrolling
    happens inside panels), a saved geometry bigger than the screen clamps back,
    and "Reset window layout" reaches the size it asks for.
41: Start/Stop, Play/Pause, Marker and the replay slider have >= 44 px targets,
    the strip charts draw a time axis from the samples' t (not the buffer index),
    one channel name everywhere (gauge name == chart name), and gaps inside a
    replayed series stay gaps.
38: while a replay is loaded the source picker and Start say so and Start cannot
    silently discard the replay; the source and its age are shown on the Log tab
    and the main-window status bar names the active source.

Runs headless (offscreen Qt) on the synthetic tune; needs no private fixtures.
"""
import os
import time

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

LAPTOP_W, LAPTOP_H = 1366, 768

REPLAY_CSV = "t,RPM\n0.0,1000\n1.0,2000\n2.0,\n3.0,\n4.0,3000\n"


@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(qapp):
    from tsmec.app.main import MainWindow
    w = MainWindow()
    w.review_act.setChecked(False)     # the review dialog is modal; tested on its own
    yield w, qapp
    w.tune.dirty = False
    w.close()


@pytest.fixture
def logtab(qapp):
    from tsmec.app.logtab import LogTab
    tab = LogTab(lambda: "")
    yield tab
    tab.deleteLater()


@pytest.fixture
def replay_csv(tmp_path):
    p = tmp_path / "run.csv"
    p.write_text(REPLAY_CSV)
    return p


def _replay(tab, replay_csv):
    tab.replay(str(replay_csv))
    assert tab.rows, "the replay must load for this test to mean anything"


# ---------------------------------------------------------------- ticket 36
def test_main_window_minimum_fits_a_laptop_for_every_tab(window):
    w, app = window
    for i in range(w.tabs.count()):
        w.tabs.setCurrentIndex(i)
        app.processEvents()
        mh = w.minimumSizeHint()
        assert mh.width() <= LAPTOP_W and mh.height() <= LAPTOP_H, \
            f"tab {w.tabs.tabText(i)!r}: minimum {mh.width()}x{mh.height()} exceeds {LAPTOP_W}x{LAPTOP_H}"


def test_log_tab_page_minimum_no_longer_drives_the_window(logtab):
    mh = logtab.minimumSizeHint()
    assert mh.height() <= 600, f"Log tab minimum {mh.height()} px still forces every tab's height"
    # Fonts differ per platform: 620 px measured offscreen on Linux, 1048 px on the Windows CI runner. What
    # matters (ticket 36) is that a 1366-wide laptop still has room for the window frame, so bound by that.
    assert mh.width() <= 1280, f"Log tab minimum width {mh.width()} px forces the window wider than needed"


def test_saved_bigger_geometry_clamps_to_the_screen(window, qapp):
    w, app = window
    w.settings.setValue("ui/geometry", None)     # only the geometry we save below
    w.resize(3000, 2000)
    w.settings.setValue("ui/geometry", w.saveGeometry())
    app.processEvents()
    from tsmec.app.main import MainWindow
    w2 = MainWindow()
    try:
        av = w2.screen().availableGeometry()
        g = w2.frameGeometry()
        assert g.width() <= av.width() and g.height() <= av.height(), \
            f"restored {g.width()}x{g.height()} exceeds the screen {av.width()}x{av.height()}"
    finally:
        w2.tune.dirty = False
        w2.close()
    w.settings.setValue("ui/geometry", None)


def test_reset_window_layout_reaches_the_requested_size(window):
    w, _ = window
    w.reset_window_layout()
    assert (w.width(), w.height()) == (1280, 800), \
        f"Reset window layout landed at {w.width()}x{w.height()}, not the requested 1280x800"


# ---------------------------------------------------------------- ticket 41
def test_log_transport_controls_have_44px_targets(logtab):
    from PySide6.QtWidgets import QPushButton
    for name in ("btn", "play", "mark_btn"):
        w = getattr(logtab, name)
        assert isinstance(w, QPushButton)
        assert w.minimumSizeHint().height() >= 44, f"{name} is only {w.minimumSizeHint().height()} px tall"
    assert logtab.slider.minimumSizeHint().height() >= 40, "the replay slider's hit target is too small"


def test_strip_chart_x_mapping_comes_from_sample_time(qapp):
    from tsmec.app.widgets import StripChart
    c = StripChart("T", "u", 0, 10)
    c.resize(300, 80)
    c.set_window([(0.0, 1.0), (1.0, 2.0), (10.0, 3.0)])
    x0, x1, xm = c.x_at(0.0), c.x_at(1.0), c.x_at(10.0)
    assert x1 - x0 < 0.2 * (xm - x0), "t=1 is 1/10 of the span but x mapping places it near the middle (index-based)"
    c.set_window([(0.0, 1.0), (5.0, 5.0), (10.0, 9.0)])
    assert (c.x_at(5.0) - c.x_at(0.0)) == pytest.approx(c.x_at(10.0) - c.x_at(5.0))


def test_strip_chart_has_a_readable_time_axis(qapp):
    from tsmec.app.widgets import StripChart
    c = StripChart("T", "u", 0, 10)
    assert c.time_axis() is None          # no samples yet: no axis
    c.set_window([(None, 1.0), (None, 2.0)])
    assert c.time_axis() is None          # samples without t: index fallback, no axis
    c.set_window([(0.0, 1.0), (5.0, 2.0), (10.0, 3.0)])
    assert c.time_axis() == (0.0, 10.0)


def test_chart_and_gauge_names_are_the_channel_names(logtab):
    for key, chart in logtab.charts.items():
        assert chart.name == key, f"chart titled {chart.name!r} should be the channel name {key!r}"
    for ch, *_ in logtab.GAUGES:
        assert ch in logtab.gauges and logtab.gauges[ch].name == ch, \
            f"gauge for {ch} is named {getattr(logtab.gauges.get(ch), 'name', None)!r}"


def test_replay_gaps_render_as_gaps(logtab, replay_csv):
    _replay(logtab, replay_csv)
    chart = logtab.charts["RPM"]
    series = logtab.series["RPM"]
    assert series[2][1] is None and series[3][1] is None, "the replay window must keep the missing samples"
    logtab.slider.setValue(4)
    vals = [v for _, v in chart.buf]
    assert vals[2] is None and vals[3] is None, "set_window dropped the gaps (None values filtered out)"
    assert chart.breaks() >= 1, "a series with a None gap must draw as more than one polyline"


# ---------------------------------------------------------------- ticket 38
def test_replay_disables_start_and_names_the_source(logtab, replay_csv):
    _replay(logtab, replay_csv)
    assert not logtab.port.isEnabled(), "the source picker must not read as usable next to a replay"
    assert not logtab.btn.isEnabled(), "Start must be inactive while a replay drives the gauges"
    line = logtab.source_line()
    assert "Replay" in line and "run.csv" in line, line


def test_start_during_replay_does_not_discard_it(logtab, replay_csv):
    _replay(logtab, replay_csv)
    from tsmec.app.livedata import STORE
    logtab.toggle()                        # even if the disabled button is bypassed
    assert logtab.rows, "Start silently discarded the replay"
    assert STORE.replay, "Start silently discarded the replay from STORE"
    logtab.close_replay()
    assert not logtab.rows and not STORE.replay
    assert logtab.btn.isEnabled() and logtab.port.isEnabled()


def test_source_line_covers_live_simulated_and_stale(logtab):
    assert logtab.source_line() == "Source: none"
    logtab._source_kind, logtab._source_name = "sim", "Simulated data"
    logtab.last_seen = time.monotonic()
    assert "Simulated" in logtab.source_line()
    logtab._source_kind, logtab._source_name = "live", "COM3"
    assert "COM3" in logtab.source_line() and "Live" in logtab.source_line()
    logtab.last_seen = time.monotonic() - 10
    assert "Stale" in logtab.source_line() and "10" in logtab.source_line()


def test_status_bar_names_the_active_source(window, replay_csv, synth_lf):
    w, app = window
    w._load(str(synth_lf))
    w.log.replay(str(replay_csv))
    app.processEvents()
    msg = w.statusBar().currentMessage()
    assert "run.csv" in msg and "Replay" in msg, f"status bar: {msg!r}"


def test_store_carries_the_replay_source(logtab, replay_csv):
    from tsmec.app.livedata import STORE
    _replay(logtab, replay_csv)
    assert STORE.kind == "replay" and STORE.source.endswith("run.csv")
    logtab.close_replay()
    assert STORE.kind == "none" and not STORE.source
