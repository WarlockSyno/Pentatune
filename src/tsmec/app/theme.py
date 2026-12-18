"""Light and dark themes: a Fusion palette for stock widgets plus semantic colours for painted ones."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication, QPalette

MODES = ("light", "dark", "system")

# Semantic colours for custom-painted widgets. heat_* are the three stops of the heat-map ramp;
# light mode uses soft tints (dark text reads on all of them), dark mode deeper shades (light text).
_COLORS = {
    "light": {"accent": "#2f80ed", "warn": "#f2994a", "bad": "#d64545", "good": "#27ae60",
              "muted": "#8a8f98", "grid": "#c8ccd2",
              "heat_lo": "#8fb8f5", "heat_mid": "#9ee0a8", "heat_hi": "#f59a8f"},
    "dark": {"accent": "#5b9cf2", "warn": "#f5a85f", "bad": "#ec6a6a", "good": "#4cc77f",
             "muted": "#8d939c", "grid": "#454a52",
             "heat_lo": "#1f4f9a", "heat_mid": "#1f7a3d", "heat_hi": "#a82f2f"},
}

# Drop-down tool buttons (InstantPopup): Qt draws the menu arrow hard against the label, so reserve
# room on the right and park the arrow inside it. Apply with menu_button().
MENU_BUTTON_QSS = (
    "QToolButton { padding: 0 22px 0 8px; }"
    "QToolButton::menu-indicator { subcontrol-origin: padding; subcontrol-position: right center;"
    " right: 7px; width: 9px; }"
)

# Ticket 46: plain QPushButtons had no padding rule, so on Windows their text drew nearly flush
# against the edges (the feature-page table buttons were the worst). The QToolButton rule above
# stays as it is: its odd shape reserves room for the menu arrow, not for comfort.
BUTTON_QSS = "QPushButton { padding: 4px 12px; }"


def menu_button(button) -> None:
    """Give an InstantPopup QToolButton a visible gap between its text and the menu arrow."""
    button.setStyleSheet(MENU_BUTTON_QSS)


_current = "light"   # resolved mode ("light"/"dark") from the last apply()


def resolve(mode: str | None) -> str:
    """'light' or 'dark' for a mode; 'system' (or None before apply) asks the OS, else the last applied."""
    if mode is None:
        return _current
    if mode == "system":
        try:
            scheme = QGuiApplication.styleHints().colorScheme()
            return "dark" if scheme == Qt.ColorScheme.Dark else "light"
        except (AttributeError, RuntimeError):   # Qt < 6.5 or no application yet
            return "light"
    if mode not in ("light", "dark"):
        raise ValueError(f"unknown theme mode {mode!r}")
    return mode


def colors(mode: str | None = None) -> dict[str, str]:
    """Semantic colours (hex strings) for the given mode, default the one last applied."""
    return dict(_COLORS[resolve(mode)])


def _palette(mode: str) -> QPalette:
    c = _COLORS[mode]
    if mode == "dark":
        window, base, alt, text, button = "#25272b", "#1c1d20", "#2a2c31", "#e6e7e9", "#2f3237"
        dis_text, mid, dark, light, shadow = "#7d828a", "#4a4e55", "#17181a", "#3c3f45", "#0d0e0f"
        tip_bg, tip_fg, hl_text, link = "#3a3d43", "#f0f1f3", "#ffffff", "#7fb2f5"
    else:
        window, base, alt, text, button = "#f3f4f6", "#ffffff", "#f6f7f9", "#1d1f23", "#eceef1"
        dis_text, mid, dark, light, shadow = "#9aa0a8", "#b8bdc4", "#8a9099", "#ffffff", "#5f646b"
        tip_bg, tip_fg, hl_text, link = "#fffbe6", "#1d1f23", "#ffffff", "#1f63c4"
    pal = QPalette()
    R = QPalette.ColorRole
    for role, col in ((R.Window, window), (R.WindowText, text), (R.Base, base), (R.AlternateBase, alt),
                      (R.Text, text), (R.Button, button), (R.ButtonText, text), (R.BrightText, "#ffffff"),
                      (R.Highlight, c["accent"]), (R.HighlightedText, hl_text), (R.Link, link),
                      (R.LinkVisited, link), (R.ToolTipBase, tip_bg), (R.ToolTipText, tip_fg),
                      (R.PlaceholderText, dis_text), (R.Mid, mid), (R.Dark, dark), (R.Light, light),
                      (R.Midlight, button), (R.Shadow, shadow)):
        pal.setColor(role, QColor(col))
    G = QPalette.ColorGroup.Disabled
    for role in (R.WindowText, R.Text, R.ButtonText):
        pal.setColor(G, role, QColor(dis_text))
    pal.setColor(G, R.Highlight, QColor(mid))
    pal.setColor(G, R.Base, QColor(window))
    return pal


def apply(app, mode: str = "system") -> str:
    """Give the application the Fusion style and a palette for mode; returns the resolved mode."""
    global _current
    resolved = resolve(mode)
    app.setStyle("Fusion")
    app.setPalette(_palette(resolved))
    app.setStyleSheet(BUTTON_QSS)
    _current = resolved
    return resolved


def _mix(a: QColor, b: QColor, t: float) -> QColor:
    return QColor(round(a.red() + (b.red() - a.red()) * t), round(a.green() + (b.green() - a.green()) * t),
                  round(a.blue() + (b.blue() - a.blue()) * t))


def heat(value: float, lo: float, hi: float, mode: str | None = None) -> QColor:
    """Heat-map cell colour: blue at lo, green in the middle, red at hi (clamped)."""
    c = _COLORS[resolve(mode)]
    f = 0.5 if hi == lo else max(0.0, min(1.0, (value - lo) / (hi - lo)))
    a, m, b = QColor(c["heat_lo"]), QColor(c["heat_mid"]), QColor(c["heat_hi"])
    return _mix(a, m, f * 2) if f <= 0.5 else _mix(m, b, (f - 0.5) * 2)


def _luminance(c: QColor) -> float:
    lin = lambda v: v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * lin(c.redF()) + 0.7152 * lin(c.greenF()) + 0.0722 * lin(c.blueF())


def text_on(color: QColor | str) -> QColor:
    """Black or white, whichever contrasts more with the background colour."""
    L = _luminance(QColor(color))
    # contrast vs black (L+.05)/.05, vs white 1.05/(L+.05); equal at L ~ 0.179
    return QColor("#000000") if L > 0.179 else QColor("#ffffff")


# Ticket 48: pop-up containers (the command palette is a Qt.Popup QDialog) had no styling of their
# own, so in the dark theme the palette's background was near-identical to the window behind it and
# its extent was readable only from its text. popup_colors() derives an elevated sheet from the
# theme palette; popup_qss() builds the container's stylesheet from it (1 px border, rounded
# corners, and obvious hover/selection rows for the result list).
POPUP_OBJECT_NAME = "commandPalette"


def popup_colors(mode: str | None = None) -> dict[str, QColor]:
    """Colours a pop-up container is built from: bg, border, hover, selected, text (for tests and the QSS)."""
    m = resolve(mode)
    pal = _palette(m)
    R = QPalette.ColorRole
    win, base = pal.color(R.Window), pal.color(R.Base)
    accent = QColor(_COLORS[m]["accent"])
    if m == "light":
        bg = base                                   # white sheet above the grey window
    else:
        bg = _mix(win, pal.color(R.Light), 0.5)     # lifted above the window in the dark theme
    hover = _mix(bg, accent, 0.14)
    selected = _mix(bg, accent, 0.32)
    return {"bg": bg, "border": pal.color(R.Mid), "hover": hover, "selected": selected,
            "selected_text": text_on(selected), "text": pal.color(R.Text),
            "field": base, "window": QColor(win)}


def popup_qss(mode: str | None = None) -> str:
    """Stylesheet for the command palette pop-up: a bordered, elevated container in either theme."""
    c = popup_colors(mode)
    return f"""
    QDialog#{POPUP_OBJECT_NAME} {{ background: {c['bg'].name()};
        border: 1px solid {c['border'].name()}; border-radius: 8px; }}
    QDialog#{POPUP_OBJECT_NAME} QLineEdit {{ background: {c['field'].name()};
        border: 1px solid {c['border'].name()}; border-radius: 6px; padding: 5px 8px; }}
    QDialog#{POPUP_OBJECT_NAME} QListWidget {{ background: transparent; border: none; }}
    QDialog#{POPUP_OBJECT_NAME} QListWidget::item {{ padding: 4px 8px; border-radius: 5px; }}
    QDialog#{POPUP_OBJECT_NAME} QListWidget::item:hover {{ background: {c['hover'].name()}; }}
    QDialog#{POPUP_OBJECT_NAME} QListWidget::item:selected {{ background: {c['selected'].name()};
        color: {c['selected_text'].name()}; }}
    """
