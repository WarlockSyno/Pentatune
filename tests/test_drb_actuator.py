"""DRB actuator regression tests against the live-measured repeat-stream
behavior (hardware-session 2026-10 ticket 01, item 4).

While an actuator test latches (and for minutes after a stop) the ECU repeats
its answer byte on every ~11 ms main loop: the active sub byte while the test
runs, idle 0x00 when released or refused. A repeat can therefore land anywhere
in a host exchange, which is why liveness is judged by the stream content, not
by the first byte after a flush. The ATM command and its sub byte must also
reach the ECU in separate loop windows; a back-to-back two-byte burst loses the
sub byte (10 failed stops on the car, then the split send landed first try)."""
import time

import pytest

from tsmec.logger import drb
from tsmec.logger.protocol import LinkError, SimulatedEcu

LOOP_S = 0.011          # the ECU repeats its answer byte once per main loop


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


class _StreamingAtmEcu(SimulatedEcu):
    """The live-measured ATM link. Every received byte is echoed and the answer
    byte repeats forever: `stream` is the byte currently repeated (0x00 = the
    idle burst). The stream only runs once a 0x13 has been sent (a fresh link
    is quiet until the first command). Repeats accrue on the real loop schedule
    and materialize into the buffer when the host next reads or writes, so a
    flush drops what arrived but repeats still in flight survive it and land
    AHEAD of the echo: on the car the adapter batches the echo with the
    repeats accumulated during the port latency window, which is why the echo
    check lost three retries in a row during a latch. A sub byte arriving in
    the SAME write() call as its 0x13 is lost (the burst the ECU drops); the
    split pair latches."""

    def __init__(self):
        super().__init__()
        self.stream = 0x00          # the byte repeated right now: 0x00 = idle burst
        self.writes = []            # how the host actually split its sends
        self._armed = False         # 0x13 seen, waiting for its sub byte
        self._live = False          # the answer-repeat stream runs after the first 0x13
        self._due = 0.0             # repeats accrued but not read yet
        self._last = time.monotonic()

    def _materialize(self):
        now = time.monotonic()
        if self._live:
            self._due += (now - self._last) / LOOP_S
        self._last = now
        n = int(self._due)
        self._due -= n
        self._out += bytes([self.stream]) * n

    def write(self, data: bytes):
        self._materialize()                         # repeats in flight land before the echo
        self.writes.append(bytes(data))
        cmd_in_call = False
        taken = None
        for b in data:
            self._out.append(b)                     # every received byte is echoed
            if b == 0x13:
                cmd_in_call = True
                self._armed = True
                self._live = True                   # the answer stream starts here
            elif self._armed and b <= 0x19 and (b == 0 or b in drb.BY_SUB):
                taken = b
                self._armed = False
        if taken is None:
            return len(data)
        if cmd_in_call:
            self._armed = True                      # back-to-back burst: the sub byte is lost
            return len(data)
        if not self.engine_running:
            self.atm = taken
            self.stream = taken                     # the repeat stream flips to the active sub
            self._out.append(self.atm)              # the direct answer, like the firmware
        else:
            self.atm = 0
            self.stream = 0x00                      # refused: the stream stays idle
            self._out.append(0)
        return len(data)

    def read(self, n: int = 1) -> bytes:
        self._materialize()
        out = bytearray(self._out[:n])
        del self._out[:n]
        return bytes(out)


def test_keep_alive_reports_alive_while_the_stream_carries_the_sub_byte():
    ecu = _StreamingAtmEcu()
    link = drb.Drb(ecu, settle=0)
    assert link.actuator(0x08) is True              # take the test the ordinary way
    assert ecu.stream == 0x08                       # the ECU repeats the active sub byte
    assert link.keep_alive(0x08) is True            # no echo race: repeats everywhere, no raise
    assert ecu.atm == 0x08                          # still latched after the re-send


def test_keep_alive_reports_expired_when_the_stream_flips_to_idle_zeroes():
    ecu = _StreamingAtmEcu()
    link = drb.Drb(ecu, settle=0)
    assert link.actuator(0x08) is True
    ecu.stream = 0x00                               # released: the idle 0x00 burst runs for minutes
    ecu.engine_running = True                       # and the ECU now refuses to re-take (e.g. cranked)
    assert link.keep_alive(0x08) is False           # expired, not a LinkError
    assert ecu.atm == 0


def test_start_while_an_idle_burst_is_streaming_succeeds_by_the_stream_flip():
    ecu = _StreamingAtmEcu()
    ecu.stream = 0x00                               # a post-stop idle burst is streaming
    time.sleep(0.03)                                # ...with repeats already in flight
    link = drb.Drb(ecu, settle=0)
    assert link.keep_alive(0x08) is True            # send 0x13, gap, sub: the stream flips to 0x08
    assert ecu.atm == 0x08 and ecu.stream == 0x08
    assert ecu.writes == [b"\x13", b"\x08"]         # the split send: two writes, never a 2-byte burst


def test_keep_alive_raises_when_the_link_is_completely_silent():
    class _Dead(SimulatedEcu):
        def write(self, data: bytes):
            return len(data)                        # no echo, no repeats: cable out

    link = drb.Drb(_Dead(), settle=0, repeat_settle=0)
    with pytest.raises(LinkError, match="no response"):
        link.keep_alive(0x08)


def test_gui_keep_going_survives_the_latched_stream_and_reports_expiry(qapp):
    from tsmec.app.actuators import ActuatorDialog
    ecu = _StreamingAtmEcu()
    d = ActuatorDialog(None, [])
    d.link = drb.Drb(ecu, settle=0)
    d.running = 0x08
    d.timer.start()
    d._keep_going()                                 # the tick that used to abort on the echo race
    assert d.running == 0x08 and d.link is not None and d.timer.isActive()
    ecu.stream = 0x00                               # the ECU released and now refuses
    ecu.engine_running = True
    d._keep_going()
    assert d.running == 0 and not d.timer.isActive()
    assert "no longer running" in d.status.text()
    assert d.link is not None                       # expiry is not a link failure: the port stays open
