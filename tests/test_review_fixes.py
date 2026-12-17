"""Fixes from the review round (2026-10-09): Ostrich commands while tracing, banks, port probing."""
from types import SimpleNamespace as P

import pytest

from conftest import FIX


def _dev():
    from tsmec.ostrich import Ostrich, SimulatedOstrich
    sim = SimulatedOstrich((FIX / "car_3bar.bin").read_bytes())
    dev = Ostrich(sim)
    dev.detect()
    return dev, sim


@pytest.mark.needs_fixtures("car_3bar.bin")
def test_bank_switch_and_write_work_while_tracing():
    dev, sim = _dev()
    dev.start_trace(0x8000, 0x9000)
    sim.hits = [0x8123, 0x8124]
    dev.set_emulation_bank(1)                 # PANIC path: used to time out while the trace streamed
    assert sim.emu == 1 and dev.tracing      # ...and the trace is running again afterwards
    dev.write(0x8100, b"\x12")
    assert sim.mem[0x8100] == 0x12 and dev.tracing
    dev.stop_trace()


def test_failed_read_flushes_late_bytes():
    from tsmec.ostrich import Ostrich, OstrichError

    class Port:
        def __init__(self):
            self.buf, self.flushed = bytearray(), 0

        def write(self, b):
            pass

        def read(self, n):
            return b""

        def reset_input_buffer(self):
            self.flushed += 1
    p = Port()
    with pytest.raises(OstrichError):
        Ostrich(p).set_rw_bank(1)
    assert p.flushed == 1


def test_rank_ports_only_usb_serial_bridges():
    from tsmec.ostrich import rank_ports
    modem = P(device="/dev/ttyUSB0", vid=0x2C7C, pid=0x0125, serial_number=None, description="Quectel", manufacturer="")
    arduino = P(device="/dev/ttyACM0", vid=0x2341, pid=0x0043, serial_number="X", description="Arduino", manufacturer="")
    ftdi = P(device="/dev/ttyUSB1", vid=0x0403, pid=0x6001, serial_number="A1", description="FT232R", manufacturer="")
    assert [p.device for p in rank_ports([modem, arduino, ftdi])] == ["/dev/ttyUSB1"]


def test_no_logger_guess_for_adapter_without_serial():
    from tsmec import portwatch as pw
    ch340 = P(device="COM7", vid=0x1A86, pid=0x7523, serial_number=None, description="CH340", manufacturer="")
    s = pw.resolve([ch340], {r: pw.Role() for r in pw.ROLES})
    assert s.roles["log"].port == ""


@pytest.mark.needs_fixtures("car_3bar.bin")
def test_banks_dialog_copy_refuses_blank_source_and_running_bank(monkeypatch):
    from PySide6.QtWidgets import QApplication, QMessageBox
    QApplication.instance() or QApplication([])
    from tsmec.app.panels import BanksDialog
    from tsmec.ostrich import Ostrich, SimulatedOstrich
    sim = SimulatedOstrich((FIX / "car_3bar.bin").read_bytes())   # bank 0 good, others blank
    dev = Ostrich(sim)
    said = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: said.append(a[2]))
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: said.append(a[2]))
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a[2]) or QMessageBox.Yes)
    dlg = BanksDialog(None, dev)
    dlg.work.setValue(3)                         # blank bank
    dlg.safe.setValue(1)
    dlg._copy()
    assert "doesn't hold a working tune" in said[-1] and not asked
    dlg.work.setValue(0)
    dev.set_emulation_bank(1)                    # car running the safe bank (panicked)
    dlg._copy()
    assert "running bank 1" in said[-1] and not asked
    dev.set_emulation_bank(0)
    dlg._copy()
    assert asked and "Replace the safe bank (1)" in asked[-1]
    assert bytes(sim.banks[1][0x8000:]) == bytes(sim.banks[0][0x8000:])
    assert sim.rw == 0                           # R/W bank put back


@pytest.mark.needs_fixtures("car_3bar.bin")
def test_write_bin_goes_to_the_working_bank(monkeypatch, tmp_path):
    from PySide6.QtWidgets import QApplication, QFileDialog
    QApplication.instance() or QApplication([])
    from tsmec.app import main
    from tsmec.ostrich import Ostrich, SimulatedOstrich
    sim = SimulatedOstrich()
    w = main.MainWindow()
    try:
        w.ostrich_dev = Ostrich(sim)
        w.ostrich_dev.detect()
        w.ostrich_dev.set_rw_bank(1)            # left on the safe bank by an earlier session
        b = tmp_path / "t.bin"
        b.write_bytes((FIX / "car_3bar.bin").read_bytes())
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(b), ""))
        monkeypatch.setattr(w, "preflight", lambda *a, **k: True)
        w.ostrich_write_bin()
        assert bytes(sim.banks[0][0x8000:]) == b.read_bytes()
        assert bytes(sim.banks[1][0x8000:]) == b"\xFF" * 0x8000
    finally:
        w.ostrich_dev = None
        w.close()


