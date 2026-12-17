"""Port auto-detection: follows adapters by serial number, probes only spare FTDI chips, never a modem."""
from types import SimpleNamespace as P

from tsmec import portwatch as pw
from tsmec.portwatch import Role


def ftdi(dev, sn):
    return P(device=dev, vid=0x0403, pid=0x6001, serial_number=sn, description="FT232R USB UART", manufacturer="FTDI")


MODEM = P(device="/dev/ttyUSB0", vid=0x2C7C, pid=0x0125, serial_number=None, description="Quectel", manufacturer="")
COM1 = P(device="COM1", vid=None, pid=None, serial_number=None, description="Communications Port", manufacturer="")


def blank():
    return {r: Role() for r in pw.ROLES}


class Probe:
    def __init__(self, ostrich_sn_dev):
        self.ost, self.calls = ostrich_sn_dev, []

    def __call__(self, dev):
        self.calls.append(dev)
        return "20.09" if dev == self.ost else None


def test_first_start_finds_ostrich_and_guesses_logger():
    ports = [MODEM, ftdi("/dev/ttyUSB1", "A506XEZ1"), ftdi("/dev/ttyUSB2", "AB4YR96Z")]
    probe = Probe("/dev/ttyUSB1")
    s = pw.resolve(ports, blank(), probe)
    assert s.roles["ost"] == Role("/dev/ttyUSB1", "A506XEZ1")
    assert s.roles["log"] == Role("/dev/ttyUSB2", "AB4YR96Z", guess=True)
    assert s.roles["wb"].port == "" and s.versions["ost"] == "20.09"
    assert "/dev/ttyUSB0" not in probe.calls and set(s.changed) == {"ost", "log"}
    # the next scan changes nothing and probes nothing
    probe.calls.clear()
    again = pw.resolve(ports, s.roles, probe, tried=s.tried)
    assert again.changed == [] and probe.calls == []


def test_replug_swaps_names_and_roles_follow_serials():
    roles = blank()
    roles["ost"] = Role("/dev/ttyUSB1", "A506XEZ1")
    roles["log"] = Role("/dev/ttyUSB2", "AB4YR96Z")
    swapped = [MODEM, ftdi("/dev/ttyUSB1", "AB4YR96Z"), ftdi("/dev/ttyUSB2", "A506XEZ1")]
    probe = Probe(None)
    s = pw.resolve(swapped, roles, probe)
    assert s.roles["ost"].port == "/dev/ttyUSB2" and s.roles["log"].port == "/dev/ttyUSB1"
    assert probe.calls == [] and set(s.changed) == {"ost", "log"}


def test_unplugged_keeps_serial_and_comes_back():
    roles = blank()
    roles["ost"] = Role("/dev/ttyUSB1", "A506XEZ1")
    roles["log"] = Role("/dev/ttyUSB2", "AB4YR96Z")
    s = pw.resolve([MODEM, ftdi("/dev/ttyUSB2", "AB4YR96Z")], roles, Probe(None))
    assert s.roles["ost"] == Role("", "A506XEZ1") and s.roles["log"].port == "/dev/ttyUSB2"
    back = pw.resolve([ftdi("/dev/ttyUSB3", "A506XEZ1"), ftdi("/dev/ttyUSB2", "AB4YR96Z")], s.roles, Probe(None))
    assert back.roles["ost"].port == "/dev/ttyUSB3" and back.changed == ["ost"]


def test_failed_probe_not_repeated_until_replug():
    ports = [ftdi("/dev/ttyUSB1", "A1"), ftdi("/dev/ttyUSB2", "B2")]
    probe = Probe(None)
    s = pw.resolve(ports, blank(), probe)
    assert sorted(probe.calls) == ["/dev/ttyUSB1", "/dev/ttyUSB2"] and s.tried == {"A1", "B2"}
    assert s.roles["log"].port == ""           # two spare adapters: no guess
    probe.calls.clear()
    s2 = pw.resolve(ports, s.roles, probe, tried=s.tried)
    assert probe.calls == []
    s3 = pw.resolve(ports[:1], s2.roles, probe, tried=s2.tried)            # B2 unplugged...
    assert s3.tried == {"A1"} and s3.roles["log"].port == "/dev/ttyUSB1"   # ...and the one left is the logger
    pw.resolve(ports, s3.roles, probe, tried=s3.tried)                     # ...plugged back: asked once more
    assert probe.calls == ["/dev/ttyUSB2"]


def test_guess_gives_way_when_the_ostrich_answers_later():
    roles = blank()
    roles["log"] = Role("/dev/ttyUSB1", "A1", guess=True)
    s = pw.resolve([ftdi("/dev/ttyUSB1", "A1")], roles, Probe("/dev/ttyUSB1"))
    assert s.roles["ost"].port == "/dev/ttyUSB1" and s.roles["log"] == Role()


