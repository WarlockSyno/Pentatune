"""Hardware-path safety (ticket 04): partial ROM writes, port release, ASxxxx build guard, shared
subprocess helper, LiveSync partial pushes. Fixture-free: fake ports and fake tools only, no clocks."""
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

from tsmec import ostrich as ost
from tsmec.build import pipeline
from tsmec.logger.channels import Channel
from tsmec.logger.protocol import SimulatedEcu, SmecLink
from tsmec.logger.sources import SerialSource
from tsmec.ostrich import LiveSync, Ostrich, OstrichError, SimulatedOstrich

IMG = bytes((i * 7 + 1) & 0xFF for i in range(0x8000))


class FlakyPort:
    """A SimulatedOstrich that swallows chosen commands (no reply: the read times out at once, no
    waiting) or answers them with '?'. drop={b"ZW": {3}} loses the 3rd bulk write."""

    def __init__(self, sim=None, drop=None, reject=None):
        self.sim = sim or SimulatedOstrich()
        self.drop, self.reject = drop or {}, reject or {}
        self.count: dict[bytes, int] = {}
        self.resets = 0
        self.outresets = 0
        self.log: list[tuple[str, bytes]] = []

    def _key(self, data):
        return b"ZW" if data[:2] == b"ZW" else b"W" if data[:1] == b"W" else None

    def write(self, data):
        k = self._key(data)
        if k:
            n = self.count[k] = self.count.get(k, 0) + 1
            if n in self.drop.get(k, ()):
                return
            if n in self.reject.get(k, ()):
                self.sim.out += b"?"
                return
        self.sim.write(data)

    def read(self, n):
        return self.sim.read(n)

    def reset_input_buffer(self):
        self.resets += 1
        self.sim.reset_input_buffer()

    def reset_output_buffer(self):
        self.outresets += 1

    def close(self):
        self.sim.close()

    @property
    def in_waiting(self):
        return self.sim.in_waiting


# ----- S6: full ROM writes -----
def test_lost_block_is_retried_once_and_the_write_succeeds():
    port = FlakyPort(drop={b"ZW": {3}})
    Ostrich(port).write_rom(IMG)
    assert bytes(port.sim.mem[0x8000:]) == IMG
    assert port.count[b"ZW"] == 9                      # eight blocks plus the one retry


def test_rejected_block_is_retried_after_clearing_the_input_buffer():
    port = FlakyPort(reject={b"ZW": {2}})
    Ostrich(port).write_rom(IMG)
    assert bytes(port.sim.mem[0x8000:]) == IMG
    assert port.resets >= 1                            # a '?' is not a timeout, so nothing else cleared it


def test_block_failing_twice_says_the_ostrich_holds_a_mix():
    port = FlakyPort(drop={b"ZW": {3, 4}})
    with pytest.raises(ost.RomWriteError) as ei:
        Ostrich(port).write_rom(IMG)
    msg = str(ei.value)
    assert isinstance(ei.value, ost.PushError) and isinstance(ei.value, OstrichError)
    assert "block 3 of 8" in msg and "may hold a mix of old and new" in msg
    assert "full BIN" in msg and "before" in msg and "key-on" in msg


def test_retry_also_clears_the_output_buffer():
    port = FlakyPort(drop={b"ZW": {3}})
    Ostrich(port).write_rom(IMG)
    assert port.outresets >= 1 and port.resets >= 1    # a half-sent frame must not be completed by the retry


def test_first_block_failing_twice_does_not_claim_a_mix():
    port = FlakyPort(drop={b"ZW": {1, 2}})
    with pytest.raises(ost.RomWriteError) as ei:
        Ostrich(port).write_rom(IMG)
    msg = str(ei.value)
    assert "block 1 of 8" in msg and "full BIN" in msg and "key-on" in msg
    assert "may hold a mix" not in msg and "untouched" in msg


class _CtrlCPort(FlakyPort):
    def write(self, data):
        if data[:2] == b"ZW":
            self.count[b"ZW"] = self.count.get(b"ZW", 0) + 1
            if self.count[b"ZW"] == 4:
                raise KeyboardInterrupt
        self.sim.write(data)


