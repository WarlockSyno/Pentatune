"""Ticket 48: the command palette pop-up must read as a layer in both themes - a bordered,
elevated container with obvious result rows - not blend into the window behind it."""
import pytest

pytest.importorskip("PySide6")
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import QApplication

from tsmec.app import commands, theme


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _contrast(a, b) -> float:
    la, lb = sorted((theme._luminance(a), theme._luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def test_popup_qss_has_border_container_and_row_rules():
    for mode in ("light", "dark"):
        qss = theme.popup_qss(mode)
        assert theme.POPUP_OBJECT_NAME in qss
        assert "border: 1px solid" in qss              # the visible edge the palette lacked
        assert "border-radius" in qss
        assert "::item:hover" in qss and "::item:selected" in qss
        # the rules target the palette dialog, not the whole app
        assert qss.count(f"QDialog#{theme.POPUP_OBJECT_NAME}") >= 4


def test_popup_frame_colour_differs_from_the_app_background(app):
    """Compare theme colours, not pixels: the sheet must be lifted off the app window in both modes."""
    for mode in ("light", "dark"):
        theme.apply(app, mode)
        c = theme.popup_colors(mode)
        win = app.palette().color(QPalette.ColorRole.Window)
        assert c["bg"] != win
        assert _contrast(c["bg"], win) >= 1.08, f"{mode}: sheet too close to the window"
        assert _contrast(c["border"], win) >= 1.2, f"{mode}: border invisible against the window"
        assert _contrast(c["border"], c["bg"]) >= 1.2, f"{mode}: border invisible against the sheet"
        # highlighted rows must be obvious: hover and selected distinct from the sheet and each other
        assert c["hover"] != c["bg"] and c["selected"] != c["bg"] and c["selected"] != c["hover"]
        assert _contrast(c["selected"], c["bg"]) >= 1.2
        assert _contrast(c["selected_text"], c["selected"]) >= 4.5


def test_command_palette_carries_the_theme_stylesheet_and_a_shadow(app):
    theme.apply(app, "dark")
    pal = commands.CommandPalette(None, lambda: [])
    assert pal.objectName() == theme.POPUP_OBJECT_NAME
    assert pal.styleSheet() == theme.popup_qss("dark")
    assert pal.graphicsEffect() is not None            # the subtle drop shadow
    theme.apply(app, "light")
    pal.apply_theme()                                  # re-read on open: a live dark/light flip shows
    assert pal.styleSheet() == theme.popup_qss("light")
    theme.apply(app, "dark")


def test_command_palette_rows_and_empty_state(app):
    """Pathological input: 40 long rows still fill and paint; a no-hit query names itself (no silent empty list)."""
    from PySide6.QtCore import Qt

    theme.apply(app, "dark")
    cmds = [commands.Command(f"Table {i}  " + "L" * 255, "Table", lambda: None) for i in range(40)]
    cmds.append(commands.Command("fan off", "Action", lambda: None))
    pal = commands.CommandPalette(None, lambda: cmds)
    pal._all = cmds
    pal._fill("")
    assert pal.list.count() == 41
    assert pal.list.currentRow() == 0
    pal._fill("fan")
    assert pal.list.count() == 1 and "fan off" in pal.list.item(0).text()
    pal._fill("zzzz no such command")
    assert pal.list.count() == 1 and "No matching" in pal.list.item(0).text()
    assert pal.list.item(0).data(Qt.UserRole) is None   # a placeholder, not a runnable row
    pal.list.setCurrentRow(0)
    pal.run_current()                                   # must not run or crash on the placeholder
    pal.grab()                                          # paints the styled container offscreen
    pal.list.grab()
    theme.apply(app, "light")
