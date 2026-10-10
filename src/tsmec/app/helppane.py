"""Help pane: everything known about the selected table, in a dock that follows the selection.

Shows the full description (and MP Tuner's own text when it differs), the ASM
lines the description was written from, related tables, units, range and
resolution, your note, locked cells and whether a change needs a key cycle.
"""
from __future__ import annotations

import re
from html import escape
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QTextBrowser

from ..cal import locks, names, startup
from ..cal.model import Kind


def _asm_lines(asm: str, wanted: list[int], cache: dict) -> list[tuple[int, str]]:
    if not asm or not wanted:
        return []
    if asm not in cache:
        try:
            cache[asm] = Path(asm).read_text(encoding="latin-1").splitlines()
        except OSError:
            cache[asm] = []
    lines = cache[asm]
    return [(n, lines[n - 1].rstrip()) for n in wanted if 0 < n <= len(lines)]


def related(cal, name: str) -> list[str]:
    """Tables this one's description names, and tables whose description names this one."""
    docs = names._docs()
    mine = docs.get(name, {}).get("desc", "")
    out = [n for n in re.findall(r"\b[A-Z][A-Z0-9]{3,}\b", mine) if n != name and n in cal.by_name]
    for other, d in docs.items():
        if other != name and other in cal.by_name and re.search(rf"\b{re.escape(name)}\b", d.get("desc", "")):
            out.append(other)
    return list(dict.fromkeys(out))


def resolution(t) -> list[tuple[str, str]]:
    out = []
    for label, ax, rmax in (("x", t.xaxis, 0xFF), ("y", t.yaxis, 0xFFFF if t.kind in (Kind.WCURVE, Kind.WORD)
                                                    else 0xFF)):
        if ax is None:
            continue
        step = abs(ax.hi - ax.lo) / rmax
        out.append((f"{label}: {ax.name}", f"{ax.lo:g} to {ax.hi:g} {ax.unit}, steps of {step:.4g}"))
    return out


def html_for(cal, t, note: str = "", asm: str = "", cache: dict | None = None) -> str:
    cache = {} if cache is None else cache
    doc = names.description(t)
    basis = {"asm": "from the firmware", "tune": "MP Tuner's text", "inferred": "inferred from the name",
             "name": "no description"}[doc.basis]
    h = [f"<h3>{escape(names.display_name(t))}</h3>",
         f"<p style='color:gray'>{t.cname} · {escape(t.lname)} · {t.kind.value} · {basis}</p>",
         f"<p>{escape(doc.text)}</p>"]
    if doc.tune_text and doc.tune_text != doc.text:
        h.append(f"<p><b>MP Tuner says:</b> {escape(doc.tune_text)}</p>")
    flag = startup.note(t.cname)
    if flag:
        h.append(f"<p style='background:rgba(242,201,76,0.3);padding:4px'>🔑 {escape(flag)}</p>")
    lk = locks.locked(cal, t.cname)
    if lk:
        h.append(f"<p>🔒 Locked cells: {', '.join(str(i + 1) for i in sorted(lk))}</p>")
    if note:
        h.append(f"<p>📝 {escape(note)}</p>")
    rows = resolution(t)
    if rows:
        h.append("<p><b>Units and resolution</b><br>" + "<br>".join(f"{escape(a)}: {escape(b)}" for a, b in rows)
                 + "</p>")
    rel = related(cal, t.cname)
    if rel:
        h.append("<p><b>Related tables</b><br>" + ", ".join(
            f"<a href='table:{n}'>{n}</a> ({escape(names.display_name(cal.by_name[n]))})" for n in rel) + "</p>")
    wanted = names._docs().get(t.cname, {}).get("lines", [])
    src = _asm_lines(asm, wanted, cache)
    if src:
        h.append("<p><b>Firmware (ASM) lines</b></p><pre style='font-size:9pt'>" + "\n".join(
            f"{n:>5}  {escape(text)}" for n, text in src) + "</pre>")
    elif wanted:
        h.append(f"<p style='color:gray'>ASM lines {', '.join(map(str, wanted))} (set the firmware ASM in "
                 "Settings to see them here)</p>")
    return "".join(h)


class HelpPane(QTextBrowser):
    jump = Signal(str)

    def __init__(self, asm_getter=lambda: ""):
        super().__init__()
        self.asm_getter = asm_getter
        self._cache: dict = {}
        self.setOpenLinks(False)
        self.anchorClicked.connect(lambda u: self.jump.emit(u.toString()[6:]) if u.toString().startswith("table:")
                                   else None)
        self.setHtml("<p style='color:gray'>Select a table to see everything known about it.</p>")

    def show_table(self, cal, name: str, note: str = ""):
        t = cal.by_name.get(name) if cal else None
        if t is None:
            return
        self.setHtml(html_for(cal, t, note, self.asm_getter(), self._cache))
