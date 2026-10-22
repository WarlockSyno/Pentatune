"""The test fakes of the hardware worker (S7 slice 2) behave as documented: gates, cancel, pull, fault injection."""
import threading

import pytest
import serial
from hwfakes import FakePort, FakeRunner

from tsmec import ostrich as ost
from tsmec.onerom import OneRom, OneRomError


def _img():
    return bytes((i * 7) & 0xFF for i in range(ost.ROM_SIZE))


def _in_thread(fn):
    out = {}

    def run():
        try:
            out["ok"] = fn()
        except BaseException as e:      # the fake must hand any failure to the test
            out["err"] = e
    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t, out


def test_a_port_with_no_gate_behaves_like_the_simulator():
    port = FakePort(_img())
    dev = ost.Ostrich(port)
    assert dev.detect() and dev.read_rom() == _img() and port.frames and not port.closed
    dev.close()
    assert port.closed


def test_a_held_read_blocks_until_released_and_then_returns_the_data():
    port = FakePort(_img())
    dev = ost.Ostrich(port)
    port.hold()
    t, out = _in_thread(dev.detect)
    assert port.reached.wait(30) and t.is_alive()
    port.release()
    t.join(30)
    assert not t.is_alive() and out["ok"] == "20.09"


def test_cancel_read_ends_a_held_read_short_and_is_counted():
    port = FakePort(_img())
    dev = ost.Ostrich(port)
    port.hold()
    t, out = _in_thread(dev.detect)
    assert port.reached.wait(30)
    port.cancel_read()
    t.join(30)
    assert port.cancel_calls == 1 and isinstance(out["err"], ost.OstrichError) and "timeout" in str(out["err"])


def test_a_stray_cancel_makes_only_the_next_read_short():
    port = FakePort(_img())
    port.cancel_read()
    assert port.read(1) == b"" and port.cancel_calls == 1
    port.write(b"VV")
    assert port.read(3)


def test_pull_wakes_a_held_read_short_and_makes_writes_raise():
    port = FakePort(_img())
    dev = ost.Ostrich(port)
    port.hold()
    t, out = _in_thread(dev.detect)
    assert port.reached.wait(30)
    port.pull()
    t.join(30)
    assert isinstance(out["err"], ost.OstrichError)
    with pytest.raises(serial.SerialException):
        port.write(b"x")
    assert port.read(1) == b""


def test_hold_after_lets_the_given_number_of_reads_through_first():
    port = FakePort(_img())
    port.hold(after_reads=1)
    port.write(b"VV")
    assert port.read(1) and not port.reached.is_set()
    t, out = _in_thread(lambda: port.read(1))
    assert port.reached.wait(30)
    port.release()
    t.join(30)
    assert not t.is_alive()


def test_fail_writes_after_counts_writes_then_raises_every_time():
    port = FakePort(_img())
    port.fail_writes_after(2)
    port.write(b"VV")
    port.write(b"VV")
    for _ in range(2):
        with pytest.raises(serial.SerialException):
            port.write(b"VV")
    assert len(port.frames) == 2


def test_every_call_records_its_thread():
    port = FakePort(_img())
    me = threading.get_ident()
    t, out = _in_thread(lambda: (port.write(b"VV"), port.read(1), port.close(), threading.get_ident())[-1])
    t.join(30)
    assert port.thread_ids == {out["ok"]} and me not in port.thread_ids


def test_the_runner_answers_like_the_tool_and_records_argv_in_order():
    r = FakeRunner(_img())
    dev = OneRom("onerom", run=r)
    dev.detect()
    assert dev.read_rom() == _img()
    assert r.argv_log[0][0] == "onerom" and r.argv_log[0][1] == "scan"
    assert r.names == ["scan", "peek"] and len(r.argv_log) == 2
    dev.close()


def test_the_runner_holds_one_command_and_kill_ends_it_like_a_dead_child():
    r = FakeRunner(_img())
    dev = OneRom("onerom", run=r)
    dev.detect()
    r.hold("peek")
    t, out = _in_thread(dev.read_rom)
    assert r.reached.wait(30)
    r.kill()
    t.join(30)
    assert r.kill_calls == 1 and isinstance(out["err"], OneRomError) and "failed" in str(out["err"])
    assert dev.read_rom() == _img()             # the hold was one-shot
    dev.close()
