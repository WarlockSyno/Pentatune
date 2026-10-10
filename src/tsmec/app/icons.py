"""Toolbar icons, drawn in code so they look the same on Windows and Linux and follow the theme.

Qt's built-in set has no calculator, hammer or chip, and the stand-ins it offered read wrong (a play
triangle for Build BIN looks like "start"). Each icon is a few strokes in the window's text colour.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QApplication

SIZE = 64


def _pen(c: QColor, w: float = 4.5) -> QPen:
    p = QPen(c, w)
    p.setCapStyle(Qt.RoundCap)
    p.setJoinStyle(Qt.RoundJoin)
    return p


def _doc(p: QPainter, x: float, y: float, w: float, h: float) -> None:
    """A page with a folded corner."""
    f = w * 0.3
    path = QPainterPath(QPointF(x, y))
    path.lineTo(x + w - f, y)
    path.lineTo(x + w, y + f)
    path.lineTo(x + w, y + h)
    path.lineTo(x, y + h)
    path.closeSubpath()
    p.drawPath(path)
    p.drawPolyline([QPointF(x + w - f, y), QPointF(x + w - f, y + f), QPointF(x + w, y + f)])


def _open(p, c, accent):
    p.drawPolyline([QPointF(8, 50), QPointF(8, 14), QPointF(24, 14), QPointF(29, 20), QPointF(50, 20),
                    QPointF(50, 28)])
    path = QPainterPath(QPointF(8, 50))
    for x, y in ((16, 28), (58, 28), (50, 50)):
        path.lineTo(x, y)
    path.closeSubpath()
    p.drawPath(path)


def _save(p, c, accent):
    path = QPainterPath(QPointF(10, 8))
    for x, y in ((46, 8), (56, 18), (56, 56), (10, 56)):
        path.lineTo(x, y)
    path.closeSubpath()
    p.drawPath(path)
    p.drawRect(QRectF(20, 8, 22, 14))
    p.drawRect(QRectF(18, 34, 30, 22))


def _compare(p, c, accent):
    _doc(p, 5, 8, 22, 30)
    _doc(p, 37, 26, 22, 30)
    p.setPen(_pen(accent, 4))
    p.drawLine(QPointF(14, 48), QPointF(30, 48))          # arrows between the two pages
    p.drawPolyline([QPointF(25, 43), QPointF(30, 48), QPointF(25, 53)])
    p.drawLine(QPointF(50, 16), QPointF(34, 16))
    p.drawPolyline([QPointF(39, 11), QPointF(34, 16), QPointF(39, 21)])


def _chip(p: QPainter) -> None:
    p.drawRoundedRect(QRectF(14, 14, 36, 36), 4, 4)
    for i in range(3):
        o = 22 + i * 10
        for a, b in (((o, 6), (o, 14)), ((o, 50), (o, 58)), ((6, o), (14, o)), ((50, o), (58, o))):
            p.drawLine(QPointF(*a), QPointF(*b))


def _verify(p, c, accent):
    _chip(p)
    p.setPen(_pen(accent, 5.5))
    p.drawPolyline([QPointF(22, 32), QPointF(29, 40), QPointF(43, 24)])


def _calc(p, c, accent):
    p.drawRoundedRect(QRectF(12, 5, 40, 54), 5, 5)
    p.drawRect(QRectF(19, 12, 26, 11))
    p.setPen(Qt.NoPen)
    p.setBrush(c)
    for r in range(3):
        for k in range(3):
            p.drawRoundedRect(QRectF(18 + k * 10, 29 + r * 9, 7, 6), 1.5, 1.5)


def _build(p, c, accent):
    p.save()
    p.translate(32, 32)
    p.rotate(-40)
    p.drawRoundedRect(QRectF(-4, -6, 8, 34), 3, 3)           # handle
    p.setBrush(c)
    path = QPainterPath(QPointF(-18, -22))                    # head
    for x, y in ((12, -22), (18, -16), (18, -8), (-18, -8)):
        path.lineTo(x, y)
    path.closeSubpath()
    p.drawPath(path)
    p.restore()


ASSETS = Path(__file__).parent / "assets"


def app_icon() -> QIcon:
    """The Pentatune window and taskbar icon: the full design from 48 px up, and a simpler one with a
    thicker gauge and no ticks for 16-32 px, where the ticks blur."""
    ic = QIcon()
    for size, name in ((16, "pentatune-small.svg"), (24, "pentatune-small.svg"), (32, "pentatune-small.svg"),
                       (48, "pentatune.svg"), (64, "pentatune.svg"), (128, "pentatune.svg"),
                       (256, "pentatune.svg")):
        ic.addFile(str(ASSETS / name), QSize(size, size))
    return ic


_DRAW = {"open": _open, "save": _save, "compare": _compare, "verify": _verify, "calculator": _calc,
         "build": _build}


def icon(name: str) -> QIcon:
    """The named toolbar icon (open, save, compare, verify, calculator, build) in the current theme."""
    pal = QApplication.palette()
    c = pal.color(QPalette.WindowText)
    accent = QColor("#2e9b57") if name == "verify" else pal.color(QPalette.Highlight)
    pm = QPixmap(SIZE, SIZE)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(_pen(c))
    p.setBrush(Qt.NoBrush)
    _DRAW[name](p, c, accent)
    p.end()
    ic = QIcon(pm)
    dis = QPixmap(pm)                 # greyed copy for a disabled button
    q = QPainter(dis)
    q.setCompositionMode(QPainter.CompositionMode_SourceIn)
    q.fillRect(dis.rect(), pal.color(QPalette.Disabled, QPalette.WindowText))
    q.end()
    ic.addPixmap(dis, QIcon.Disabled)
    return ic
