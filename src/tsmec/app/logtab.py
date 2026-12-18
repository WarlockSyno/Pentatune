"""The Log tab: live gauges and charts from the ECU, recording and replay, plus the Analyze tab."""
from __future__ import annotations

import threading
import time
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QHeaderView, QLabel,
                               QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSplitter, QTabWidget,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from ..cal.parser import CalFile
from ..analysis.report import analyze, format_report, load_log
from ..logger.channels import DEFAULT_NAMES, SIMULATED, load_channels, pick
from ..logger.logfile import LogWriter
from ..logger.sources import SerialSource, SimulatedSource
from .dashboard import Dashboard
from .livedata import STORE
from .panels import BoostPanel, DynoView, KnockPanel, WatchdogPanel
from .settings import _settings, str_list
from .tunetab import AutoTunePanel
from .widgets import GridView, StripChart, TallButton, TallSlider

# ---------------------------------------------------------------- Log

STALE_S = 5.0        # a live source with no sample for this long shows as Stale (ticket 38)


class _Pump(QObject):
    sample = Signal(float, dict)
    failed = Signal(str)
    stopped = Signal()


SIM = "Simulated data"


class LogTab(QWidget):
    """MP Scan's job: live gauges and charts from the ECU, recording, and replay of a saved log."""
    sample_seen = Signal(dict)
    source_changed = Signal(str)     # what feeds the gauges changed: Live adapter / Replay of ... (ticket 38)
    GAUGES = (("RPM", "rpm", 0, 8000), ("BOOST", "psi", -15, 30), ("AFRatio", "AFR", 10, 18),
              ("FINADV", "deg", -64, 64), ("WGDC", "%", 0, 100), ("KNOCK", "deg", 0, 10))
    # more channels the dashboard can show (anything else logged is added with a 0-100 range)
    EXTRA = (("COOL", "degF", -40, 260), ("MAP", "psi", 0, 45), ("BARO", "psi", 10, 16), ("TPSV", "V", 0, 5),
             ("VEHSPD", "mph", 0, 160), ("WBAFR", "AFR", 10, 18), ("BATTV", "V", 8, 16))

    def __init__(self, asm_path):
        super().__init__()
        self.asm_path = asm_path      # callable returning the ASM path or ""
        self.map_bar = 2.0
        self.afr = (10.0, 20.0)
        self.overboost: float | None = None
        self.cal: CalFile | None = None
        self.notes_getter = lambda: {}          # table notes for pull packs (set by the main window)
        self.known_good_getter = lambda: False
        lay = QVBoxLayout(self)
        row = QHBoxLayout()          # ticket 36: the source controls sit in their own short row
        self.port = QComboBox()      # so they don't force a 1000+ px window minimum
        self.port.setMinimumWidth(140)
        refresh = QPushButton("Refresh ports")
        refresh.clicked.connect(self.refresh_ports)
        pickb = QPushButton("Channels...")
        pickb.clicked.connect(self.pick_channels)
        self.record = QCheckBox("Record to file")
        self.btn = TallButton("Start")       # ticket 41: real hit targets (44 px minimumSizeHint)
        self.btn.clicked.connect(self.toggle)
        replay = QPushButton("Replay log...")
        replay.clicked.connect(self.open_replay)
        mark = TallButton("Marker (M)")
        mark.setToolTip("Mark this moment in the log, with an optional note (while recording or replaying)")
        mark.setShortcut("M")
        mark.clicked.connect(self.add_marker)
        self.mark_btn = mark
        from ..logger.rolling import PROFILES, Rolling, WotTrigger
        self.profile = QComboBox()
        self.profile.setToolTip("Channel profile: a named set of channels to log (takes effect at the next Start)")
        self._fill_profiles()
        self.profile.activated.connect(self._pick_profile)
        self.src_label = QLabel("Source")
        for w in (self.src_label, self.port, refresh, pickb, self.profile):
            row.addWidget(w)
        row.addStretch(1)
        lay.addLayout(row)
        row2 = QHBoxLayout()
        self.rolling = Rolling(600)
        self.save_last = QPushButton("Save last 10 min")
        self.save_last.setToolTip("The last 10 minutes are always kept while logging, recording or not: save them "
                                  "as a log after something happened")
        self.save_last.clicked.connect(self._save_last_clicked)   # clicked(bool) would arrive as `path`
        self.wot = QCheckBox("WOT trigger")
        self.wot.setToolTip("At full throttle (TPS 4.0 V+): mark the recording, or if not recording, save the pull "
                            "(with 5 s before it) to the reports folder. Re-arms when the throttle is closed and "
                            "rpm is below 2000.")
        self.wot.setChecked(_settings().value("log/wot_trigger", False) in (True, "true"))
        self.wot.toggled.connect(lambda on: _settings().setValue("log/wot_trigger", on))
        self.trigger = WotTrigger()
        self.pull_writer: LogWriter | None = None
        self.reconnect = QCheckBox("Reconnect if the link drops")
        self.reconnect.setToolTip("If the logger cable or ECU drops out, keep trying every 3 s (up to a minute) and "
                                  "carry on in the same recording")
        self.reconnect.setChecked(_settings().value("log/reconnect", True) not in (False, "false"))
        self.reconnect.toggled.connect(lambda on: _settings().setValue("log/reconnect", on))
        for w in (self.record, self.btn, mark, self.save_last, self.wot, self.reconnect):
            row2.addWidget(w)
        row2.addStretch(1)
        row2.addWidget(replay)
        lay.addLayout(row2)
        self.PROFILES = PROFILES
        self.replay_bar = QWidget()
        rb = QHBoxLayout(self.replay_bar)
        rb.setContentsMargins(0, 0, 0, 0)
        self.play = TallButton("Play")       # ticket 41: real hit targets
        self.play.clicked.connect(self._play)
        self.slider = TallSlider(Qt.Horizontal)
        self.slider.valueChanged.connect(self._show_at)
        self.cursor = QLabel()
        self.marks = QComboBox()
        self.marks.setToolTip("Jump to a marker")
        self.marks.activated.connect(self._jump_mark)
        self.stop_replay = TallButton("Close replay")
        self.stop_replay.setToolTip("Stop the replay; the gauges then have no source until you Start logging")
        self.stop_replay.clicked.connect(self.close_replay)
        for w in (self.play, self.slider, self.cursor, self.marks, self.stop_replay):
            rb.addWidget(w)
        rb.setStretch(1, 1)
        self.replay_bar.hide()
        lay.addWidget(self.replay_bar)
        from .ostcompare import HitBar
        self.hitbar = HitBar()
        self.hitbar.jump.connect(lambda i: self.slider.setValue(i))
        self.hitbar.range_changed.connect(self._range)
        self.hits_label = QLabel("Select a curve point in the Tune tab to see the samples that used it; drag "
                                 "across this bar to pick a time range (double-click clears it).")
        self.hits_label.setStyleSheet("color: gray")
        self.hits_label.setWordWrap(True)
        self.next_hit = QPushButton("Next hit")
        self.next_hit.clicked.connect(self._next_hit)
        self.next_hit.setEnabled(False)
        hb = QHBoxLayout()
        hb.addWidget(self.hits_label, 1)
        hb.addWidget(self.next_hit)
        self.hits_box = QWidget()
        hv = QVBoxLayout(self.hits_box)
        hv.setContentsMargins(0, 0, 0, 0)
        hv.addWidget(self.hitbar)
        hv.addLayout(hb)
        self.hits_box.hide()
        lay.addWidget(self.hits_box)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.status = QLabel("")
        lay.addWidget(self.status)
        self.source_label = QLabel("")           # persistent source + age line (ticket 38)
        self.source_label.setStyleSheet("color: gray")
        lay.addWidget(self.source_label)
        self.source_timer = QTimer(self)
        self.source_timer.timeout.connect(lambda: self.source_label.setText(self.source_line()))
        self.source_timer.start(1000)
        self.banner = QLabel("")
        self.banner.setStyleSheet("background:#d64545;color:white;font-weight:bold;padding:6px;border-radius:4px")
        self.banner.setWordWrap(True)
        self.banner.hide()
        self.banner_timer = QTimer(self)
        self.banner_timer.setSingleShot(True)
        self.banner_timer.timeout.connect(self.banner.hide)
        lay.addWidget(self.banner)
        self.dash = Dashboard()
        self.dash.setToolTip("Right-click a gauge to change its channel, range, warning or style; "
                             "the layout is saved")
        self.dash.set_channels(self.GAUGES + self.EXTRA)
        self.dash.load(_settings())
        self.dash.changed.connect(lambda: self.dash.save(_settings()))
        split = QSplitter()
        charts = QWidget()
        cl = QVBoxLayout(charts)
        self.charts = {
            "RPM": StripChart("RPM", "rpm", 0, 7000),
            "BOOST": StripChart("BOOST", "psi", -15, 30),
            "AFRatio": StripChart("AFRatio", "AFR", 10, 18),
            "WGDC": StripChart("WGDC", "%", 0, 100),
            "FINADV": StripChart("FINADV", "deg", -64, 64),
            "KNOCK": StripChart("KNOCK", "deg", 0, 10),
        }
        for c in self.charts.values():
            cl.addWidget(c)
        self.values = QTableWidget(0, 2)
        self.values.setHorizontalHeaderLabels(["Channel", "Value"])
        self.values.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.values.setEditTriggers(QTableWidget.NoEditTriggers)
        self.autotune = AutoTunePanel()
        self.autotune.run_log.clicked.connect(self._autotune_log)
        self.watchdog = WatchdogPanel()
        self.watchdog.alarm.connect(self._alarm)
        self.boost = BoostPanel()
        self.boost.run_log.clicked.connect(lambda: self._tune_log(self.boost))
        self.knock = KnockPanel()
        self.knock.run_log.clicked.connect(lambda: self._tune_log(self.knock))
        side = QTabWidget()
        side.addTab(self.values, "Values")
        side.addTab(self.watchdog, "Alarms")
        side.addTab(self.autotune, "Fuel")
        side.addTab(self.boost, "Boost")
        side.addTab(self.knock, "Knock")
        from .tunetools import LearnedPanel
        self.learned = LearnedPanel()
        side.addTab(self.learned, "Learned")
        self.side = side
        split.addWidget(charts)
        split.addWidget(side)
        split.setSizes([760, 420])
        body = QWidget()                 # ticket 36: dashboard and charts scroll inside the tab
        bl = QVBoxLayout(body)           # instead of forcing a >1000 px minimum onto every tab
        bl.setContentsMargins(0, 0, 0, 0)
        bl.addWidget(self.dash)
        bl.addWidget(split, 1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(body)
        lay.addWidget(scroll, 1)
        self.src = None
        self.wb = None
        self._last_t = 0.0
        self.last_seen = 0.0     # monotonic time of the last sample, for the status light
        self.last_vals: dict = {}
        self.replay_path = ""
        self._derived_chans: list = []   # channels load_log derived (ticket 49: MAP from MAPV)
        self._source_kind = "none"       # none | replay | sim | live (ticket 38)
        self._source_name = ""
        self.writer: LogWriter | None = None
        self.rows: list[dict] = []
        self._rows: dict[str, int] = {}
        self._model_row: int | None = None   # the Values row for ModelAFR (only while a tune is open)
        self._wb_missing_since: float | None = None
        self._wb_down = False
        self._retry = None            # (port, channels, attempts) while reconnecting
        self._chans = None
        self.pump = None
        self._gen = 0
        self._store_n = 0
        self.port.currentTextChanged.connect(lambda _: self._sync_controls())
        self.refresh_ports()
        self._sync_controls()

    def _sync_controls(self):
        """Show/enable Log tab controls only when they apply to the current source and session."""
        self.save_last.setEnabled(bool(self.rolling.rows))
        self.mark_btn.setEnabled(bool(self.writer or self.rows))
        self.reconnect.setVisible(self.port.currentText() != SIM)

    def source_line(self) -> str:
        """What is feeding the gauges right now, with its age (ticket 38):
        Live adapter / Replay of <file> / Simulated / Stale."""
        if self._source_kind == "replay":
            i = self.slider.value()
            r = self.rows[i] if self.rows else {}
            t = r.get("t")
            where = f"t={t:.2f}s" if t is not None else f"sample {i + 1}/{len(self.rows)}"
            derived = " · MAP derived from MAPV" if "MAP" in self._derived_chans else ""
            return f"Replay of {self._source_name}{derived} · {where}"
        if self._source_kind in ("sim", "live"):
            age = time.monotonic() - self.last_seen
            if age > STALE_S:
                return f"Stale · last sample {age:.0f}s ago ({self._source_name})"
            return f"{'Live adapter ' if self._source_kind == 'live' else 'Simulated '}{self._source_name}" \
                   f" · last sample {age:.1f}s ago"
        return "Source: none"

    def _set_replay_active(self, on: bool):
        """While a replay drives the gauges, the source picker and Start step aside (ticket 38)."""
        self.port.setEnabled(not on)
        self.btn.setEnabled(not on)
        self.src_label.setText("Source (replay)" if on else "Source")
        self.port.setToolTip("A replay is driving the gauges; close it to log live" if on else "")
        self.btn.setToolTip("Close the replay first: it is feeding the gauges" if on else "")

    def refresh_ports(self):
        if self.src:
            return               # the combo shows the port being logged; it's refreshed after Stop
        self.port.clear()
        self.port.addItem(SIM)
        from .. import portwatch
        for p in portwatch.comports():
            self.port.addItem(p.device)
        want = _settings().value("log_port", "")
        if want and self.port.findText(want) >= 0:
            self.port.setCurrentIndex(self.port.findText(want))
        self._sync_controls()

    def set_cal(self, cal: CalFile | None):
        self.cal = cal
        self.map_bar = cal.map_bar if cal else 2.0
        self._sync_model_row()
        from ..logger.channels import afr_range
        self.afr = afr_range(cal)
        self.overboost = cal.value("MPSHFT") if cal and "MPSHFT" in cal.by_name else None
        self.charts["BOOST"].limit = self.overboost
        self.charts["BOOST"].update()
        self.dash.set_channel_warn("BOOST", self.overboost)
        self.autotune.set_cal(cal)
        self.watchdog.set_cal(cal)
        self.boost.set_cal(cal)
        self.knock.set_cal(cal)
        asm = self.asm_path()
        if asm and Path(asm).exists():
            from ..cal.tuningmode import adaptive_channels
            try:
                self.learned.set_channels(adaptive_channels(asm, self.map_bar))
            except Exception:   # an ASM the tags can't be read from: just no learned view
                self.learned.set_channels([])

    def _alarm(self, a):
        self.banner.setText(f"⚠  {a.message}")
        self.banner.show()
        self.banner_timer.start(6000)

    def _start_wideband(self) -> str:
        port, kind = _settings().value("wb_port", ""), _settings().value("wb_kind", "aem")
        if not port:
            return ""
        from ..logger.wideband import WidebandReader
        try:
            self.wb = WidebandReader(port, kind)
        except Exception as e:
            QMessageBox.warning(self, "Wideband", f"Couldn't open the wideband on {port}: {e}\nLogging without it.")
            return ""
        return f", wideband on {port}"

    def _chosen(self) -> list[str]:
        v = _settings().value("channels", "")
        return [n for n in v.split(",") if n] if isinstance(v, str) and v else list(DEFAULT_NAMES)

    def _channels(self):
        asm = self.asm_path()
        if asm and Path(asm).exists():
            return pick(load_channels(asm, self.map_bar, self.afr), self._chosen()), Path(asm).name
        return SIMULATED, None

    def pick_channels(self):
        from .dialogs import ChannelPicker
        asm = self.asm_path()
        if not asm or not Path(asm).exists():
            QMessageBox.information(self, "Channels", "Set the firmware ASM in File > Settings first: the channel "
                                                      "list comes from its ;MPScan tags.")
            return
        dlg = ChannelPicker(self, load_channels(asm, self.map_bar, self.afr), self._chosen())
        if dlg.exec() == QDialog.Accepted:
            _settings().setValue("channels", ",".join(dlg.chosen()))

    @property
    def gauges(self) -> dict:
        """Channel -> gauge widget on the dashboard (first gauge per channel)."""
        out = {}
        for slot, g in zip(self.dash.slots, self.dash.gauges):
            out.setdefault(slot.channel, g)
        return out

    def _set_names(self, names):
        known = {n for n, *_ in self.GAUGES + self.EXTRA}
        more = tuple((n, "", 0, 100) for n in names if n not in known)
        if more:
            self.dash.set_channels(self.GAUGES + self.EXTRA + more)
        self.values.setRowCount(len(names))
        for i, n in enumerate(names):
            self.values.setItem(i, 0, QTableWidgetItem(n))
            self.values.setItem(i, 1, QTableWidgetItem(""))
        self._rows = {n: i for i, n in enumerate(names)}
        self._sync_model_row()

    def toggle(self):
        if self.rows:            # a replay is driving the gauges; Start must not silently discard
            return               # it (ticket 38) — close it with Close replay first
        if self._retry:          # stop while reconnecting
            self._retry = None
            if self.src:
                self.src.close()        # a reconnect attempt may already be running
            self.src = None
            self._gen += 1             # its late signals are ignored
            self._finish_stop()
            return
        if self.src:
            self.src.close()
            self.btn.setEnabled(False)
            self.status.setText("Stopping...")
            return
        self._stop_replay()
        chans, asm_name = self._channels()
        if self.port.currentText() == SIM:
            self.src = SimulatedSource(chans if asm_name else SIMULATED)
            where = "simulated data"
            self._source_kind, self._source_name = "sim", SIM
        else:
            if not asm_name:
                QMessageBox.warning(self, "Log", "Set the firmware ASM in Settings first: channel addresses come from it.")
                return
            try:
                self.src = SerialSource(self.port.currentText(), chans)
            except Exception as e:  # port busy, missing driver, no pyserial
                QMessageBox.critical(self, "Log", f"Couldn't open {self.port.currentText()}: {e}")
                return
            where = f"{self.port.currentText()} (channels from {asm_name})"
            self._source_kind, self._source_name = "live", self.port.currentText()
            from .. import portwatch
            portwatch.confirm(_settings(), "log", self.port.currentText())
        where += self._start_wideband()
        names = [c.name for c in self.src.channels] + (["WBAFR"] if self.wb else [])
        self._set_names(names)
        for c in self.charts.values():
            c.set_window([])
        if self.record.isChecked():
            from .. import appdata
            path, _ = QFileDialog.getSaveFileName(self, "Record log to",
                                                  str(appdata.logs_dir() / f"tsmec_{datetime.now():%Y%m%d_%H%M%S}.csv"),
                                                  "Log (*.csv)")
            if path:
                self.writer = LogWriter(path, names, note=where)
                _settings().setValue("last_log", path)
        self.dash.clear_values()     # fresh high/low marks and no stale values from the last session
        self.rolling.clear()
        self.watchdog.dog.reset()       # t restarts at 0: old alarm times would mute the new session
        self.trigger = type(self.trigger)()
        self._chans = chans
        self.btn.setText("Stop")
        STORE.set_source(self._source_kind, self._source_name)
        self.source_changed.emit(self.source_line())
        self.source_label.setText(self.source_line())
        self.status.setText(f"Logging from {where}" + (f", recording to {self.writer.f.name}" if self.writer else ""))
        from . import eventlog
        from .keepawake import AWAKE
        eventlog.add("log", f"Logging started from {where}" + (f", recording to {Path(self.writer.f.name).name}"
                                                                if self.writer else ""))
        AWAKE.hold("logging")
        self._sync_controls()
        self._run_source()

    def _stale(self) -> bool:
        """A signal from a run that was stopped or replaced."""
        s = self.sender()
        return isinstance(s, _Pump) and getattr(s, "gen", self._gen) != self._gen

    def _run_source(self):
        self._gen += 1
        pump = _Pump()
        pump.gen = self._gen
        pump.sample.connect(self._on_sample)
        pump.failed.connect(self._on_failed)
        pump.stopped.connect(self._on_stopped)
        self.pump = pump
        src = self.src
        self._t_offset = self._last_t if self._retry else 0.0

        def run():
            try:
                for t, vals in src.samples():
                    pump.sample.emit(t, vals)
            except Exception as e:  # link errors end the session, they don't crash the app
                pump.failed.emit(str(e))
            pump.stopped.emit()
        threading.Thread(target=run, daemon=True).start()

    def _derived(self, vals: dict) -> dict:
        boost = vals["MAP"] - vals.get("BARO", 14.7) if "MAP" in vals else vals.get("BOOST")
        knock = max((vals[k] for k in ("RT1", "RT2", "RT3", "RT4", "PkRT") if k in vals), default=vals.get("KNOCK"))
        out = {"BOOST": boost, "KNOCK": knock, "AFRatio": vals.get("WBAFR", vals.get("AFRatio"))}
        model = self._model_afr(vals)
        if model is not None:
            out["ModelAFR"] = model
        return out

    def _model_afr(self, vals: dict) -> float | None:
        """AFR the open tune's fuel tables deliver at the live MAP/TPS point — a model,
        not a measurement (ticket 09). Only exists while a tune is open; anything the
        model can't run on (no ;mpfuelparms header, unreadable table) gives no value,
        never an error box."""
        if self.cal is None or vals.get("MAP") is None:
            return None
        from ..cal import fuel
        try:
            return fuel.model_afr(self.cal, vals["MAP"], vals.get("TPSV"))
        except Exception:   # no fuel-model header or no usable fuel table: no model AFR
            return None

    def _show_values(self, vals: dict):
        d = self._derived(vals)
        self.dash.set_values({**vals, **{k: v for k, v in d.items() if v is not None}})
        for n, v in vals.items():
            i = self._rows.get(n)
            if i is not None:
                self.values.item(i, 1).setText(f"{v:.2f}")
        r = getattr(self, "_model_row", None)
        if r is not None:
            m = d.get("ModelAFR")
            self.values.item(r, 1).setText("" if m is None else f"{m:.2f}")

    def _sync_model_row(self):
        """The ModelAFR row in the Values list exists only while a tune is open: the
        value comes from the tune's fuel tables, so without a tune there is nothing to
        model. Labelled a model, not a measurement."""
        have = getattr(self, "_model_row", None)
        if self.cal is not None and have is None:
            r = self.values.rowCount()
            self.values.insertRow(r)
            it = QTableWidgetItem("ModelAFR (model, not measured)")
            it.setToolTip("AFR the open tune's fuel tables deliver at the live MAP/TPS by "
                          "MPTune's fuel model — computed from the tune, not measured")
            self.values.setItem(r, 0, it)
            self.values.setItem(r, 1, QTableWidgetItem(""))
            self._model_row = r
        elif self.cal is None and have is not None:
            self.values.removeRow(have)
            self._model_row = None

    def add_marker(self):
        from ..analysis import logtools
        if self.writer:
            path, t = self.writer.f.name, self._last_t
        elif self.rows:
            path, t = self.replay_path, self.rows[self.slider.value()].get("t", float(self.slider.value()))
        else:
            self.status.setText("Markers go into a log: record or replay one first.")
            return
        from PySide6.QtWidgets import QInputDialog
        text, ok = QInputDialog.getText(self, "Marker", f"Note for t = {t:.2f} s (optional):")
        if not ok:
            return
        marks = logtools.read_markers(path)
        logtools.write_markers(path, marks + [(t, text or f"Marker {len(marks) + 1}")])
        self._fill_marks(path)
        self.status.setText(f"Marker at {t:.2f} s saved next to {Path(path).name}")

    def _fill_marks(self, path: str):
        from ..analysis import logtools
        self.marks.clear()
        ms = logtools.read_markers(path) if path else []
        self.marks.addItem(f"{len(ms)} marker(s)", None)
        for t, text in sorted(ms):
            self.marks.addItem(f"{t:.1f}s  {text}", t)

    def _jump_mark(self, i: int):
        t = self.marks.itemData(i)
        if t is None or not self.rows:
            return
        best = min(range(len(self.rows)), key=lambda k: abs(self.rows[k].get("t", k) - t))
        self.slider.setValue(best)

    def _on_sample(self, t, vals):
        if self._stale():
            return
        t += getattr(self, "_t_offset", 0.0)      # after a reconnect the recording's clock carries on
        self._last_t = t
        self.last_seen = time.monotonic()
        if self._retry:
            from . import eventlog
            eventlog.add("connect", f"Logger link back after {self._retry[2]} attempt(s)")
            self.status.setText("Link back: logging again" + (f", still recording to {self.writer.f.name}"
                                                             if self.writer else ""))
            self._retry = None
        if self.wb:
            self.wb.merge(vals)
            self._watch_wideband("WBAFR" in vals)
        if self.writer:
            self.writer.write(t, vals)
        self.rolling.add(t, vals)
        if not self.save_last.isEnabled():
            self.save_last.setEnabled(True)
        self._feed_trigger(t, vals)
        from .livedata import STORE
        STORE.recent.append(dict(vals, t=t))
        self._store_n += 1
        if self._store_n % 20 == 0:     # not len(): a full deque would emit on every sample
            STORE.changed.emit()
        derived = self._derived(vals)
        for n, c in self.charts.items():
            v = derived.get(n, vals.get(n))
            if v is not None:
                c.push(v, t)
        self._show_values(vals)
        self.autotune.feed(vals)
        self.boost.feed(vals)
        self.knock.feed(vals)
        self.learned.feed(vals)
        self.last_vals = vals
        self.watchdog.feed(vals, t)
        self.sample_seen.emit(vals)

    def _on_failed(self, msg):
        if self._stale():
            return
        from . import eventlog
        eventlog.add("fault", f"Logger link failed: {msg}")
        port = self.port.currentText()
        if self.reconnect.isChecked() and port != SIM and self.src is not None and self._chans:
            n = self._retry[2] if self._retry else 0
            if n >= 20:
                eventlog.add("fault", f"Gave up reconnecting the logger after {n} tries: {msg}")
                self._retry = None
                QMessageBox.warning(self, "Log stopped", f"Gave up reconnecting after {n} tries: {msg}")
                return                  # _on_stopped finishes the stop
            self._retry = (port, self._chans, n)
            self.status.setText(f"Link dropped ({msg}). Reconnecting...")
            self.banner.setText(f"⚠  Logger link dropped: reconnecting ({msg})")
            self.banner.show()
            self.banner_timer.start(6000)
            return
        QMessageBox.warning(self, "Log stopped", msg)

    def _try_reconnect(self):
        from . import eventlog
        if not self._retry:
            return
        port, chans, n = self._retry
        n += 1
        self._retry = (port, chans, n)
        try:
            self.src = SerialSource(port, chans)
        except Exception as e:
            if n >= 20:
                eventlog.add("fault", f"Gave up reconnecting the logger after {n} tries: {e}")
                self._retry = None
                self._finish_stop()
                return
            self.status.setText(f"Reconnecting to {port} (try {n}): {e}")
            QTimer.singleShot(3000, self._try_reconnect)
            return
        self._run_source()

    def _on_stopped(self):
        if self._stale():
            return
        self.src = None
        if self._retry:          # the link dropped: keep the recording open and try again
            QTimer.singleShot(3000, self._try_reconnect)
            return
        self._finish_stop()

    def _finish_stop(self):
        from . import eventlog
        from .keepawake import AWAKE
        AWAKE.release("logging")
        self._close_pull()
        if self.wb:
            self.wb.close()
            self.wb = None
        eventlog.add("log", "Logging stopped" + (f", saved {Path(self.writer.f.name).name}" if self.writer else ""))
        self.sample_seen.emit({})         # one last empty sample: the tables drop their live cursor
        if self.writer:
            self.writer.close()
            msg = f"Saved {self.writer.f.name}"
            if self.cal is not None and self.cal.path:
                from ..analysis import pullpack
                try:
                    pullpack.write(self.writer.f.name, self.cal, self.notes_getter(), self.known_good_getter())
                    msg += " with the tune that was running (pull pack)"
                except OSError as e:
                    msg += f" (couldn't save the pull pack: {e})"
            self.status.setText(msg)
            self.writer = None
        else:
            self.status.setText("Stopped")
        self.btn.setText("Start")
        self.btn.setEnabled(True)
        self._source_kind, self._source_name = "none", ""
        STORE.clear_source()
        self.source_changed.emit(self.source_line())
        self.source_label.setText(self.source_line())
        self._sync_controls()

    # ----- replay -----
    def open_replay(self):
        path, _ = QFileDialog.getOpenFileName(self, "Replay log", "", "Logs (*.csv *.mpl);;All files (*)")
        if path:
            self.replay(path)

    def replay(self, path: str):
        if self.src:
            QMessageBox.information(self, "Replay", "Stop live logging first.")
            return
        _settings().setValue("last_log", path)
        bar, mult, add = self.map_bar, None, None
        if self.cal is not None:            # derive MAP through the open tune's sensor scale
            from ..cal.convert import sensor_constants
            k = sensor_constants(self.cal)
            if k:
                mult, add, bar = k
        try:
            header, rows = load_log(path, map_bar=bar, mult=mult, add=add)
        except Exception as e:
            QMessageBox.critical(self, "Couldn't read log", str(e))
            return
        if not rows:
            QMessageBox.information(self, "Replay", "That log has no rows.")
            return
        self.rows = rows
        self._derived_chans = header.get("derived", []) if isinstance(header, dict) else []
        self.replay_path = path
        self._fill_marks(path)
        from .livedata import STORE
        STORE.set_replay(rows, Path(path).name)
        self.hitbar.set_rows(len(rows))
        self.hits_box.show()
        names = sorted({k for r in rows[:50] for k in r if k != "t"})
        self._set_names(names)
        self.series = {}     # (t, value-or-None) per channel: gaps stay gaps (ticket 41)
        for n in self.charts:
            self.series[n] = [(r.get("t"), self._derived(r).get(n, r.get(n))) for r in rows]
        self._source_kind, self._source_name = "replay", Path(path).name
        self._set_replay_active(True)
        self.replay_bar.show()
        for p in (self.autotune, self.boost, self.knock):
            p.run_log.setEnabled(True)
        self.slider.setRange(0, len(rows) - 1)
        self.slider.setValue(0)
        self._show_at(0)
        self._sync_controls()
        self.source_changed.emit(self.source_line())
        self.source_label.setText(self.source_line())
        self.status.setText(f"Replaying {Path(path).name}: {len(rows)} samples. Drag the slider or press Play.")

    def _show_at(self, i: int):
        if not self.rows:
            return
        i = max(0, min(i, len(self.rows) - 1))
        for n, c in self.charts.items():
            c.set_window(self.series[n][max(0, i - 299):i + 1])     # None stays: a gap renders as a break
        r = self.rows[i]
        self._show_values(r)
        self.learned.feed(r)
        self.sample_seen.emit(r)
        t = r.get("t")
        self.cursor.setText(f"{i + 1}/{len(self.rows)}" + (f"  t={t:.2f}s" if t is not None else ""))
        self.source_label.setText(self.source_line())

    def close_replay(self):
        """Stop a loaded replay without touching the source picker (ticket 38)."""
        if not self.rows:
            return
        self._stop_replay()
        self.status.setText("Replay closed.")

    def _play(self):
        if self.timer.isActive():
            self.timer.stop()
            self.play.setText("Play")
        else:
            if self.slider.value() >= self.slider.maximum():
                self.slider.setValue(0)
            self.timer.start(50)
            self.play.setText("Pause")

    def _tick(self):
        if self.slider.value() >= self.slider.maximum():
            self._play()
            return
        self.slider.setValue(self.slider.value() + 1)

    def _selected_rows(self) -> list[dict]:
        """The replayed log, or the part of it picked on the hit bar."""
        r = self.hitbar.range
        return self.rows[r[0]:r[1] + 1] if r else self.rows

    def _autotune_log(self):
        if not self.rows or not self.autotune.at:
            return
        self.autotune.run_rows(self._selected_rows())
        self.side.setCurrentWidget(self.autotune)
        from .livedata import STORE
        STORE.changed.emit()

    def _tune_log(self, panel):
        if not self.rows or not panel.tool:
            return
        panel.reset()         # a run reports the log alone, not the samples collected before it (#07)
        for r in self._selected_rows():
            panel.feed(r, live=False)
        panel.refresh()
        self.side.setCurrentWidget(panel)

    def _stop_replay(self):
        self.timer.stop()
        self.play.setText("Play")
        self.replay_bar.hide()
        for p in (self.autotune, self.boost, self.knock):
            p.run_log.setEnabled(False)
        self.rows = []
        self.hits_box.hide()
        self.hitbar.set_rows(0)
        from .livedata import STORE
        if STORE.replay:
            STORE.set_replay([])
            self.sample_seen.emit({})     # one last empty sample: the tables drop their live cursor
        if self._source_kind == "replay":
            self._source_kind, self._source_name = "none", ""
        self._set_replay_active(False)
        self.source_changed.emit(self.source_line())
        self.source_label.setText(self.source_line())

    # ----- round 15: rolling buffer, WOT trigger, profiles, point hits, wideband watch -----
    def _save_last_clicked(self):
        self.save_rolling()

    def save_rolling(self, path: str | None = None) -> int:
        if not self.rolling.rows:
            self.status.setText("Nothing to save yet: start logging first (the last 10 minutes are kept).")
            return 0
        if path is None:
            from .. import appdata
            path, _ = QFileDialog.getSaveFileName(self, "Save the last 10 minutes as",
                                                  str(appdata.logs_dir() / f"tsmec_last10_{datetime.now():%Y%m%d_%H%M%S}.csv"),
                                                  "Log (*.csv)")
            if not path:
                return 0
        n = self.rolling.save(path, note="last 10 minutes (rolling buffer)")
        from . import eventlog
        eventlog.add("log", f"Saved the last {self.rolling.span() / 60:.1f} min ({n} samples) to {Path(path).name}")
        self.status.setText(f"Saved {n} samples to {path}")
        return n

    def _feed_trigger(self, t: float, vals: dict):
        if not self.wot.isChecked():
            return
        ev = self.trigger.feed(vals)
        if self.pull_writer and ev is None:
            self.pull_writer.write(t, vals)
        if ev == "start":
            from . import eventlog
            n = self.trigger.pulls
            if self.writer:
                from ..analysis import logtools
                path = self.writer.f.name
                logtools.write_markers(path, logtools.read_markers(path) + [(t, f"WOT pull {n}")])
                self.status.setText(f"WOT pull {n} marked at {t:.1f} s")
                eventlog.add("log", f"WOT pull {n} marked at {t:.1f} s")
            else:
                from .. import appdata
                d = appdata.reports_dir() / "pulls"
                d.mkdir(exist_ok=True)
                path = d / f"pull_{datetime.now():%Y%m%d_%H%M%S}_{n}.csv"
                self.pull_writer = LogWriter(path, list(self.rolling.names), note=f"WOT pull {n} (trigger)")
                for r in self.rolling.since(t - 5):      # 5 s before the pull
                    self.pull_writer.write(r["t"], {k: v for k, v in r.items() if k != "t"})
                self.status.setText(f"WOT pull {n}: saving to {path.name}")
                eventlog.add("log", f"WOT pull {n}: saving to {path.name}")
        elif ev == "rearm":
            self._close_pull()

    def _close_pull(self):
        if self.pull_writer:
            self.pull_writer.close()
            self.status.setText(f"Pull saved: {self.pull_writer.f.name}")
            self.pull_writer = None

    def _watch_wideband(self, ok: bool):
        from . import eventlog
        now = time.monotonic()
        if ok:
            self._wb_missing_since = None
            if self._wb_down:
                self._wb_down = False
                eventlog.add("wideband", "Wideband readings back")
            return
        if self._wb_missing_since is None:
            self._wb_missing_since = now
        elif not self._wb_down and now - self._wb_missing_since > 2.0:
            self._wb_down = True
            eventlog.add("wideband", "Wideband dropout: no reading for 2 s")
            self.banner.setText("⚠  Wideband dropout: no AFR reading. Trying to reopen it.")
            self.banner.show()
            self.banner_timer.start(6000)
        if self._wb_down and self.wb is not None and not self.wb.alive and now - self._wb_missing_since > 5.0:
            self._wb_missing_since = now      # try again in 5 s if this fails
            port = self.wb.port
            try:
                self.wb.close()
            except Exception:       # the dropped adapter may refuse to close; the reopen just below reports its own failure
                pass
            from ..logger.wideband import WidebandReader
            try:
                self.wb = WidebandReader(_settings().value("wb_port", "") or port, _settings().value("wb_kind", "aem"))
                eventlog.add("connect", "Wideband reopened")
            except Exception as e:
                eventlog.add("wideband", f"Couldn't reopen the wideband: {e}")

    def _fill_profiles(self):
        self.profile.clear()
        self.profile.addItem("Channels: custom", None)
        from ..logger.rolling import PROFILES
        s = _settings()
        saved = {k[len("profiles/"):]: str_list(s.value(k)) for k in s.allKeys() if k.startswith("profiles/")}
        for name, chans in {**PROFILES, **saved}.items():
            self.profile.addItem(f"Profile: {name}", chans)
        self.profile.addItem("Save current channels as a profile...", "save")
        cur = self._chosen()
        for i in range(self.profile.count()):
            if self.profile.itemData(i) == cur:
                self.profile.setCurrentIndex(i)

    def _pick_profile(self, i: int):
        data = self.profile.itemData(i)
        if data == "save":
            from PySide6.QtWidgets import QInputDialog
            name, ok = QInputDialog.getText(self, "Channel profile", "Name for the current channel set:")
            if ok and name.strip():
                _settings().setValue(f"profiles/{name.strip()}", self._chosen())
            self._fill_profiles()
            return
        if data:
            self.set_profile(data)

    def set_profile(self, chans: list[str]):
        _settings().setValue("channels", ",".join(chans))
        self.status.setText(f"Channel profile set ({len(chans)} channels); it applies at the next Start.")

    def show_hits(self, table: str, point: int) -> list[int]:
        """Mark the replayed samples where the ECU used this curve point the most."""
        if not self.rows or not self.cal or table not in self.cal.by_name:
            return []
        from ..cal import cursor
        t = self.cal.by_name[table]
        hits = cursor.point_hits(t, self.rows, point)
        self.hitbar.set_hits(hits)
        self._hits = hits
        self.next_hit.setEnabled(bool(hits))
        if hits:
            span = [self.rows[i].get("t", i) for i in (hits[0], hits[-1])]
            self.hits_label.setText(f"{len(hits)} samples used point {point + 1} of {table} the most "
                                    f"(t {span[0]:.1f} to {span[1]:.1f} s). Next hit jumps to them.")
        else:
            self.hits_label.setText(f"No samples in this log used point {point + 1} of {table}.")
        return hits

    def _next_hit(self):
        hits = getattr(self, "_hits", [])
        if hits:
            cur = self.slider.value()
            self.slider.setValue(next((i for i in hits if i > cur), hits[0]))

    def _range(self, r):
        from .livedata import STORE
        STORE.set_range(r)
        if r:
            a, b = (self.rows[i].get("t", i) for i in r)
            self.hits_label.setText(f"Range t {a:.1f} to {b:.1f} s ({r[1] - r[0] + 1} samples): Run replayed log "
                                    "(Fuel, Boost, Knock) and the editor's log scatter use only this part.")
        else:
            self.hits_label.setText("Range cleared: the whole log is used.")


# ---------------------------------------------------------------- Analyze

class AnalyzeTab(QWidget):
    def __init__(self, cal_getter=None):
        super().__init__()
        self._cal_getter = cal_getter      # the open tune, for the MAP sensor scale (ticket 49)
        lay = QVBoxLayout(self)
        row = QHBoxLayout()
        b = QPushButton("Open log...")
        b.clicked.connect(self.open_log)
        self.label = QLabel("Open a suite log or any CSV with RPM, MAP and AFR columns.")
        row.addWidget(b)
        row.addWidget(self.label)
        row.addStretch(1)
        lay.addLayout(row)
        split = QSplitter(Qt.Vertical)
        self.summary = QPlainTextEdit(readOnly=True)
        self.summary.setMaximumHeight(140)
        self.grid = GridView("{:.1f}", "Mean AFR")
        self.dyno = DynoView()
        views = QTabWidget()
        views.addTab(self.grid, "AFR by rpm and boost")
        views.addTab(self.dyno, "Dyno")
        from .loganalysis import HistogramPanel, LogCompare
        self.hist = HistogramPanel()
        self.compare = LogCompare()
        views.addTab(self.hist, "Histogram")
        views.addTab(self.compare, "Compare logs")
        self.views = views
        split.addWidget(self.summary)
        split.addWidget(views)
        scroll = QScrollArea()           # ticket 36: the Analyze page scrolls inside itself instead
        scroll.setWidgetResizable(True)  # of raising the whole window's minimum past a laptop
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(split)
        lay.addWidget(scroll)

    def open_log(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open log", "", "Logs (*.csv *.mpl);;All files (*)")
        if path:
            self.load(path)

    def load(self, path: str):
        bar, mult, add = 2.0, None, None
        cal = self._cal_getter() if self._cal_getter else None
        if cal is not None:                 # derive MAP through the open tune's sensor scale
            from ..cal.convert import sensor_constants
            k = sensor_constants(cal)
            if k:
                mult, add, bar = k
        try:
            header, rows = load_log(path, map_bar=bar, mult=mult, add=add)
        except Exception as e:
            QMessageBox.critical(self, "Couldn't read log", str(e))
            return
        rep = analyze(rows)
        self.dyno.set_rows(rows)
        self.hist.set_rows(rows)
        self.compare.set_rows(rows, path)
        self.label.setText(f"{Path(path).name}  ·  {rep.samples} samples")
        self.summary.setPlainText("\n".join(format_report(rep).split("\n\n")[0:1]))
        used_i = sorted({i for i, _ in rep.cells})
        used_j = sorted({j for _, j in rep.cells}, reverse=True)
        if not used_i:
            self.grid.clear()
            return
        ri = {i: k for k, i in enumerate(used_i)}
        cj = {j: k for k, j in enumerate(used_j)}
        vals, tips = {}, {}
        for (i, j), c in rep.cells.items():
            if c.afr_mean is None:
                continue
            vals[(ri[i], cj[j])] = c.afr_mean
            tips[(ri[i], cj[j])] = (f"{c.n} samples, AFR {c.afr_min:.1f} to {c.afr_max:.1f}, "
                                    f"knock up to {c.knock_max:.1f}°")
        z = [[vals.get((r, c)) for c in range(len(used_j))] for r in range(len(used_i))]
        self.grid.set_grid([f"{rep.rpm_bins[i]:.0f} rpm" for i in used_i],
                           [f"{rep.boost_bins[j]:+.0f} psi" for j in used_j], z, tips)
