"""What pyserial's software `loop://` port does with `cancel_read()` (S7 slice 2, design 3.3 and 2.7 trap (a)).

`loop://` is pure Python, so this runs the same on Linux and Windows CI. It documents the cancel contract the
worker's `abort()` will rely on in slice 3. It does NOT show what the real POSIX or win32 backends do with a real
adapter: that is UNKNOWN until a bench session (`serialposix` writes to an abort pipe, `serialwin32` signals an
event; neither was exercised here).
"""
import threading

import serial

BACKSTOP = 60


def _port():
    return serial.serial_for_url("loop://", timeout=None)       # no timeout: only a cancel can end a blocked read


def test_cancel_read_from_another_thread_ends_a_blocked_read_with_a_short_result():
    ser = _port()
    got = []
    started = threading.Event()

    def reader():
        started.set()
        got.append(ser.read(4))

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    assert started.wait(BACKSTOP)
    ser.cancel_read()                   # works whether the reader is already blocked or about to be
    t.join(BACKSTOP)
    alive = t.is_alive()
    if alive:                           # failure path: do not leave a thread blocked forever
        ser.write(b"xxxx")
    t.join(BACKSTOP)
    ser.close()
    assert not alive and got == [b""]


def test_a_cancel_with_no_read_waiting_makes_only_the_next_read_short():
    ser = _port()
    ser.cancel_read()                   # stray: nobody is reading
    ser.write(b"ab")
    assert ser.read(2) == b""           # the leftover cancel ends this read at once (trap (a))
    assert ser.read(2) == b"ab"         # and is spent
    ser.close()


def test_data_already_buffered_survives_a_cancel_of_a_later_read():
    ser = _port()
    ser.write(b"abc")
    got = []
    t = threading.Thread(target=lambda: got.append(ser.read(5)), daemon=True)
    t.start()
    ser.cancel_read()
    t.join(BACKSTOP)
    assert not t.is_alive() and got == [b"abc"]     # a short read keeps what had arrived
    ser.close()


def test_on_loop_the_cancel_marker_queues_behind_buffered_data():
    ser = _port()
    ser.write(b"ab")
    ser.cancel_read()                   # a stray cancel AFTER data: unlike a POSIX abort pipe, loop:// is a FIFO
    assert ser.read(2) == b"ab"         # the data is read first
    assert ser.read(2) == b""           # the marker is only found by the next read
    ser.close()


def test_a_non_blocking_read_swallows_a_lone_marker():
    ser = _port()
    ser.cancel_read()
    ser.timeout = 0
    assert ser.read(1) == b""           # what Ostrich._drain does: one non-blocking read
    ser.timeout = None
    ser.write(b"ab")
    assert ser.read(2) == b"ab"         # the marker is gone
    ser.close()