def test_ctrl_c_mid_write_warns_about_the_mixed_rom_and_still_propagates(capsys):
    port = _CtrlCPort()
    with pytest.raises(KeyboardInterrupt):
        Ostrich(port).write_rom(IMG)
    err = capsys.readouterr().err
    assert "may hold a mix of old and new" in err and "full BIN" in err


def test_ctrl_c_during_the_first_block_uses_the_first_block_wording(capsys):
    class P(FlakyPort):
        def write(self, data):
            raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        Ostrich(P()).write_rom(IMG)
    err = capsys.readouterr().err
    assert "untouched" in err and "may hold a mix" not in err


def test_ctrl_c_before_the_loop_starts_stays_silent(capsys):
    class P(FlakyPort):
        def write(self, data):
            raise KeyboardInterrupt
    with pytest.raises(OstrichError):
        Ostrich(P()).write_rom(IMG[:100])          # size check fails before any block is attempted
    assert capsys.readouterr().err == ""


def test_write_bank_and_copy_bank_raise_the_same_error_and_restore_the_bank():
    port = FlakyPort(drop={b"ZW": {2, 3}})
    dev = Ostrich(port)
    with pytest.raises(ost.RomWriteError, match="mix of old and new"):
        dev.write_bank(1, IMG)
    assert port.sim.rw == 0
    port = FlakyPort(drop={b"ZW": {2, 3}})
    port.sim.banks[0][0x8000:] = IMG
    with pytest.raises(ost.RomWriteError, match="mix of old and new"):
        Ostrich(port).copy_bank(0, 1)
    assert port.sim.rw == 0


def test_gui_shows_the_partial_write_message(monkeypatch):
    from tsmec.app import main
    shown = []
    monkeypatch.setattr(main.QMessageBox, "critical", lambda parent, title, text: shown.append(text))
    stub = types.SimpleNamespace(ostrich_disconnect=lambda: shown.append("disconnected"))
    err = ost.RomWriteError("write 0xa000: timeout. block 3 of 8 failed")
    main.MainWindow._ostrich_failed(stub, err)
    assert "block 3 of 8" in shown[0] and shown[-1] == "disconnected"


# ----- S8: always release the port -----
class _CablePulled(OSError):
    """Stands in for serial.SerialException (an OSError subclass in pyserial)."""


class _DeadPort(SimulatedEcu):
    def __init__(self):
        super().__init__()
        self.dead, self.failures, self.closed = False, 0, 0

    def write(self, data):
        if self.dead:
            self.failures += 1
            raise _CablePulled(f"cable pulled #{self.failures}")
        super().write(data)

    def close(self):
        self.closed += 1


def test_unplugged_cable_still_closes_the_port_and_keeps_the_first_error():
    port = _DeadPort()
    src = SerialSource(port, [Channel("RPM", "Sym_RPM", 0x40, "u", 0.0, 8000.0, size=1)])
    src.link.settle = 0
    it = src.samples()
    next(it)
    assert src.link.fast
    port.dead = True
    with pytest.raises(_CablePulled) as ei:
        next(it)
    assert str(ei.value) == "cable pulled #1"          # the read error, not the one from close
    assert port.closed == 1


def test_link_close_swallows_serial_errors_and_leaves_fast_mode():
    port = _DeadPort()
    link = SmecLink(port)
    link.fast = True
    port.dead = True
    link.close()
    assert link.fast is False


def test_a_failing_port_close_does_not_escape_samples():
    port = _DeadPort()
    port.close = lambda: (_ for _ in ()).throw(_CablePulled("close failed"))
    src = SerialSource(port, [Channel("RPM", "Sym_RPM", 0x40, "u", 0.0, 8000.0, size=1)])
    src.link.settle = 0
    it = src.samples()
    next(it)
    src.close()
    with pytest.raises(StopIteration):
        next(it)


def test_ostrich_close_survives_a_dead_port():
    port = FlakyPort()
    port.close = lambda: (_ for _ in ()).throw(_CablePulled("gone"))
    Ostrich(port).close()


