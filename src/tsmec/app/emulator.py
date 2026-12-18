"""Emulator tab: run the firmware's own code against the open tune on a
software model of the ECU.

The Outputs screen (ticket 30, the ECU-sim prototype ported to Qt) computes an
rpm x MAP grid of emulated outputs with a Compute/Refresh worker, shows them
as stacked tables with one movable operating point, and diffs a modified tune
(RAM sliders + a Max-boost copy) against the baseline saved file. The
accuracy of every shown number is bounded by `tsmec.emu.replay_check`, the
log-replay harness: only outputs that harness compares (spark advance and
fuel pulse width, matching at idle per tickets 28/29) display as numbers;
wastegate duty and dwell are traced by the model but not yet compared by the
harness, so their tables and readouts are labelled unvalidated. The owner's
review of the validated-output list is still pending (see ticket 30).

Advanced keeps the older routine-level runner and the spark check.
"""
from __future__ import annotations

import statistics
import tempfile
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QCompleter, QDoubleSpinBox, QFrame,
                               QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox,
                               QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSlider, QSpinBox,
                               QSplitter, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)

from .widgets import GridView, StripChart

INTRO = ("Assembles the open tune into the firmware (built-in assembler, no ASxxxx needed) and runs the ECU's "
         "own code on a software model of the 68HC11 ECU, interrupts, timers and sensor inputs included. "
         "The Outputs screen computes the model's response over an rpm x MAP grid; Advanced keeps the "
         "routine-level runner. Everything here is emulated, not measured.")

DISCLAIMER = ("Emulated output from the firmware's own code on a software model of the ECU. It can differ "
              "from the real car. Do not use it as proof a tune is safe.")

GRID_RPM_POINTS = (800, 2000, 3200, 4400, 5600, 6400)
GRID_MAP_PSI = (-10.0, -5.0, 0.0, 5.0, 10.0, 15.0, 20.0, 25.0)

DRIVE_CYCLE = ((0.0, 800, -8.0), (3000.0, 6400, 24.0), (6000.0, 6400, 26.0), (9000.0, 800, -8.0))
CYCLE_STEP_MS = 100.0

O2_TRIM_SYMBOLS = tuple([f"AutoCalCell{i}" for i in range(1, 13)] + ["AutoCalCell12idle"])
KNOCK_SYMBOLS = tuple(f"Cylinder{i}Retard" for i in range(1, 5))
KNOCK_HALF_DEG_MAX = 63          # the knock retard counters cap at 63 half-degrees (tabledocs)
O2_TRIM_NEUTRAL = 128            # the fuel-trim cells' no-correction count


@dataclass(frozen=True)
class TableSpec:
    key: str
    label: str
    unit: str
    validated: bool
    note: str = ""


_TABLE_UNVALIDATED = ("Unvalidated: the accuracy harness (replay check) does not compare this output "
                      "against the car yet.")
TABLE_SPECS = (
    TableSpec("spark", "Spark advance", "deg", True,
              "Compared by the accuracy harness (FINADV): within tolerance of the logged car at idle."),
    TableSpec("fuel_pw", "Fuel pulse width", "ms", True,
              "Compared by the accuracy harness (InjPW): within tolerance of the logged car at idle."),
    TableSpec("wg_duty", "Wastegate duty", "%", False, _TABLE_UNVALIDATED),
    TableSpec("dwell", "Dwell time", "counts", False, _TABLE_UNVALIDATED),
)
VALIDATED_KEYS = tuple(s.key for s in TABLE_SPECS if s.validated)


@dataclass
class GridResult:
    points: list = field(default_factory=list)                # [(rpm, map_counts)]
    tables: dict = field(default_factory=dict)                # key -> [map row][rpm col] value or None
    invalid: dict = field(default_factory=dict)               # (row, col) -> why the number is hidden


# ----------------------------------------------------------------- helpers
def map_psi_to_counts(cal, psi: float) -> int | None:
    """MAP psi -> the MapValue count the firmware works in, via the WOTMAP
    axis (the same conversion the Spark check uses). None when the tune has
    no such axis."""
    t = cal.by_name.get("WOTMAP") if cal else None
    ax = t.xaxis if t else None
    if ax is None:
        return None
    psi = max(ax.lo, min(ax.hi, psi))
    return int(round(ax.to_raw(psi)))


def modified_cal_copy(cal, max_boost_psi: float):
    """A COPY of the tune with Max boost (MPSHFT, the overboost fuel cut,
    0.1 psi a count) set to `max_boost_psi`. The open tune is never edited."""
    fd, tmp = tempfile.mkstemp(suffix=".mpt", prefix="pt-emu-")
    import os
    with os.fdopen(fd, "wb") as f:
        f.write(cal.text().encode("latin-1"))
    copy = type(cal).load(tmp)
    t = copy.by_name.get("MPSHFT")
    if t:
        copy.set_raw(t, 0, max(0, min(255, int(round(max_boost_psi * 10.0)))))
    return copy