# ---------- logger ----------
def test_reconnect_from_a_stale_fast_mode():
    from tsmec.logger.protocol import SmecLink, SimulatedEcu
    ecu = SimulatedEcu()
    a = SmecLink(ecu, settle=0)
    a.connect()
    assert ecu.fast                       # cable pulled here: no 0xFE was sent
    b = SmecLink(ecu, settle=0)
    b.connect()                           # used to fail with "no answer to 0x12" forever
    assert b.fast and ecu.fast


def test_one_lost_byte_is_retried():
    from tsmec.logger.protocol import SmecLink, SimulatedEcu
    ecu = SimulatedEcu()
    ecu.ram[0x20] = 0x42
    link = SmecLink(ecu, settle=0)
    link.connect()
    real = ecu.write
    dropped = []

    def lossy(data):
        if not dropped:
            dropped.append(data)
            return len(data)              # swallowed: no answer
        return real(data)
    ecu.write = lossy
    assert link.read(0x20) == 0x42


def test_word_read_is_consistent_across_a_rollover():
    from tsmec.logger.protocol import SmecLink, SimulatedEcu
    ecu = SimulatedEcu()
    ecu.ram[0x30], ecu.ram[0x31] = 0x0F, 0xFF
    link = SmecLink(ecu, settle=0)
    link.connect()
    real, n = ecu.write, [0]

    def rolling(data):
        n[0] += 1
        if n[0] == 2:                     # between the high and the low byte: 0x0FFF -> 0x1000
            ecu.ram[0x30], ecu.ram[0x31] = 0x10, 0x00
        return real(data)
    ecu.write = rolling
    assert link.read_word(0x30, 0x31) == 0x1000


def test_slow_channels_read_less_often():
    from tsmec.logger.channels import Channel
    from tsmec.logger.protocol import SimulatedEcu
    from tsmec.logger.sources import SerialSource
    ecu = SimulatedEcu()
    reads = []
    real = ecu.write
    ecu.write = lambda d: (reads.append(d[0]) if ecu.fast else None, real(d))[1]

    def ch(name, addr):
        return Channel(name, name, addr, "", 0.0, 255.0)
    src = SerialSource(ecu, [ch("RPM", 0x40), ch("COOL", 0x41)])
    src.link.settle = 0
    it = src.samples()
    for _ in range(8):
        next(it)
    src.close()
    assert reads.count(0x40) == 8 and reads.count(0x41) == 1


def test_baro_is_logged_by_default():
    from tsmec.logger.channels import DEFAULT_NAMES
    from tsmec.logger.rolling import PROFILES
    assert "BARO" in DEFAULT_NAMES and all("BARO" in p for p in PROFILES.values())


def test_log_file_is_flushed_while_recording(tmp_path):
    from tsmec.logger.logfile import LogWriter
    w = LogWriter(tmp_path / "l.csv", ["RPM"])
    for i in range(30):
        w.write(i * 0.1, {"RPM": 1000})
    assert (tmp_path / "l.csv").read_text().count("\n") >= 20     # on disk before close
    w.close()


def test_watchdog_alarms_again_in_a_new_session():
    from tsmec.logger.watchdog import Watchdog
    dog = Watchdog()
    s = {"MAP": 14.7 + 40, "BARO": 14.7}
    fired = [a for t in range(100) for a in dog.check(s, t * 0.1)]
    assert fired
    dog.reset()
    assert any(dog.check(s, t * 0.1) for t in range(10))


def test_autotune_compares_with_the_target_where_each_sample_was():
    from tsmec.cal.autotune import Cell
    c = Cell("full", 0, 20.0, 12.0)
    c.afrs += [12.0, 12.0]
    c.targets += [12.0, 11.0]
    assert abs(c.factor - 12.0 / 11.5) < 1e-9


def test_live_store_notifies_once_per_20_samples_even_when_full(monkeypatch):
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from tsmec.app import main
    from tsmec.app.livedata import STORE
    w = main.MainWindow()
    try:
        STORE.recent.extend({"t": 0.0} for _ in range(STORE.recent.maxlen))
        n = []

        def seen():
            n.append(1)
        STORE.changed.connect(seen)
        for i in range(100):
            w.log._on_sample(float(i), {"RPM": 900.0, "MAP": 14.0})
        STORE.changed.disconnect(seen)
        assert len(n) == 5
    finally:
        STORE.recent.clear()
        w.close()


def test_stale_reader_signals_are_ignored():
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from tsmec.app import main
    w = main.MainWindow()
    try:
        log = w.log
        old = main._Pump()
        old.gen = log._gen
        old.stopped.connect(log._on_stopped)
        log._gen += 1                       # the user stopped / restarted since
        called = []
        log._finish_stop = lambda: called.append(1)
        old.stopped.emit()
        assert called == []
    finally:
        w.close()