def test_manual_pin_and_busy_ports_are_left_alone():
    roles = blank()
    roles["log"] = Role("COM1", "", manual=True)
    roles["wb"] = Role("/dev/ttyUSB5", "W1", manual=True)          # pinned but unplugged: stays
    ports = [COM1, ftdi("/dev/ttyUSB1", "A1"), ftdi("/dev/ttyUSB2", "B2")]
    probe = Probe(None)
    s = pw.resolve(ports, roles, probe, busy={"ost": "/dev/ttyUSB2"})
    assert s.roles["log"].port == "COM1" and s.roles["wb"].port == "/dev/ttyUSB5"
    assert s.roles["ost"].port == "/dev/ttyUSB2" and probe.calls == []   # connected Ostrich: no probing at all
    s = pw.resolve(ports, blank(), probe, busy={"log": "/dev/ttyUSB1"})
    assert probe.calls == ["/dev/ttyUSB2"] and s.roles["log"].port == "/dev/ttyUSB1"


def test_old_settings_learn_the_serial_and_modem_never_used():
    roles = blank()
    roles["log"] = Role("/dev/ttyUSB2")
    s = pw.resolve([MODEM, ftdi("/dev/ttyUSB2", "AB4YR96Z")], roles, Probe(None))
    assert s.roles["log"] == Role("/dev/ttyUSB2", "AB4YR96Z") and s.changed == ["log"]
    s = pw.resolve([MODEM, COM1], blank(), Probe(None))
    assert all(r.port == "" for r in s.roles.values())


def test_settings_round_trip(tmp_path):
    from PySide6.QtCore import QSettings
    st = QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat)
    ports = [ftdi("/dev/ttyUSB2", "AB4YR96Z")]
    pw.pin(st, "wb", "/dev/ttyUSB2", ports)
    assert pw.load(st)["wb"] == Role("/dev/ttyUSB2", "AB4YR96Z", manual=True)
    pw.unpin(st, "wb")
    assert not pw.load(st)["wb"].manual
    pw.store(st, "log", Role("/dev/ttyUSB2", "AB4YR96Z", guess=True))
    pw.confirm(st, "log", "/dev/ttyUSB2", ports)
    assert pw.load(st)["log"] == Role("/dev/ttyUSB2", "AB4YR96Z")
    assert pw.describe("log", pw.load(st)["log"]) == "ECU logger: /dev/ttyUSB2 (found)"


def test_window_scan_updates_settings_and_connects_without_picker(monkeypatch):
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from tsmec.app import main, chrome
    from tsmec import ostrich
    w = main.MainWindow()
    w.review_act.setChecked(False)
    try:
        assert not w.port_timer.isActive()               # TSMEC_PORTWATCH=0 in tests
        ports = [MODEM, ftdi("/dev/ttyUSB1", "A506XEZ1"), ftdi("/dev/ttyUSB2", "AB4YR96Z")]
        monkeypatch.setattr(pw, "comports", lambda: ports)
        probed = []
        monkeypatch.setattr(pw, "probe_ostrich", lambda d: probed.append(d) or ("20.09" if d.endswith("1") else None))
        w.scan_ports(wait=True)
        assert w.settings.value("ost_port") == "/dev/ttyUSB1" and w.settings.value("ost_serial") == "A506XEZ1"
        assert w.settings.value("log_port") == "/dev/ttyUSB2"
        assert w.log.port.currentText() == "/dev/ttyUSB2"
        assert "found on /dev/ttyUSB1" in w.ost_light.toolTip()
        # Ostrich > Connect goes straight to the found port: no list to pick from
        sim = ostrich.SimulatedOstrich()
        import serial
        monkeypatch.setattr(serial, "Serial", lambda *a, **k: sim)
        w.ostrich_connect()
        assert w.ostrich_dev and w._busy_ports() == {"ost": "/dev/ttyUSB1"}
        probed.clear()
        w.scan_ports(force=True, wait=True)
        assert probed == []                               # connected: nothing is probed
        w.ostrich_disconnect()
        # setup assistant: Auto-detect is the default; picking a port pins it
        dlg = chrome.SetupDialog(w, w.settings, ["Simulated data", "/dev/ttyUSB1", "/dev/ttyUSB2"])
        assert dlg.log_port.currentText().startswith("Auto-detect")
        dlg.log_port.setCurrentText("/dev/ttyUSB1")
        dlg.save()
        assert pw.load(w.settings)["log"] == Role("/dev/ttyUSB1", "A506XEZ1", manual=True)
        dlg = chrome.SetupDialog(w, w.settings, ["/dev/ttyUSB2"])
        assert dlg.log_port.currentText() == "/dev/ttyUSB1"
        dlg.log_port.setCurrentIndex(0)
        dlg.save()
        assert not pw.load(w.settings)["log"].manual
        w.ports_act.setChecked(False)
    finally:
        w.tune.dirty = False
        w.close()
    app.processEvents()