def test_ostrich_opens_its_port_with_a_write_timeout(monkeypatch):
    seen = {}

    def fake_serial(name, baud, **kw):
        seen.update(kw)
        return FlakyPort()

    monkeypatch.setitem(sys.modules, "serial", types.SimpleNamespace(Serial=fake_serial))
    Ostrich("COM_FAKE", timeout=0.5)
    assert seen["timeout"] == 0.5 and seen["write_timeout"] >= 3.0     # a 4K block at 921600 baud needs ~45 ms; leave slack


# ----- S5: ASxxxx build guard (fake tools through subprocess.run, so no ASxxxx and no shell) -----
def _s19(data: bytes, addr=0x8000) -> str:
    n = len(data) + 3
    cs = (~(n + (addr >> 8) + (addr & 0xFF) + sum(data))) & 0xFF
    return f"S1{n:02X}{addr:04X}{data.hex().upper()}{cs:02X}\nS9030000FC\n"


class FakeAsx:
    """Plays as6811 and aslink. Each tool can fail (return code) or skip writing its output."""

    def __init__(self, out, as_rc=0, link_rc=0, link_text="", write_s19=True, s19_age=None,
                 s19_despite_rc=False):
        self.out, self.as_rc, self.link_rc, self.link_text = out, as_rc, link_rc, link_text
        self.s19_despite_rc = s19_despite_rc        # aslink writes its output and still exits nonzero (warnings)
        self.write_s19, self.s19_age, self.calls = write_s19, s19_age, []

    def __call__(self, argv, **kw):
        assert isinstance(argv, list) and kw.get("cwd") is not None and not kw.get("shell")
        tool = Path(argv[0]).name
        self.calls.append(tool)
        if tool == "as6811":
            if self.as_rc == 0:
                (self.out / "smec.rel").write_text("rel")
                (self.out / "smec.lst").write_text("lst")
            return subprocess.CompletedProcess(argv, self.as_rc, "", "as6811 failed" if self.as_rc else "")
        if self.write_s19 and (self.link_rc == 0 or self.s19_despite_rc):
            p = self.out / "smec.s19"
            p.write_text(_s19(b"\x01\x02\x03"))
            if self.s19_age is not None:
                os.utime(p, (self.s19_age, self.s19_age))
        return subprocess.CompletedProcess(argv, self.link_rc, self.link_text, "")


@pytest.fixture
def asx(tmp_path, monkeypatch):
    out = tmp_path / "out"
    out.mkdir()
    (out / "smec.asm").write_text("; source")
    for name in ("smec.rel", "smec.s19", "smec.lst"):
        (out / name).write_text("STALE")
    (out / "smec.s19").write_text(_s19(b"\xAA\xBB"))     # a valid previous image
    monkeypatch.setattr(pipeline, "_tool", lambda name, d: name)

    def install(**kw):
        fake = FakeAsx(out, **kw)
        monkeypatch.setattr(subprocess, "run", fake)
        return fake
    return out, install


def test_asxxxx_assembler_failure_is_an_error_and_the_stale_image_is_gone(asx):
    out, install = asx
    fake = install(as_rc=1)
    with pytest.raises(pipeline.BuildError, match="as6811"):
        pipeline._assemble_asxxxx(out, None)
    assert fake.calls == ["as6811"] and not (out / "smec.s19").exists()


def test_asxxxx_link_failure_never_ships_the_previous_image(asx):
    out, install = asx
    install(link_rc=2, link_text="?ASlink-Error-Undefined External")
    with pytest.raises(pipeline.BuildError, match="Undefined External"):
        pipeline._assemble_asxxxx(out, None)


def test_asxxxx_link_that_writes_no_s19_is_an_error(asx):
    out, install = asx
    install(write_s19=False)
    with pytest.raises(pipeline.BuildError, match="smec.s19"):
        pipeline._assemble_asxxxx(out, None)


def test_asxxxx_s19_older_than_the_source_is_an_error(asx):
    out, install = asx
    install(s19_age=1)
    with pytest.raises(pipeline.BuildError, match="older"):
        pipeline._assemble_asxxxx(out, None)


