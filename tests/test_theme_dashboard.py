import json

import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import QSettings
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

from tsmec.app import dashboard, theme
from tsmec.app.widgets import DialGauge


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _contrast(a: QColor, b: QColor) -> float:
    la, lb = sorted((theme._luminance(a), theme._luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def test_theme_apply_modes(app):
    R = QPalette.ColorRole
    assert theme.apply(app, "dark") == "dark"
    pal = app.palette()
    assert app.style().name().lower() == "fusion" or \
        app.style().metaObject().className() == "QStyleSheetStyle"
    # (ticket 46: the theme now carries an app-wide QPushButton stylesheet, so Qt wraps Fusion
    # in QStyleSheetStyle, whose name() is empty; the palette assertions below still hold)
    assert pal.color(R.Window).lightness() < 80
    assert _contrast(pal.color(R.Text), pal.color(R.Base)) > 7
    assert pal.color(R.Highlight) == QColor(theme.colors()["accent"])
    dis = pal.color(QPalette.ColorGroup.Disabled, R.Text)
    assert dis != pal.color(R.Text) and _contrast(dis, pal.color(R.Window)) > 3
    assert _contrast(pal.color(R.ToolTipText), pal.color(R.ToolTipBase)) > 7
    assert theme.apply(app, "light") == "light"
    pal = app.palette()
    assert pal.color(R.Window).lightness() > 200
    assert _contrast(pal.color(R.Text), pal.color(R.Base)) > 7
    assert theme.colors()["accent"] == "#2f80ed"
    assert theme.apply(app, "system") in ("light", "dark")
    with pytest.raises(ValueError):
        theme.apply(app, "neon")
    theme.apply(app, "light")


def test_colors_have_all_keys():
    keys = {"accent", "warn", "bad", "good", "muted", "grid", "heat_lo", "heat_mid", "heat_hi"}
    for mode in ("light", "dark"):
        c = theme.colors(mode)
        assert keys <= set(c) and all(QColor(v).isValid() for v in c.values())


def test_heat_colours_distinct_and_readable():
    for mode in ("light", "dark"):
        lo, mid, hi = (theme.heat(v, 0, 10, mode) for v in (0, 5, 10))
        assert len({lo.name(), mid.name(), hi.name()}) == 3
        assert lo.blue() > lo.red() and mid.green() > mid.red() and hi.red() > hi.blue()
        assert theme.heat(-5, 0, 10, mode) == lo and theme.heat(50, 0, 10, mode) == hi
        assert theme.heat(3, 3, 3, mode) == mid
        for v in range(11):
            c = theme.heat(v, 0, 10, mode)
            assert _contrast(c, theme.text_on(c)) >= 4.5
    assert theme.heat(0, 0, 1, "light") != theme.heat(0, 0, 1, "dark")
    assert theme.text_on("#ffffff") == QColor("#000000")
    assert theme.text_on(QColor("#101010")) == QColor("#ffffff")


def test_dashboard_default_layout(app):
    d = dashboard.Dashboard()
    assert [s["channel"] for s in d.layout_state()] == ["RPM", "BOOST", "AFRatio", "FINADV", "WGDC", "KNOCK"]
    assert all(isinstance(g, DialGauge) for g in d.gauges)
    assert d.gauges[2].name == "AFRatio"   # the channel name everywhere (ticket 41; no AFR alias)
    assert (d.gauges[1].lo, d.gauges[1].hi) == (-15, 30)
    d.resize(300, 400)
    assert d.columns() == 3
    d.resize(2000, 400)
    assert d.columns() == 6


def test_dashboard_edit_and_round_trip(app):
    d = dashboard.Dashboard()
    d.set_channels(list(dashboard.DEFAULT_CHANNELS) + [("ECT", "F", 0, 260)])
    i = d.add_gauge()                       # first channel not shown yet
    assert d.slots[i].channel == "ECT" and (d.slots[i].lo, d.slots[i].hi) == (0, 260)
    d.change_channel(0, "ECT")
    assert d.slots[0].channel == "ECT" and d.gauges[0].hi == 260
    d.set_range(0, 32, 250)
    d.set_warn(0, 230)
    d.set_kind(0, "number")
    assert isinstance(d.gauges[0], dashboard.NumberReadout) and d.gauges[0].warn == 230
    with pytest.raises(ValueError):
        d.set_range(0, 5, 5)
    d.remove_gauge(1)                       # BOOST
    assert "BOOST" not in [s.channel for s in d.slots] and len(d.gauges) == 6
    state = d.layout_state()
    json.dumps(state)
    assert state[0] == {"channel": "ECT", "lo": 32.0, "hi": 250.0, "warn": 230.0, "kind": "number", "warn_lo": None}

    d2 = dashboard.Dashboard()
    d2.set_channels(list(dashboard.DEFAULT_CHANNELS) + [("ECT", "F", 0, 260)])
    assert d2.restore(state) and d2.layout_state() == state
    assert not d2.restore([{"nonsense": 1}]) and d2.layout_state() == state
    m = d2.menu(0)                          # built, never shown
    assert "Remove" in [a.text() for a in m.actions()]


def test_dashboard_settings(app, tmp_path):
    s = QSettings(str(tmp_path / "t.ini"), QSettings.IniFormat)
    d = dashboard.Dashboard()
    assert not d.load(s)                    # nothing saved: keeps default
    d.remove_gauge(5)
    d.save(s)
    d2 = dashboard.Dashboard()
    assert d2.load(s) and len(d2.slots) == 5
    s.setValue(dashboard.KEY, "not json")
    assert not d2.load(s) and len(d2.slots) == 5


def test_dashboard_set_values(app):
    d = dashboard.Dashboard()
    d.set_kind(0, "number")
    d.set_values({"RPM": 3200, "BOOST": 12.5, "KNOCK": None})
    assert d.gauges[0].value == 3200 and d.gauges[0].text() == "3200"
    assert d.gauges[1].value == 12.5
    assert d.gauges[5].value is None and d.gauges[3].value is None
    d.set_channel_warn("BOOST", 20)
    assert d.gauges[1].warn == 20 and d.gauges[1].value == 12.5    # values survive a rebuild
    d.set_warn(1, 25)
    assert d.gauges[1].warn == 25 and d.layout_state()[1]["warn"] == 25
    d.resize(900, 600)
    d.grab()                                # paints dial and number widgets without error


def test_instant_popup_buttons_reserve_room_for_the_menu_arrow(app):
    """Ticket 20: the Table tools arrow used to touch its label (menu-indicator hard against the text)."""
    from PySide6.QtWidgets import QTableWidget, QToolButton

    from tsmec.app.celltools import CellTools
    assert "QToolButton::menu-indicator" in theme.MENU_BUTTON_QSS
    for mode in ("light", "dark"):
        theme.apply(app, mode)
        plain = QToolButton()
        plain.setText("Table tools")
        w = CellTools(None, object(), QTableWidget(2, 2), lambda: [], lambda: None)
        b = next(x for x in w.findChildren(QToolButton) if x.text() == "Table tools")
        assert b.popupMode() == QToolButton.InstantPopup
        assert b.styleSheet() == theme.MENU_BUTTON_QSS
        assert b.sizeHint().width() >= plain.sizeHint().width() + 14   # room for a gap before the arrow


def test_plain_push_buttons_have_a_padding_rule_and_breathing_room(app):
    """Ticket 46: the theme styled QToolButton but had no QPushButton rule, so on Windows plain
    button text drew nearly flush against the edges. The stylesheet must carry a QPushButton
    padding rule, and sample buttons must leave >= 8 px between the button edge and the text rect."""
    from PySide6.QtWidgets import QPushButton, QStyle, QStyleOptionButton

    assert "QPushButton" in theme.BUTTON_QSS and "padding" in theme.BUTTON_QSS
    theme.apply(app, "light")
    assert theme.BUTTON_QSS in app.styleSheet()
    feature_link = QPushButton("REVLMT MapLimpinAndThrAbove25PercentLower1850 - 1856.00 rpm")
    feature_link.setStyleSheet("text-align:left")   # how the feature-page table buttons are built
    samples = [QPushButton("Start"),                # the Log tab controls
               QPushButton("Open first table"),     # the tune card (ticket 44 wording)
               feature_link,
               QPushButton("Cancel")]               # a dialog-style button
    for b in samples:
        b.ensurePolished()
        b.adjustSize()
        opt = QStyleOptionButton()
        opt.initFrom(b)
        opt.text = b.text()
        cr = b.style().subElementRect(QStyle.SE_PushButtonContents, opt, b)
        assert cr.left() - b.rect().left() >= 8, f"no left breathing room: {b.text()}"
        assert b.rect().right() - cr.right() >= 8, f"no right breathing room: {b.text()}"
