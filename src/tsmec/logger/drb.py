"""DRB-II commands at 7812.5 baud: actuator tests and clearing stored fault codes.

Traced from T-SMEC v19 (DRB_ChrRxd, DRBIIOuput_MM, SetupATM, ClearErrorCodes, ASM 3402-3830).
Not yet tried on a car; the replies below are what the ASM sends, the timing is inferred.

* Every received byte is echoed. Commands 0x13-0x1C take extra bytes (DRBSerialToggles);
  0x13 (actuator test) is two bytes: 0x13, then the sub-test.
* 0x13 sub: only with the engine stopped (TimerOverflowsBetweenDistPulses > 0x28) and
  O2 feedback off, sub <= 0x19. The ECU answers the sub-test number while the test runs
  (it repeats it every main loop), or 0x00 when refused or for an unused sub-test.
  Receiving 0x13 with the engine stopped resets KeyOnOrEngineRunningTime to 2; the test
  ends by itself when that reaches 0x96, so the suite re-sends it to keep a test going.
  Sub-test 0x00 is "no test", which is how the suite stops one.
* 0x17 clears codes: one byte, engine stopped. Each 0x17 counts (answer 0xFF); the 25th
  erases the list and answers 0xE0 three times. With the engine running it answers 0x00
  and the count restarts.
* None of this works in hi-speed logger mode: stop logging first.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable

from .protocol import LOW_BAUD, LinkError

CMD_ATM = 0x13
CMD_CLEAR = 0x17
CLEAR_COUNT = 0x19            # BitFlags_4e must pass 0x18
ERASED = 0xE0
COUNTING = 0xFF
REPEAT_SETTLE = 0.05          # > 2 main-loop passes: any in-flight answer-repeat
                              # lands inside this window and the second flush drops it
ECHO_DRAIN = 0.03             # the two command echoes land within ~2 loop passes
LIVENESS_WINDOW = 0.15        # ~13 repeat periods: the stream's flip shows here
READ_SLICE = 0.02             # per-read cap used inside the bounded windows below


@dataclass(frozen=True)
class Test:
    sub: int
    name: str
    risky: str = ""           # why it needs a second thought, if it does


# ATMFunctionTable (ASM 3433); unused entries are ATM_Return
TESTS = [
    Test(0x01, "Ignition coil", "fires the coil: keep clear of the plug leads"),
    Test(0x04, "Injectors, bank 1", "pulses injectors: puts fuel in the cylinders"),
    Test(0x05, "Injectors, bank 2", "pulses injectors: puts fuel in the cylinders"),
    Test(0x07, "AIS motor open/close"),
    Test(0x08, "Radiator fan relay"),
    Test(0x09, "A/C clutch relay"),
    Test(0x0A, "ASD relay", "powers the fuel pump and coil"),
    Test(0x0B, "Purge solenoid"),
    Test(0x0C, "Speed control servo solenoids"),
    Test(0x0D, "Alternator field"),
    Test(0x0E, "Tachometer"),
    Test(0x0F, "PTU indicator / solenoid"),
    Test(0x10, "EGR solenoid"),
    Test(0x11, "Wastegate solenoid"),
    Test(0x12, "Baro read solenoid"),
    Test(0x14, "All solenoids and relays", "includes the ASD relay"),
]
BY_SUB = {t.sub: t for t in TESTS}


class Drb:
    """The low-speed DRB link. `port` is pyserial-like (or SimulatedEcu)."""

    def __init__(self, port, settle: float = 0.15,
                 repeat_settle: float = REPEAT_SETTLE):
        self.port = port
        self.settle = settle
        self.repeat_settle = repeat_settle
        self.port.baudrate = LOW_BAUD

    def _send(self, b: int):
        self.port.write(bytes([b]))
        r = self.port.read(1)
        if not r:
            raise LinkError(f"no echo of {b:#04x}: key on? cable? logger stopped?")
        if r[0] != b:
            raise LinkError(f"echo of {b:#04x} came back as {r[0]:#04x}")

    def _answer(self) -> int:
        r = self.port.read(1)
        if not r:
            raise LinkError("the ECU didn't answer")
        return r[0]

    def actuator(self, sub: int) -> bool:
        """Start (or keep going) sub-test `sub`; 0 stops. True if the ECU took it.

        The ECU repeats its answer byte every ~11 ms loop while a test runs, and
        keeps repeating the idle 0x00 for a while after a stop, so a stale
        repeat can land between a flush and this command's echo. Each attempt
        flushes, waits one repeat period, flushes again, and a repeat that
        still slips through fails the echo check into a bounded retry.
        Observed on the car 2026-10-30; the retry never sends the sub-test
        twice to the ECU without a fresh 0x13 in front of it."""
        last: LinkError | None = None
        for _ in range(3):
            self.port.reset_input_buffer()
            time.sleep(self.repeat_settle)     # an in-flight repeat lands...
            self.port.reset_input_buffer()     # ...and the second flush drops it
            try:
                self._send(CMD_ATM)
                self._send(sub)
            except LinkError as e:
                last = e
                continue
            a = self._answer()
            time.sleep(self.settle)
            self.port.reset_input_buffer()     # it repeats the answer every loop while the test runs
            return a == sub if sub else True
        assert last is not None
        raise last

    def _read_window(self, cap: float) -> bytes:
        """Everything the port delivers within `cap` seconds, then stop.

        A bounded drain. After a stop the ECU can keep repeating idle 0x00 for
        minutes (836 bytes seen in an 8 s window once), so nothing here may
        wait for the line to go quiet. The port's read timeout is temporarily
        shortened so a single blocked read cannot blow the cap."""
        old = getattr(self.port, "timeout", None)
        try:
            self.port.timeout = READ_SLICE
            deadline = time.monotonic() + cap
            out = bytearray()
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                r = self.port.read(1)
                if r:
                    out += r
                else:
                    time.sleep(min(READ_SLICE, left))    # nothing there: pace the poll
            return bytes(out)
        finally:
            self.port.timeout = old

    def keep_alive(self, sub: int) -> bool:
        """Re-send the running sub-test `sub` and report whether the ECU still
        runs it, judged by the repeat-stream content instead of the echo.

        While a test latches, the ECU repeats the active sub byte every ~11 ms
        loop, so the strict first-byte echo check loses the race on every
        attempt (live 2026-11-01: 'echo of 0x13 came back as 0x09' three times
        in a row). This path never checks echoes. It sends the split pair (a
        back-to-back 0x13+sub burst loses the sub byte: measured on the car,
        10 failed stops, then the split send landed first try), drains the
        command echoes with a bounded read, then watches the repeat stream:
        the sub byte appearing means the ECU took or re-took the test (True),
        only idle 0x00 repeats means it expired or refused (False). A window
        with no bytes at all raises LinkError: that is a dead link, not a
        released test."""
        self._read_window(self.repeat_settle)          # bounded drain ahead of the send
        self.port.write(bytes([CMD_ATM]))
        time.sleep(self.repeat_settle)                 # split send: separate loop windows
        self.port.write(bytes([sub]))
        self._read_window(ECHO_DRAIN)                  # drop the echoes, keep the verdict honest
        stream = self._read_window(LIVENESS_WINDOW)
        if not stream:
            raise LinkError(f"no response to the {sub:#04x} keep-alive: key on? cable? logger stopped?")
        return sub in stream

    def stop(self):
        self.actuator(0)

    def clear_codes(self, progress: Callable[[int], None] | None = None) -> None:
        """Send 0x17 until the ECU says the codes are erased. Raises if it refuses (engine running)."""
        self.port.reset_input_buffer()
        for n in range(1, CLEAR_COUNT + 3):
            self._send(CMD_CLEAR)
            a = self._answer()
            if progress:
                progress(n)
            if a == ERASED:
                time.sleep(self.settle)
                self.port.reset_input_buffer()
                return
            if a != COUNTING:
                raise LinkError("the ECU refused to clear codes: the engine must be stopped (key on, engine off)")
        raise LinkError(f"no 'erased' answer after {CLEAR_COUNT + 2} requests")