def o2_trim_ram(pct: float) -> dict[str, int]:
    """O2 feedback trim % -> the fuel-trim RAM cells, held at
    128 * (1 + pct / 100) counts (128 = no trim). Empty when neutral: forcing
    the cells to their neutral value would still be a write, so zero means
    leave the firmware's own cells alone."""
    if not pct:
        return {}
    raw = max(0, min(255, int(round(O2_TRIM_NEUTRAL * (1.0 + pct / 100.0)))))
    return {s: raw for s in O2_TRIM_SYMBOLS}


def knock_retard_ram(deg: float) -> dict[str, int]:
    """Knock retard deg -> the per-cylinder retard RAM cells in half-degrees,
    capped where the firmware caps them. Empty when zero, same reasoning as
    the O2 trim."""
    if not deg:
        return {}
    raw = max(0, min(KNOCK_HALF_DEG_MAX, int(round(deg * 2))))
    return {s: raw for s in KNOCK_SYMBOLS}


def _point_invalid(res) -> str:
    """Why a grid point's numbers are hidden (empty = shown). The same
    validity rules the replay harness applies: a dead run, or faults beyond
    the deterministic model artifacts and the limp-in code."""
    reasons = []
    if res.error:
        reasons.append(f"chip escalation: {res.error}")
    if res.stop_hit is not None:
        reasons.append("Stop_Routine entered: the run did not keep running")
    from ..emu.replay_check import LIMP_IN_FAULT, MODEL_ARTIFACT_FAULTS
    faults = set(res.fault_codes) - MODEL_ARTIFACT_FAULTS - {LIMP_IN_FAULT}
    if faults:
        reasons.append(f"fault code(s) {sorted(faults)} beyond the model artifacts and the limp-in "
                       "code: a path the harness does not validate")
    if not res.rows:
        reasons.append("the run produced no main-loop rows")
    return "; ".join(reasons)


def compute_grid(fw, points, *, run=None, duration_ms=8000.0, ram_inputs=None,
                 progress=None, cancelled=None) -> GridResult:
    """Run the settled idle stimulus (`scenarios.replay_idle`, the harness's
    own builder) at each rpm x MAP point and decode the settled tail into the
    output tables. `run` is the emulator entry point (injected so tests need
    no ASM), `progress` gets 0..1 per point plus a final 1.0, and `cancelled`
    stops between points. Numbers appear only at points that pass the
    harness's validity rules; failed points stay None with a reason."""
    from ..emu.replay_check import tail_medians
    from ..emu.scenarios import replay_idle, run_scenario

    run = run or run_scenario
    maps = sorted({m for _r, m in points})
    rpms = sorted({r for r, _ in points})
    tables = {s.key: [[None] * len(rpms) for _ in maps] for s in TABLE_SPECS}
    res = GridResult(points=list(points), tables=tables, invalid={})

    ram_events: list = []
    if ram_inputs:
        addrs = []
        for name, v in ram_inputs.items():
            try:
                addrs.append((fw.addr(name), v & 0xFF))
            except (KeyError, AttributeError):
                continue                     # the firmware lacks the symbol: the input is unavailable
        if addrs:
            times = [0.0] + [float(t) for t in range(int(CYCLE_STEP_MS), int(duration_ms), int(CYCLE_STEP_MS))]

            def force(chip, _a=tuple(addrs)):
                for a, v in _a:
                    chip.cpu.m[a] = v
            ram_events = [(t, "RAM inputs (slider force)", force) for t in times]

    total = len(points) or 1
    for i, (rpm, counts) in enumerate(points):
        if progress:
            progress(i / total)
        if cancelled and cancelled():
            if progress:
                progress(1.0)
            return res
        sc = replay_idle(rpm=rpm, map_counts=counts, duration_ms=duration_ms)
        if ram_events:
            sc = replace(sc, events=list(sc.events) + ram_events)
        out = run(sc, fw)
        r, c = maps.index(counts), rpms.index(rpm)
        why = _point_invalid(out)
        if why:
            res.invalid[(r, c)] = why
            continue
        try:
            med = tail_medians(out, tail=20)
            res.tables["spark"][r][c] = med["FINADV"]
            res.tables["fuel_pw"][r][c] = med["InjPW"]
            res.tables["wg_duty"][r][c] = statistics.median(x["wg_duty_raw"] for x in out.rows[-20:])
            res.tables["dwell"][r][c] = statistics.median(x["dwell_raw"] for x in out.rows[-20:])
        except Exception as e:               # no rows to median, a missing decode: hide, don't invent
            res.invalid[(r, c)] = f"the run could not be decoded: {e}"
    if progress:
        progress(1.0)
    return res


def _axis_frac(values: list, x: float) -> tuple[int, int, float]:
    """The bracketing indices of x in a sorted list plus the interpolation
    fraction (clamped at the ends)."""
    if x <= values[0]:
        return 0, 0, 0.0
    if x >= values[-1]:
        n = len(values)
        return n - 1, n - 1, 0.0
    for i in range(len(values) - 1):
        if x <= values[i + 1]:
            span = values[i + 1] - values[i]
            f = (x - values[i]) / span if span else 0.0
            return i, i + 1, f
    return 0, 0, 0.0