def test_tune_opens_without_pyyaml(monkeypatch, car_mpt):
    import sys
    from tsmec.cal.parser import CalFile
    from tsmec.cal import views
    monkeypatch.setitem(sys.modules, "yaml", None)      # as on a venv installed before PyYAML was a dependency
    got, err = views.load_views(CalFile.load(car_mpt))
    assert got == [] and "PyYAML" in err


def test_hardware_check_starts_on_the_found_port():
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from tsmec.app import hwdialogs
    dlg = hwdialogs.HardwareCheckDialog(None, ["Simulated data", "/dev/ttyS4", "/dev/ttyUSB1", "/dev/ttyUSB2"], None, None,
                                   {"logger": "/dev/ttyUSB2", "ostrich": "/dev/ttyUSB1"})
    assert dlg.port.currentText() == "/dev/ttyUSB2"
    dlg.what.setCurrentIndex(dlg.what.findData("ostrich"))
    assert dlg.port.currentText() == "/dev/ttyUSB1"


def test_live_update_offer_is_remembered_but_arms_nothing():
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from tsmec.app import main
    w = main.MainWindow()
    try:
        assert not w.live_act.isChecked()             # nothing arms at start
        assert w.live_pref_act.isChecked()            # the remembered offer (old default)
        w.live_pref_act.trigger()                     # untick the offer
        assert w.settings.value(main.LIVE_KEY) in (False, "false")
        assert not w.live_act.isChecked()
    finally:
        w.close()
    w2 = main.MainWindow()
    try:
        assert not w2.live_pref_act.isChecked()
        assert not w2.live_act.isChecked()            # a stored choice never arms
    finally:
        w2.close()


def test_reset_window_layout():
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from tsmec.app import main
    w = main.MainWindow()
    try:
        w._save_window()
        assert w.settings.value("ui/state") is not None
        w.dock.show()
        w.reset_window_layout()
        assert w.settings.value("ui/state") is None and w.settings.value("ui/geometry") is None
        assert w.dock.isHidden()
    finally:
        w.close()


def test_compare_ostrich_with_open_tune(monkeypatch, car_mpt):
    from PySide6.QtWidgets import QApplication, QMessageBox
    QApplication.instance() or QApplication([])
    from conftest import FIX
    from tsmec.app import main
    from tsmec.ostrich import Ostrich, SimulatedOstrich
    shown = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: shown.append(a[2]))
    w = main.MainWindow()
    w.review_act.setChecked(False)
    try:
        w._load(str(car_mpt))
        sim = SimulatedOstrich((FIX / "car_3bar.bin").read_bytes())
        w.ostrich_dev = Ostrich(sim)
        w.ostrich_dev.detect()
        w._bind_ostrich()
        assert w.ostrich_compare() == [] and "matches" in shown[-1]
        t = w.tune.cal.by_name["MPSHFT"]
        addr = int(t.tags["mptbladdr"], 16)
        sim.mem[addr] ^= 0x10                          # the Ostrich changed behind our back
        picked = []
        monkeypatch.setattr(w, "compare_on_connect", lambda *a: picked.append(1))
        assert w.ostrich_compare() == ["MPSHFT"] and picked
    finally:
        w.tune.dirty = False
        w.close()


def test_menu_actions_never_pass_checked_as_an_argument():
    """triggered(bool) must not reach optional arguments: Copy to bank B used to skip its question."""
    import ast
    import inspect
    from tsmec.app import main
    src = inspect.getsource(main)
    meths = {}
    for c in ast.walk(ast.parse(src)):
        if isinstance(c, ast.FunctionDef) and c.args.args[1:] and len(c.args.args[1:]) <= len(c.args.defaults):
            meths[c.name] = c.args.args[1].arg
    import re
    bad = [n for m in re.finditer(r'(?:clicked|triggered|toggled)\.connect\(self\.(\w+)\)|act\([^,]+,\s*"[^"]*",\s*self\.(\w+)', src)
           for n in [m.group(1) or m.group(2)] if n in meths]
    assert bad == []


def test_idldef_shown_at_its_real_scale(car_mpt):
    from tsmec.cal.parser import CalFile
    t = CalFile.load(car_mpt).by_name["IDLDEF"]
    assert t.yaxis.hi == 2040 and t.yaxis.to_raw(1000) == 0x7D and "8 rpm per count" in t.desc
