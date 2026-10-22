"""The SMEC hi-speed logger protocol, as implemented in T-SMEC v19.

Traced from the ASM (not yet tried on a car):

1. The ECU talks DRB at the low rate, BAUDLO = 0x22 -> 7812.5 baud
   (E clock 2 MHz / 16 / prescale 4 / rate 4). Every received byte is echoed.
2. Sending 0x12 selects DRB test 0x12, `SetupHiSpeedDataTransfer`: it sets the
   FastSerial flag, waits for the echo to finish sending, then switches to
   BAUDHI = 0x01 -> 62500 baud.
3. In fast mode the OC1 interrupt answers one byte per request:
     any byte A          -> the byte at RAM address A (0x00-0xFF)
     0xF2                -> 0xF2 (confirms fast mode)
     0xFE                -> leaves fast mode (and still answers RAM[0xFE])
   So RAM 0xF2 and 0xFE can't be read, and only one request may be in flight:
   the SCI has a one-byte buffer and an overrun drops the byte.
4. The main loop puts the port back at 7812.5 baud when fast mode is off.

The port is anything with pyserial's `write`, `read`, `baudrate` and
`reset_input_buffer`, so tests can drive it with a simulated ECU.
"""
from __future__ import annotations

import logging
import time

log = logging.getLogger(__name__)

LOW_BAUD = 7812        # 7812.5 nominal; 0.006% off, well inside UART tolerance
HIGH_BAUD = 62500
CMD_HISPEED = 0x12
CMD_CONFIRM = 0xF2
CMD_EXIT = 0xFE
UNREADABLE = {CMD_CONFIRM, CMD_EXIT}


class LinkError(RuntimeError):
    pass


class SmecLink:
    def __init__(self, port, settle: float = 0.05):
        self.port = port
        self.settle = settle
        self.fast = False

    def _xfer(self, b: int, tries: int = 1) -> int:
        for _ in range(tries):
            self.port.write(bytes([b]))
            r = self.port.read(1)
            if len(r) == 1:
                return r[0]
            self.port.reset_input_buffer()   # a late answer must not pair with the next request
        raise LinkError(f"no answer to {b:#04x}")

    def connect(self) -> None:
        """Switch the ECU into hi-speed logger mode. If it's still in hi-speed mode from a session that
        ended without an exit (cable pulled, crash), take it out first: it ignores 0x12 until then."""
        try:
            self._handshake()
        except LinkError:
            if not self._leave_stale_fast_mode():
                raise
            self._handshake()

    def _leave_stale_fast_mode(self) -> bool:
        self.port.baudrate = HIGH_BAUD
        self.port.reset_input_buffer()
        try:
            if self._xfer(CMD_CONFIRM) != CMD_CONFIRM:
                return False
            self._xfer(CMD_EXIT)
        except LinkError:
            return False
        time.sleep(max(self.settle, 0.1))
        return True

    def _handshake(self) -> None:
        self.port.baudrate = LOW_BAUD
        self.port.reset_input_buffer()
        if self._xfer(CMD_HISPEED) != CMD_HISPEED:
            raise LinkError("ECU did not echo the hi-speed request; check cable, key on, port")
        time.sleep(self.settle)            # ECU finishes sending, then changes rate
        self.port.baudrate = HIGH_BAUD
        self.port.reset_input_buffer()
        for _ in range(3):
            try:
                if self._xfer(CMD_CONFIRM) == CMD_CONFIRM:
                    self.fast = True
                    return
            except LinkError:
                time.sleep(self.settle)
        try:                    # it echoed 0x12, so it may be in hi-speed mode: don't leave it there
            self.port.write(bytes([CMD_EXIT]))
        except Exception as e:       # best-effort 'leave hi-speed mode'; the LinkError raised next is what the user sees
            log.debug("could not send the exit byte after a failed handshake: %r", e)
        raise LinkError("ECU did not confirm hi-speed mode")

    def read(self, address: int) -> int:
        if address in UNREADABLE or not 0 <= address <= 0xFF:
            raise ValueError(f"RAM {address:#04x} can't be read in hi-speed mode")
        return self._xfer(address, tries=3)    # reads are harmless to repeat: one lost byte isn't a lost link

    def read_word(self, hi: int, lo: int) -> int:
        """A 16-bit value read as two requests; read the high byte again so a value that rolled over
        between them (0x0FFF -> 0x1000) isn't logged as 0x0F00."""
        for _ in range(3):
            h, lw, h2 = self.read(hi), self.read(lo), self.read(hi)
            if h == h2:
                return h << 8 | lw
        return h2 << 8 | self.read(lo)

    def read_many(self, addresses: list[int]) -> dict[int, int]:
        return {a: self.read(a) for a in addresses}

    def close(self) -> None:
        if self.fast:
            try:
                self._xfer(CMD_EXIT, tries=2)
            except Exception as e:  # LinkError, or pyserial's SerialException when the cable is gone
                log.debug("leaving fast mode failed on close: %r", e)
            finally:
                self.fast = False


_ATM_USED = {0x01, 0x04, 0x05, 0x07, 0x08, 0x09, 0x0A, 0x0B, 0x0C, 0x0D, 0x0E, 0x0F, 0x10, 0x11, 0x12, 0x14}


class SimulatedEcu:
    """A pyserial-like port that behaves like the firmware above, for tests."""

    def __init__(self, ram: bytearray | None = None):
        self.ram = ram if ram is not None else bytearray(256)
        self.baudrate = LOW_BAUD
        self.fast = False
        self._out = bytearray()
        self.engine_running = False   # DRB actuator tests and code clearing need it stopped
        self.atm = 0                  # actuator sub-test running now
        self._pending: int | None = None
        self._clear = 0

    def reset_input_buffer(self):
        self._out.clear()

    def write(self, data: bytes):
        for b in data:
            if not self.fast:
                if self.baudrate != LOW_BAUD:
                    continue            # garbage at the wrong rate
                self._out.append(b)     # echo
                if self._pending == 0x13:          # actuator test sub-command (logger.drb)
                    self._pending = None
                    ok = not self.engine_running and b <= 0x19 and (b == 0 or b in _ATM_USED)
                    self.atm = b if ok else 0
                    self._out.append(self.atm)
                elif b == 0x13:
                    self._pending = b
                elif b == 0x17:                    # clear codes: the 25th in a row erases
                    if self.engine_running:
                        self._clear = 0
                        self._out.append(0)
                    else:
                        self._clear += 1
                        if self._clear > 0x18:
                            self._clear = 0
                            self.ram[0x1E:0x26] = bytes(8)
                            self._out += bytes([0xE0] * 3)
                        else:
                            self._out.append(0xFF)
                elif b == CMD_HISPEED:
                    self.fast = True
            else:
                if self.baudrate != HIGH_BAUD:
                    continue
                if b == CMD_CONFIRM:
                    self._out.append(CMD_CONFIRM)
                else:
                    self._out.append(self.ram[b])
                    if b == CMD_EXIT:
                        self.fast = False
        return len(data)

    def read(self, n: int = 1) -> bytes:
        out, self._out = bytes(self._out[:n]), self._out[n:]
        return out

    def close(self):
        pass