def grid_interpolate(res: GridResult, rpms_range, maps_range, rpm: float, psi: float) -> dict:
    """Bilinear interpolation of every output table at an operating point.
    A None anywhere in the bracketing corners means None: a hole in the grid
    must not invent a number."""
    rpms = sorted({r for r, _m in res.points}) or list(rpms_range)
    maps = sorted({m for _r, m in res.points}) or list(maps_range)
    out = {}
    for key, tbl in res.tables.items():
        r0, r1, fr = _axis_frac(maps, psi)
        c0, c1, fc = _axis_frac(rpms, rpm)
        corners = [tbl[r0][c0], tbl[r0][c1], tbl[r1][c0], tbl[r1][c1]]
        if any(v is None for v in corners):
            out[key] = None
            continue
        top = corners[0] + (corners[1] - corners[0]) * fc
        bot = corners[2] + (corners[3] - corners[2]) * fc
        out[key] = top + (bot - top) * fr
    return out


def cycle_point(t_ms: float) -> tuple[float, float]:
    """The drive cycle's (rpm, MAP psi) keyframe interpolation at t_ms."""
    if t_ms <= DRIVE_CYCLE[0][0]:
        return DRIVE_CYCLE[0][1], DRIVE_CYCLE[0][2]
    for (t0, r0, m0), (t1, r1, m1) in zip(DRIVE_CYCLE, DRIVE_CYCLE[1:]):
        if t_ms <= t1:
            f = (t_ms - t0) / ((t1 - t0) or 1.0)
            return r0 + (r1 - r0) * f, m0 + (m1 - m0) * f
    return DRIVE_CYCLE[-1][1], DRIVE_CYCLE[-1][2]


# ------------------------------------------------------------------ widgets
class ElidedLabel(QLabel):
    """A one-line label that elides instead of growing, with the full text on
    its tooltip (the tab's variable-text rule)."""

    def __init__(self, text: str = "", max_width: int | None = None):
        super().__init__(text)
        if max_width:
            self.setMaximumWidth(max_width)
        self.setToolTip(text)

    def setText(self, text: str):
        super().setText(text)
        self.setToolTip(text)

    def paintEvent(self, ev):
        p = QPainter(self)
        fm = p.fontMetrics()
        p.drawText(self.rect(), self.alignment(), fm.elidedText(self.text(), Qt.ElideRight, self.width()))


class DeltaTable(QTableWidget):
    """The modified-minus-baseline grid: green where the modification raised
    the value, red where it lowered it, a dash where either side has no
    number."""

    def __init__(self):
        super().__init__()
        self.setEditTriggers(QTableWidget.NoEditTriggers)

    def fill(self, rows: list[str], cols: list[str], base: list, mod: list, unit: str):
        self.clear()
        self.setRowCount(len(rows))
        self.setColumnCount(len(cols))
        self.setVerticalHeaderLabels(rows)
        self.setHorizontalHeaderLabels(cols)
        good, bad = QColor(_theme_color("good")), QColor(_theme_color("bad"))
        for r in range(len(rows)):
            for c in range(len(cols)):
                b, m = base[r][c], mod[r][c]
                if b is None or m is None:
                    it = QTableWidgetItem("–")
                    it.setToolTip("Number hidden: the baseline or modified run failed its validity "
                                  "check at this point")
                else:
                    d = m - b
                    it = QTableWidgetItem(f"{d:+.1f}")
                    it.setToolTip(f"Baseline {b:.1f} {unit}, modified {m:.1f} {unit}")
                    if abs(d) > 1e-9:
                        it.setBackground(good if d > 0 else bad)
                it.setTextAlignment(Qt.AlignCenter)
                self.setItem(r, c, it)
        self.resizeColumnsToContents()


def _theme_color(key: str) -> str:
    from . import theme
    return theme.colors()[key]