def test_asxxxx_good_run_returns_the_new_image(asx):
    out, install = asx
    install()
    image, fix_at = pipeline._assemble_asxxxx(out, None)
    assert image[:3] == b"\x01\x02\x03" and fix_at == 0xFF50


# ----- S11: one subprocess helper -----
def test_run_tool_flags_and_lossy_decoding():
    from tsmec import proc
    code = "import sys; sys.stdout.buffer.write(b'ok \\xff\\xfe'); sys.stderr.write('err')"
    r = proc.run_tool([sys.executable, "-c", code], timeout=60)      # real child; bytes that are not UTF-8
    assert r.returncode == 0 and r.stdout.startswith("ok ") and r.stderr == "err"


def test_run_tool_passes_no_window_utf8_and_no_shell(monkeypatch):
    from tsmec import proc
    seen = {}
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: seen.update(kw, argv=argv))
    proc.run_tool(["tool", "--x"], cwd="somewhere", timeout=5)
    assert seen["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)
    assert seen["encoding"] == "utf-8" and seen["errors"] == "replace"
    assert seen["capture_output"] is True and not seen.get("shell") and not seen.get("text")
    assert seen["cwd"] == "somewhere" and seen["timeout"] == 5 and seen["argv"] == ["tool", "--x"]


def test_onerom_pipeline_and_keepawake_use_the_helper(monkeypatch, tmp_path):
    from tsmec import onerom
    from tsmec.app import keepawake
    runs, pops = [], []
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: runs.append(kw) or subprocess.CompletedProcess(argv, 0, "", ""))
    onerom.OneRom._subprocess(["onerom", "scan"], 5)
    monkeypatch.setattr(pipeline, "_tool", lambda name, d: name)
    try:
        pipeline._assemble_asxxxx(tmp_path, None)
    except Exception:
        pass                                            # fake tools write nothing; only the call kwargs matter here
    flag = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    assert runs and all(k.get("creationflags") == flag and k.get("encoding") == "utf-8" for k in runs)

    class P:
        def terminate(self): pass
        def wait(self, timeout=None): pass
    monkeypatch.setattr(subprocess, "Popen", lambda argv, **kw: pops.append(kw) or P())
    monkeypatch.delenv("TSMEC_KEEPAWAKE", raising=False)
    monkeypatch.setattr(keepawake, "sys", types.SimpleNamespace(platform="linux"))
    monkeypatch.setattr(keepawake.shutil, "which", lambda name: name)
    keepawake.KeepAwake().hold("t")
    assert pops and pops[0].get("creationflags") == flag


# ----- S12: LiveSync partial pushes -----
class _Sync(LiveSync):
    def __init__(self, dev, image, want):
        self.dev, self.image, self._want, self.bytes_sent = dev, bytearray(image), want, 0

    def layout_mismatches(self):
        return []

    def _wanted(self):
        return self._want


def _changed(n):
    want = bytearray(0x8000)
    want[0x100:0x100 + n] = b"\x55" * n
    return bytes(want)


def test_push_reports_push_error_when_a_multi_chunk_run_dies_after_some_chunks():
    port = FlakyPort(drop={b"W": {2}})
    sync = _Sync(Ostrich(port), bytes(0x8000), _changed(600))     # one run, three 255-byte chunks
    with pytest.raises(ost.PushError, match="code 53"):
        sync.push()


def test_push_of_a_single_chunk_that_fails_stays_a_plain_error():
    port = FlakyPort(drop={b"W": {1}})
    sync = _Sync(Ostrich(port), bytes(0x8000), _changed(100))
    with pytest.raises(OstrichError) as ei:
        sync.push()
    assert not isinstance(ei.value, ost.PushError)


def test_failed_rw_bank_restore_is_logged_and_the_work_error_still_wins(caplog):
    dev = Ostrich(FlakyPort())

    def boom(bank):
        raise OstrichError("restore failed")
    dev._restore_rw = boom
    with caplog.at_level("WARNING", logger="tsmec.ostrich"):
        with pytest.raises(RuntimeError, match="the work"):
            with dev._on_bank(0):
                raise RuntimeError("the work")
    assert any("R/W bank" in r.getMessage() for r in caplog.records)