# ---------------------------------------------------------------------- tab
class EmulatorTab(QWidget):
    compute_progress = Signal(int)
    compute_done = Signal(object, object)      # (baseline GridResult, modified GridResult)
    compute_failed = Signal(str)

    def __init__(self, asm_path, cal, saved=None):
        super().__init__()
        self.asm_path, self.cal = asm_path, cal       # callables
        self.saved = saved or (lambda: None)          # the file as last saved (the baseline)
        self.fw = None
        self.grid_runner = None                       # injectable: (cal, points, ram, *, progress, cancelled)
        self._thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self._computed_text: str | None = None        # the tune text at the last compute (the stale rule)
        self._sliders_at_compute = (None, None, None)
        self._base_res: GridResult | None = None
        self._mod_res: GridResult | None = None
        self._cycle_t = 0.0
        self._playing = False
        self._cycle_mode = False                      # the playhead drives the pointer, not the spinboxes

        lay = QVBoxLayout(self)
        intro = QLabel(INTRO)
        intro.setWordWrap(True)
        lay.addWidget(intro)
        row = QHBoxLayout()
        self.load_btn = QPushButton("Assemble tune into firmware")
        self.load_btn.clicked.connect(self.load)
        self.state = ElidedLabel("Not assembled yet.")
        row.addWidget(self.load_btn)
        row.addWidget(self.state, 1)
        lay.addLayout(row)
        self.tabs = QTabWidget()
        scroll = QScrollArea()           # ticket 36: the Emulator page scrolls inside itself instead
        scroll.setWidgetResizable(True)  # of raising the whole window's minimum past a laptop
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(self.tabs)
        lay.addWidget(scroll, 1)

        self._build_outputs_page()
        self._build_spark_page()
        self._build_advanced_page()

        self.compute_progress.connect(self.progress.setValue)
        self.compute_done.connect(self._on_compute_done)
        self.compute_failed.connect(self._on_compute_failed)
        self.play_timer = QTimer(self)
        self.play_timer.setInterval(int(CYCLE_STEP_MS))
        self.play_timer.timeout.connect(self._play_tick)
        self.poll = QTimer(self)
        self.poll.setInterval(1000)
        self.poll.timeout.connect(self._tick)
        self.poll.start()

    # ----- the Outputs page (ticket 30) -----
    def _build_outputs_page(self):
        page = QWidget()
        pl = QVBoxLayout(page)

        self.disclaimer = QLabel(DISCLAIMER)
        self.disclaimer.setWordWrap(True)
        self.disclaimer.setToolTip(DISCLAIMER)
        pl.addWidget(self.disclaimer)

        r = QHBoxLayout()
        self.compute_btn = QPushButton("Compute")
        self.compute_btn.setToolTip("Run the firmware's own code at every rpm x MAP point of the grid "
                                    "(a few minutes on the real tune; run in the background).")
        self.compute_btn.clicked.connect(self.compute)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self._cancel_compute)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setMaximumWidth(280)
        self.stale_label = ElidedLabel("", max_width=420)
        for w in (self.compute_btn, self.cancel_btn):
            r.addWidget(w)
        r.addWidget(self.progress)
        r.addWidget(self.stale_label, 1)
        pl.addLayout(r)

        sliders = QGridLayout()
        self.max_boost = QSlider(Qt.Horizontal)
        self.max_boost.setRange(0, 255)                 # 0.1 psi a count, like the MPSHFT scalar
        self.o2_trim = QSlider(Qt.Horizontal)
        self.o2_trim.setRange(-25, 25)                  # percent
        self.knock_retard = QSlider(Qt.Horizontal)
        self.knock_retard.setRange(0, 62)               # half degrees: 0..31 deg
        self.slider_labels = {"max_boost": ElidedLabel("", 110), "o2_trim": ElidedLabel("", 110),
                              "knock_retard": ElidedLabel("", 110)}
        spec = (("max_boost", "Max boost", self.max_boost, "psi",
                 "Boost target written to a COPY of the tune for the modified run; the open tune is never edited."),
                ("o2_trim", "O2 feedback trim", self.o2_trim, "%",
                 "Forces the closed-loop fuel-trim RAM cells (RAM input; never edits the tune)."),
                ("knock_retard", "Knock retard", self.knock_retard, "deg",
                 "Forces the per-cylinder knock-retard RAM cells (RAM input; never edits the tune)."))
        for i, (key, name, slider, unit, tip) in enumerate(spec):
            lab = QLabel(name)
            lab.setToolTip(f"{name}: {tip}")
            slider.setToolTip(tip)
            slider.setMaximumWidth(240)
            sliders.addWidget(lab, i, 0)
            sliders.addWidget(slider, i, 1)
            sliders.addWidget(self.slider_labels[key], i, 2)
        pl.addLayout(sliders)
        for key, _n, slider, _u, _t in spec:
            slider.valueChanged.connect(lambda _v, k=key: self._sync_slider_labels(k))
        for slider in (self.max_boost, self.o2_trim, self.knock_retard):
            slider.valueChanged.connect(lambda _v: self._check_stale())

        point_row = QHBoxLayout()
        self.rpm_spin = QSpinBox()
        self.rpm_spin.setRange(0, 8191)
        self.rpm_spin.setValue(3200)
        self.rpm_spin.setToolTip("Manual operating point: engine rpm.")
        self.map_spin = QDoubleSpinBox()
        self.map_spin.setRange(-15.0, 30.0)
        self.map_spin.setValue(7.5)
        self.map_spin.setToolTip("Manual operating point: manifold pressure (psi).")
        self.cycle_slider = QSlider(Qt.Horizontal)
        self.cycle_slider.setRange(0, int(DRIVE_CYCLE[-1][0]))
        self.cycle_slider.setToolTip("Scrub the scripted drive cycle (idle, full boost, back to idle).")
        self.play_btn = QPushButton("Play")
        self.play_btn.setCheckable(True)
        self.play_btn.toggled.connect(self._toggle_play)
        for w in (QLabel("RPM"), self.rpm_spin, QLabel("MAP psi"), self.map_spin,
                  QLabel("Drive cycle"), self.cycle_slider, self.play_btn):
            point_row.addWidget(w)
        pl.addLayout(point_row)

        reads = QGridLayout()
        self.readouts = {}
        for i, s in enumerate(TABLE_SPECS):
            key = "readout_" + s.key
            lab = ElidedLabel("", max_width=300)
            lab.setToolTip(s.note or f"{s.label} at the operating point.")
            self.readouts[s.key] = lab
            reads.addWidget(QLabel(s.label), i, 0)
            reads.addWidget(lab, i, 1)
        for i, (name, key) in enumerate((("Engine speed", "rpm"), ("Manifold pressure", "map"))):
            lab = ElidedLabel("", max_width=300)
            lab.setToolTip("The operating point the readouts and the delta callout refer to.")
            self.readouts[key] = lab
            reads.addWidget(QLabel(name), 4 + i, 0)
            reads.addWidget(lab, 4 + i, 1)
        pl.addLayout(reads)

        self.delta_label = ElidedLabel("")
        self.delta_label.setToolTip("Modified minus baseline at the operating point (validated outputs only).")
        pl.addWidget(self.delta_label)

        self.charts = {
            "RPM": StripChart("RPM", "rpm", 0, 7000),
            "MAP": StripChart("MAP", "psi", -15, 30),
            "SPARK": StripChart("Spark", "deg", -10, 50),
            "FUEL": StripChart("Fuel PW", "ms", 0, 20),
        }
        charts_row = QGridLayout()
        for i, c in enumerate(self.charts.values()):
            c.setMinimumHeight(70)
            charts_row.addWidget(c, i // 2, i % 2)
        pl.addLayout(charts_row, 1)

        self.table_boxes = {}
        self.table_notes = {}
        self.tables = {}
        for s in TABLE_SPECS:
            r2 = QHBoxLayout()
            box = QCheckBox(s.label + ("" if s.validated else " (unvalidated)"))
            box.setChecked(True)
            box.setToolTip(s.note or f"Show or hide the {s.label} table.")
            r2.addWidget(box)
            r2.addStretch(1)
            note = QLabel(s.note)
            note.setWordWrap(True)
            note.setToolTip(s.note)
            pl.addLayout(r2)
            pl.addWidget(note)
            grid = GridView("{:.1f}", f"{s.label} ({s.unit})")
            grid.setMinimumHeight(240)
            pl.addWidget(grid, 1)
            box.toggled.connect(grid.setVisible)
            self.table_boxes[s.key], self.table_notes[s.key], self.tables[s.key] = box, note, grid

        self.delta_grid = DeltaTable()
        self.delta_grid.setMinimumHeight(200)
        dbox = QCheckBox("Delta: modified minus baseline (validated outputs)")
        dbox.setChecked(True)
        dbox.setToolTip("Green: the modification raised the value. Red: it lowered it.")
        dbox.toggled.connect(self.delta_grid.setVisible)
        pl.addWidget(dbox)
        pl.addWidget(self.delta_grid, 1)

        self.tabs.addTab(page, "Outputs")
        self._slider_sync_text = None
        self._sync_sliders_from_cal()
        self._sync_slider_labels("max_boost")
        self._sync_slider_labels("o2_trim")
        self._sync_slider_labels("knock_retard")

    def _build_spark_page(self):
        spark = QWidget()
        sl = QVBoxLayout(spark)
        r = QHBoxLayout()
        self.which = QComboBox()
        self.which.addItems(["Full throttle", "Part throttle"])
        go = QPushButton("Run SparkAdvance over rpm x MAP")
        go.clicked.connect(self.spark)
        r.addWidget(self.which)
        r.addWidget(go)
        r.addStretch(1)
        sl.addLayout(r)
        self.spark_msg = QLabel("Runs the firmware's SparkAdvance at each grid point (warm, no knock, no nitrous) and "
                                "compares it with the Tune tab's timing view.")
        self.spark_msg.setWordWrap(True)
        sl.addWidget(self.spark_msg)
        self.grid = GridView("{:.1f}", "Spark (deg)")
        sl.addWidget(self.grid, 1)
        self.tabs.addTab(spark, "Spark check")

    def _build_advanced_page(self):
        adv = QWidget()
        al = QVBoxLayout(adv)
        run = QWidget()
        rl = QVBoxLayout(run)
        r = QHBoxLayout()
        self.routine = QComboBox()
        self.routine.setEditable(True)
        self.routine.setMinimumWidth(320)
        self.routine.setInsertPolicy(QComboBox.NoInsert)
        self.outputs = QLineEdit(placeholderText="Outputs to show, e.g. CalculatedSparkAdvance")
        go = QPushButton("Run")
        go.clicked.connect(self.run)
        for w in (QLabel("Routine"), self.routine, self.outputs, go):
            r.addWidget(w)
        rl.addLayout(r)
        split = QSplitter()
        self.inputs = QTableWidget(8, 2)
        self.inputs.setHorizontalHeaderLabels(["RAM input", "Value (0-255)"])
        self.inputs.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.out = QPlainTextEdit(readOnly=True)
        split.addWidget(self.inputs)
        split.addWidget(self.out)
        rl.addWidget(split, 1)
        al.addWidget(QLabel("Routine-level runner: you set the RAM inputs and call one routine on the "
                            "interpreter. The Outputs screen above is the modelled full-board path."))
        al.addWidget(run, 1)
        self.tabs.addTab(adv, "Advanced")
        self._preset()

    # ----- sliders -----
    def _sync_sliders_from_cal(self):
        """Start Max boost at the tune's own value (the modified run must not
        differ from the tune until the user moves the slider)."""
        cal = self.cal()
        t = cal.by_name.get("MPSHFT") if cal else None
        raw = t.data[0].value if t and t.data else 0
        self.max_boost.blockSignals(True)
        self.max_boost.setValue(max(0, min(255, int(raw))))
        self.max_boost.blockSignals(False)
        self._slider_sync_text = cal.text() if cal else None
        for k in ("max_boost", "o2_trim", "knock_retard"):
            self._sync_slider_labels(k)

    def _sync_slider_labels(self, key):
        labels = {"max_boost": f"{self.max_boost.value() / 10.0:.1f} psi",
                  "o2_trim": f"{self.o2_trim.value():+d} %",
                  "knock_retard": f"{self.knock_retard.value() / 2.0:.1f} deg"}
        self.slider_labels[key].setText(labels[key])

    # ----- gating, compute, stale -----
    def can_compute(self) -> tuple[bool, str]:
        """The same channel-availability rules the tab already applies when it
        assembles: an open tune, the firmware ASM, and (new for the psi grid)
        a tune that carries the WOTMAP axis that turns psi into MAP counts."""
        if not self.cal():
            return False, "Open a calibration first."
        asm = self.asm_path()
        if not asm or not Path(asm).exists():
            return False, "Set the firmware ASM in File > Settings first: the Outputs screen runs the real firmware code."
        if map_psi_to_counts(self.cal(), 0.0) is None:
            return False, "This tune has no MAP-vs-count axis (WOTMAP), so psi cannot be turned into MAP counts for the grid."
        return True, ""

    def _update_gating(self):
        ok, why = self.can_compute()
        self.compute_btn.setEnabled(ok)
        if not ok and not self._mod_res:
            self.state.setText(why)
        elif not ok:
            pass
        return ok

    def _grid_points(self, cal) -> list:
        points = []
        for psi in GRID_MAP_PSI:
            counts = map_psi_to_counts(cal, psi)
            if counts is None:
                continue
            for rpm in GRID_RPM_POINTS:
                points.append((rpm, counts))
        return points

    def _default_runner(self, cal, points, ram, *, progress=None, cancelled=None):
        from ..emu.firmware import Firmware
        fw = Firmware(self.asm_path(), cal)
        return compute_grid(fw, points, ram_inputs=ram, progress=progress, cancelled=cancelled)

    def compute(self):
        ok, why = self.can_compute()
        if not ok:
            self.state.setText(why)
            return
        if self._thread:
            return
        live = self.cal()
        base_cal = self.saved() or live
        mod_cal = modified_cal_copy(live, self.max_boost.value() / 10.0)
        points = self._grid_points(mod_cal)
        ram = {}
        ram.update(o2_trim_ram(self.o2_trim.value()))
        ram.update(knock_retard_ram(self.knock_retard.value() / 2.0))
        self._cancel.clear()
        self.progress.setValue(0)
        self.compute_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        self.state.setText("Computing the grid in the background...")
        self._computed_text = live.text()          # the stale rule's reference point
        self._sliders_at_compute = (self.max_boost.value(), self.o2_trim.value(), self.knock_retard.value())
        started = time.monotonic()
        runner = self.grid_runner or self._default_runner

        def job():
            try:
                base = runner(base_cal, points, ram, progress=self._emit_progress,
                              cancelled=self._cancel.is_set)
                if self._cancel.is_set():
                    self.compute_done.emit(base, base)
                    return
                mod = base if mod_cal.text() == base_cal.text() else \
                    runner(mod_cal, points, ram, progress=self._emit_progress, cancelled=self._cancel.is_set)
                self._elapsed = time.monotonic() - started
                self.compute_done.emit(base, mod)
            except Exception as e:
                self.compute_failed.emit(str(e))

        self._thread = threading.Thread(target=job, daemon=True)
        self._thread.start()

    def _emit_progress(self, frac: float):
        self.compute_progress.emit(int(frac * 100))

    def _cancel_compute(self):
        self._cancel.set()
        self.state.setText("Cancelling...")

    def _on_compute_done(self, base: GridResult, mod: GridResult):
        self._thread = None
        self._base_res, self._mod_res = base, mod
        self.cancel_btn.setEnabled(False)
        cancelled = self._cancel.is_set()
        for s in TABLE_SPECS:
            self._fill_table(s, mod)
        self._fill_delta()
        self._update_readouts()
        self._refresh_charts()
        n_points = len(base.points)
        shown = sum(1 for row in mod.tables["spark"] for v in row if v is not None)
        hidden = n_points - shown
        if cancelled:
            self.state.setText(f"Compute cancelled: {shown} of {n_points} grid points completed.")
        else:
            msg = f"Computed {shown} of {n_points} grid points"
            if getattr(self, "_elapsed", None):
                msg += f" in {self._elapsed:.0f} s"
            if hidden:
                msg += f"; {hidden} failed their validity check and are shown blank (see the note under each table)"
            self.state.setText(msg + ".")
        self._update_gating()

    def _on_compute_failed(self, err: str):
        self._thread = None
        self.cancel_btn.setEnabled(False)
        self.state.setText(f"Compute failed: {err}")
        self._update_gating()

    def _fill_table(self, s: TableSpec, res: GridResult):
        maps = sorted({m for _r, m in res.points})
        rpms = sorted({r for r, _ in res.points})
        rows = [f"{psi:+.0f} psi" for psi in maps[::-1]]
        cols = [f"{rpm:.0f}" for rpm in rpms]
        z = [[res.tables[s.key][r][c] for c in range(len(rpms))] for r in range(len(maps))[::-1]]
        tips = {}
        for (r, c), why in res.invalid.items():
            tips[(len(maps) - 1 - r, c)] = "Number hidden: " + why
        self.tables[s.key].set_grid(rows, cols, z, tips)
        extra = ""
        hidden = sum(1 for row in res.tables[s.key] for v in row if v is None)
        if hidden:
            extra = f" {hidden} of {len(maps) * len(rpms)} points are blank: the run failed its validity check there."
        self.table_notes[s.key].setText(s.note + extra)

    def _fill_delta(self):
        base, mod = self._base_res, self._mod_res
        if not base or not mod:
            return
        maps = sorted({m for _r, m in mod.points})
        rpms = sorted({r for r, _ in mod.points})
        rows = [f"{psi:+.0f} psi" for psi in maps[::-1]]
        cols = [f"{rpm:.0f}" for rpm in rpms]
        spec = next(s for s in TABLE_SPECS if s.key == "spark")
        b = [[base.tables[spec.key][r][c] for c in range(len(rpms))] for r in range(len(maps))[::-1]]
        m = [[mod.tables[spec.key][r][c] for c in range(len(rpms))] for r in range(len(maps))[::-1]]
        self.delta_grid.fill(rows, cols, b, m, spec.unit)

    # ----- pointer, readouts, delta callout -----
    def _pointer(self) -> tuple[float, float]:
        if self._cycle_mode:
            return cycle_point(self._cycle_t)
        return float(self.rpm_spin.value()), float(self.map_spin.value())

    def _update_readouts(self):
        rpm, psi = self._pointer()
        self.readouts["rpm"].setText(f"{rpm:.0f} rpm")
        self.readouts["map"].setText(f"{psi:+.1f} psi")
        res = self._mod_res
        if not res:
            for s in TABLE_SPECS:
                self.readouts[s.key].setText("")
            self.delta_label.setText("")
            return
        vals = grid_interpolate(res, GRID_RPM_POINTS, GRID_MAP_PSI, rpm, psi)
        for s in TABLE_SPECS:
            v = vals.get(s.key)
            if v is None:
                self.readouts[s.key].setText("–")
                continue
            text = f"{v:.1f} {s.unit}"
            if not s.validated:
                text += " (unvalidated)"
            self.readouts[s.key].setText(text)
        self._update_delta_callout(rpm, psi)

    def _update_delta_callout(self, rpm: float, psi: float):
        base, mod = self._base_res, self._mod_res
        if not base or not mod:
            self.delta_label.setText("")
            return
        b = grid_interpolate(base, GRID_RPM_POINTS, GRID_MAP_PSI, rpm, psi)
        m = grid_interpolate(mod, GRID_RPM_POINTS, GRID_MAP_PSI, rpm, psi)
        parts = [f"At {rpm:.0f} rpm, {psi:+.1f} psi:"]
        for s in TABLE_SPECS:
            if not s.validated:
                continue
            bv, mv = b.get(s.key), m.get(s.key)
            if bv is None or mv is None:
                parts.append(f"{s.label} not shown (a run failed at this point)")
                continue
            parts.append(f"{s.label.lower()} baseline {bv:.1f} {s.unit}, modified {mv:.1f} {s.unit} "
                         f"({mv - bv:+.1f})")
        self.delta_label.setText("; ".join(parts))

    # ----- drive cycle -----
    def _set_cycle_t(self, t_ms: float):
        self._cycle_t = max(0.0, min(float(DRIVE_CYCLE[-1][0]), t_ms))
        self._cycle_mode = True
        self.cycle_slider.blockSignals(True)
        self.cycle_slider.setValue(int(self._cycle_t))
        self.cycle_slider.blockSignals(False)
        self._update_readouts()
        self._refresh_charts()

    def _toggle_play(self, on: bool):
        self._playing = on
        self.play_btn.setText("Pause" if on else "Play")
        if on:
            if self._cycle_t >= DRIVE_CYCLE[-1][0]:
                self._set_cycle_t(0.0)
            self.play_timer.start()
        else:
            self.play_timer.stop()

    def _play_tick(self):
        t = self._cycle_t + CYCLE_STEP_MS
        if t >= DRIVE_CYCLE[-1][0]:
            self._set_cycle_t(DRIVE_CYCLE[-1][0])
            self.play_btn.setChecked(False)
            return
        self._set_cycle_t(t)

    def _cycle_series(self, key: str, upto_ms: float) -> list:
        pts = []
        t = 0.0
        while t <= upto_ms:
            rpm, psi = cycle_point(t)
            if key == "RPM":
                v = rpm
            elif key == "MAP":
                v = psi
            else:
                if not self._mod_res:
                    v = None
                else:
                    vals = grid_interpolate(self._mod_res, GRID_RPM_POINTS, GRID_MAP_PSI, rpm, psi)
                    v = vals.get("spark" if key == "SPARK" else "fuel_pw")
            pts.append((t / 1000.0, v))
            t += CYCLE_STEP_MS
        return pts

    def _refresh_charts(self):
        for key, chart in self.charts.items():
            chart.set_window(self._cycle_series(key, self._cycle_t))

    # ----- stale -----
    def _check_stale(self):
        if self._computed_text is None:
            return
        whys = []
        cal = self.cal()
        if cal and cal.text() != self._computed_text:
            whys.append("the tune changed")
        if (self.max_boost.value(), self.o2_trim.value(), self.knock_retard.value()) != self._sliders_at_compute:
            whys.append("a slider moved")
        if whys:
            self.stale_label.setText("Results are stale (" + ", ".join(whys) + " since the last compute): press Compute.")
        else:
            self.stale_label.setText("")

    def _tick(self):
        cal = self.cal()
        if cal and not self._thread and cal.text() != self._slider_sync_text:
            self._sync_sliders_from_cal()     # a different tune is open: start the slider from its value
        self._update_gating()
        self._check_stale()

    def stop_worker(self):
        self._cancel.set()
        t = self._thread
        if t and t.is_alive():
            t.join(timeout=5.0)
        self._thread = None

    # ----- the existing paths (Spark check; Advanced runner) -----
    def _preset(self):
        self.routine.setEditText("SparkAdvance_TempAboveTMPSWP")
        self.outputs.setText("CalculatedSparkAdvance")
        for i, (k, v) in enumerate((("EngineRpm_HB", "125"), ("MapValue", "116"), ("BitFlags_4f", "0x81"))):
            self.inputs.setItem(i, 0, QTableWidgetItem(k))
            self.inputs.setItem(i, 1, QTableWidgetItem(v))

    def load(self) -> bool:
        from ..emu.firmware import Firmware
        cal, asm = self.cal(), self.asm_path()
        if not cal:
            QMessageBox.information(self, "Emulator", "Open a calibration first.")
            return False
        if not asm or not Path(asm).exists():
            QMessageBox.information(self, "Emulator", "Set the firmware ASM in File > Settings first.")
            return False
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            self.fw = Firmware(asm, cal)
        except Exception as e:
            QMessageBox.critical(self, "Emulator", f"Couldn't assemble: {e}")
            return False
        finally:
            QApplication.restoreOverrideCursor()
        names = self.fw.routines()
        cur = self.routine.currentText()
        self.routine.clear()
        self.routine.addItems(names)
        self.routine.setEditText(cur)
        comp = QCompleter(names)
        comp.setCaseSensitivity(Qt.CaseInsensitive)
        comp.setFilterMode(Qt.MatchContains)
        self.routine.setCompleter(comp)
        self.state.setText(f"Assembled {Path(asm).name} with {cal.path.name}: {len(names)} routines. "
                           "Re-assemble after editing the tune.")
        return True

    def spark(self):
        from ..emu.firmware import spark_check
        if not self.fw and not self.load():
            return
        cal = self.cal()
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            sc = spark_check(self.fw, cal, full=self.which.currentIndex() == 0)
        except Exception as e:
            QMessageBox.critical(self, "Emulator", str(e))
            return
        finally:
            QApplication.restoreOverrideCursor()
        rows = list(range(len(sc.map_psi)))[::-1]
        z = [[sc.firmware[r][c] for c in range(len(sc.rpm))] for r in rows]
        tips = {}
        for i, r in enumerate(rows):
            for c in range(len(sc.rpm)):
                if sc.firmware[r][c] != sc.model[r][c]:
                    tips[(i, c)] = f"Firmware {sc.firmware[r][c]:.1f}°, suite model {sc.model[r][c]:.1f}°"
        self.grid.set_grid([f"{sc.map_psi[r]:+.0f} psi" for r in rows], [f"{x:.0f}" for x in sc.rpm], z, tips)
        bad = sc.mismatches
        n = len(sc.rpm) * len(sc.map_psi)
        self.spark_msg.setText(f"The firmware and the suite's timing model agree at all {n} points." if not bad else
                               f"{len(bad)} of {n} points differ (hover a cell). First: {bad[0][0]:.0f} rpm, "
                               f"{bad[0][1]:+.0f} psi: firmware {bad[0][2]:.1f}°, model {bad[0][3]:.1f}°.")

    def run(self):
        if not self.fw and not self.load():
            return
        inputs = {}
        for i in range(self.inputs.rowCount()):
            k, v = self.inputs.item(i, 0), self.inputs.item(i, 1)
            if k and k.text().strip():
                try:
                    inputs[k.text().strip()] = int((v.text() if v else "0").strip(), 0)
                except ValueError:
                    QMessageBox.warning(self, "Emulator", f"{k.text()}: value must be a number (12, 0x0C, 0b1100).")
                    return
        outs = [o.strip() for o in self.outputs.text().replace(",", " ").split() if o.strip()]
        try:
            r = self.fw.run(self.routine.currentText().strip(), inputs, outs)
        except Exception as e:  # unknown symbol, unimplemented opcode, runaway loop
            self.out.setPlainText(f"Stopped: {e}")
            return
        lines = [f"Returned after {r.steps} instructions.", ""]
        lines += [f"{k} = {v} (0x{v:02X})" for k, v in r.ram.items()]
        lines += ["", "RAM writes, in order:"] + [f"  {n} <- {v} (0x{v:02X})" for n, v in r.writes[:200]]
        self.out.setPlainText("\n".join(lines))
