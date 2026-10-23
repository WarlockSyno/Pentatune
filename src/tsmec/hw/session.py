"""The device and everything that touches it, behind one `execute(command)` (S7 slice 1).

A `DeviceSession` is what a hardware worker will own from Connect to Disconnect: the device object
(`Ostrich` or `OneRom`), its serial port or temp dir, and `ImageSync`, the belief of what the device holds.
Nothing outside this class calls the device. In slice 1 it runs on the calling thread.
"""
from __future__ import annotations

from .. import ostrich
from . import commands as C
from .imagesync import ImageSync


def _call_progress(method, *args, progress=None):
    """Keep compatibility with old fakes that do not take the optional callback keyword."""
    if progress is None:
        return method(*args)
    try:
        return method(*args, progress=progress)
    except TypeError as e:
        if "unexpected keyword argument" not in str(e) or "progress" not in str(e):
            raise
        return method(*args)


class BankRefused(ValueError):
    """A bank switch was not done because the bank cannot run the car. A ValueError, so it is not fatal: the device
    was not touched by the switch and the session goes on. `str()` is the reason alone (`ostrich.bank_problem`)."""

    def __init__(self, bank: int, why: str):
        super().__init__(why)
        self.bank, self.why = bank, why


class DeviceSession:
    def __init__(self):
        self.device = None                  # Ostrich | OneRom | None
        self.sync: ImageSync | None = None  # set by Bind
        self._latch = ostrich.ExecLatch()   # an abort that beats the driver's op scope (see its docstring)
        self._progress = None

    def abort(self) -> bool:
        """Call the connected driver's cross-thread cancel seam, if it has one (S7 slice 3).

        This method never closes the device. The worker owns teardown and closes it after the abandoned command
        has unwound. The optional lookup keeps tiny fake devices usable. An abort that lands before the command's
        op scope is entered is latched and applied as the scope opens (True); it is never lost.
        """
        if self._latch.abort_early():
            return True
        dev = self.device
        hook = getattr(dev, "abort", None) if dev is not None else None
        if hook is None:
            return False
        return hook() is not False

    def execute(self, cmd, progress=None):
        try:
            handler = _HANDLERS[type(cmd)]
        except KeyError:
            raise TypeError(f"unknown hardware command {type(cmd).__name__}") from None
        self._progress = progress
        dev = None if isinstance(cmd, _NO_SCOPE) else self.device
        scope = getattr(dev, "op", None)            # fakes have none
        try:
            if scope is None:
                # Keep the two-argument handler seam: tests and integrations can replace a handler directly.
                return handler(self, cmd)
            self._latch.begin()
            try:
                with scope():                           # one operation to cancel across driver call gaps
                    if self._latch.scope_entered():
                        hook = getattr(dev, "abort", None)
                        if hook is not None:
                            hook()
                    return handler(self, cmd)
            finally:
                self._latch.end()
        finally:
            self._progress = None

    def _dev(self):
        if self.device is None:
            raise ostrich.OstrichError("not connected")
        return self.device

    def _select_working_bank(self, work: int):
        """Reads and writes go to the working bank, whatever an earlier session or failure left selected."""
        dev = self._dev()
        if not getattr(dev, "has_banks", True):
            return
        dev.set_rw_bank(work)
        if dev.rw_bank() != work:
            raise ostrich.OstrichError(f"asked for working bank {work} but the Ostrich reports another; nothing done")

    # ----- link -----
    def connect(self, cmd: C.Connect, progress=None) -> C.Connected:
        if not cmd.port:
            dev = ostrich.Ostrich(ostrich.SimulatedOstrich(cmd.sim_image))
        else:
            dev = ostrich.Ostrich(cmd.port)
        try:
            dev.detect()
        except BaseException:       # BaseException: a cancelled detect is not a reason to keep the port open
            dev.close()      # don't keep the port open (Windows would then refuse it)
            raise
        self.device, self.sync = dev, None
        return C.Connected(C.DeviceInfo.of(dev))

    def connect_onerom(self, cmd: C.ConnectOneRom, progress=None) -> C.Connected:
        from ..onerom import OneRom
        dev = OneRom()
        dev.detect()
        self.device, self.sync = dev, None
        return C.Connected(C.DeviceInfo.of(dev))

    def disconnect(self, cmd: C.Disconnect, progress=None) -> C.Disconnected:
        dev = self.device
        if dev is None:
            return C.Disconnected()
        try:
            dev.stop_trace()
        except Exception:       # disconnecting: the port may already be gone, and the link is dropped right after
            pass
        dev.close()
        out = C.Disconnected(getattr(dev, "name", "Ostrich"), bool(getattr(dev, "uncommitted", False)), True)
        self.device, self.sync = None, None
        return out

    # ----- image -----
    def bind(self, cmd: C.Bind, progress=None) -> C.Bound:
        progress = progress or self._progress
        dev = self._dev()
        dev.set_rw_bank(cmd.work_bank)      # edits always go to the working bank
        self.sync = ImageSync(dev, progress=progress)
        return C.Bound(bytes(self.sync.image))

    def push(self, cmd: C.Push, progress=None) -> C.Pushed:
        if self.sync is None:
            raise ostrich.OstrichError("no tune is bound to the device: nothing sent")
        dev = self._dev()
        sent = self.sync.push(cmd.cal, cmd.probes)
        return C.Pushed(sent, bytes(self.sync.image), bool(getattr(dev, "uncommitted", False)))

    def read_rom(self, cmd: C.ReadRom, progress=None) -> C.RomRead:
        progress = progress or self._progress
        dev = self._dev()
        if cmd.work_bank is not None:
            self._select_working_bank(cmd.work_bank)
        img = _call_progress(dev.read_rom, cmd.size, progress=progress) if cmd.size else _call_progress(dev.read_rom, progress=progress)
        if cmd.refresh and self.sync is not None:
            self.sync.image = bytearray(img)
        return C.RomRead(bytes(img))

    def write_rom(self, cmd: C.WriteRom, progress=None) -> C.Done:
        progress = progress or self._progress
        dev = self._dev()
        if cmd.forbid_running_bank and getattr(dev, "has_banks", True) and dev.emulation_bank() == cmd.work_bank:
            raise BankRefused(cmd.work_bank, f"the car is running bank {cmd.work_bank} right now")
        self._select_working_bank(cmd.work_bank)
        _call_progress(dev.write_rom, cmd.image, progress=progress)
        if self.sync is not None:
            self.sync.image = bytearray(cmd.image)
        return C.Done()

    # ----- banks -----
    def check_banks(self, cmd: C.CheckBanks, progress=None) -> C.BankVerdicts:
        progress = progress or self._progress
        dev = self._dev()
        verdicts: dict[int, str | None] = {}
        errors: dict[int, str] = {}
        total = len(cmd.banks)
        for i, n in enumerate(cmd.banks, 1):
            try:
                img = _call_progress(dev.read_bank, n, progress=(lambda done, blocks, text, i=i: progress(i - 1 + done / max(blocks, 1), total, text))
                                           if progress else None)
            except Exception as e:
                verdicts[n], errors[n] = None, str(e)      # unknown: switching stays allowed
                continue
            verdicts[n] = ostrich.bank_problem(img, cmd.ref, cmd.cal_len)
            if progress:
                progress(i, total, f"bank {i} of {total}")
        return C.BankVerdicts(verdicts, errors)

    def get_banks(self, cmd: C.GetBanks, progress=None) -> C.BankState:
        dev = self._dev()
        emu = dev.emulation_bank()
        return C.BankState(emu, dev.rw_bank() if cmd.rw else None)

    def read_bank(self, cmd: C.ReadBank, progress=None) -> C.BankRead:
        progress = progress or self._progress
        return C.BankRead(_call_progress(self._dev().read_bank, cmd.bank, progress=progress))

    def write_bank(self, cmd: C.WriteBank, progress=None) -> C.Done:
        progress = progress or self._progress
        dev = self._dev()
        if cmd.forbid_running_bank and getattr(dev, "has_banks", True) and dev.emulation_bank() == cmd.bank:
            raise BankRefused(cmd.bank, f"the car is running bank {cmd.bank} right now")
        _call_progress(dev.write_bank, cmd.bank, cmd.image, progress=progress)
        if self.sync is not None and cmd.bank == getattr(dev, "rw_bank", lambda: -1)():
            self.sync.image = bytearray(cmd.image)
        return C.Done()

    def copy_bank(self, cmd: C.CopyBank, progress=None) -> C.Done:
        progress = progress or self._progress
        dev = self._dev()
        if cmd.forbid_running_bank and getattr(dev, "has_banks", True) and dev.emulation_bank() == cmd.dst:
            raise BankRefused(cmd.dst, f"the car is running bank {cmd.dst} right now")
        _call_progress(dev.copy_bank, cmd.src, cmd.dst, progress=progress)
        return C.Done()

    def set_emulation_bank(self, cmd: C.SetEmulationBank, progress=None) -> C.Done:
        dev = self._dev()
        chk = cmd.check
        if chk is not None:     # the precondition is decided here, on the device's own thread, right before the switch
            why = chk.why
            try:
                why = ostrich.bank_problem(dev.read_bank(cmd.bank), chk.ref, chk.cal_len)
            except Exception:   # unreadable: the earlier verdict stands (as the window's own re-check always did)
                pass
            if why:
                raise BankRefused(cmd.bank, why)
        dev.set_emulation_bank(cmd.bank)
        return C.Done()

    # ----- trace -----
    def trace_start(self, cmd: C.TraceStart, progress=None) -> C.Done:
        self._dev().start_trace(cmd.lo, cmd.hi)
        return C.Done()

    def trace_stop(self, cmd: C.TraceStop, progress=None) -> C.Done:
        self._dev().stop_trace()
        return C.Done()

    def trace_poll(self, cmd: C.TracePoll, progress=None) -> C.TraceHits:
        return C.TraceHits(tuple(self._dev().trace_hits()))

    # ----- One ROM -----
    def onerom_commit(self, cmd: C.OneRomCommit, progress=None) -> C.Committed:
        dev = self._dev()
        dev.commit(cmd.image)
        dev.detect()                 # back up and serving
        ok = dev.read_rom() == cmd.image
        return C.Committed(ok, bool(getattr(dev, "uncommitted", False)))

    # ----- not the connected device -----
    def scan_ports(self, cmd: C.ScanPorts, progress=None) -> C.PortsFound:
        return C.PortsFound(tuple(ostrich.scan_ports(cmd.last, cmd.last_serial, list(cmd.skip))))

    def hardware_check(self, cmd: C.HardwareCheck, progress=None) -> C.CheckReport:
        from .. import hwcheck
        return C.CheckReport(hwcheck.ostrich_check(cmd.target, cmd.cal, progress=cmd.progress,
                                                   port_name=cmd.port_name))


# Link control and the flash commit are not cancellable operations (design 2.3): no scope for `abort()`.
_NO_SCOPE = (C.Connect, C.ConnectOneRom, C.Disconnect, C.OneRomCommit)

_HANDLERS = {
    C.Connect: DeviceSession.connect, C.ConnectOneRom: DeviceSession.connect_onerom,
    C.Disconnect: DeviceSession.disconnect, C.Bind: DeviceSession.bind, C.Push: DeviceSession.push,
    C.ReadRom: DeviceSession.read_rom, C.WriteRom: DeviceSession.write_rom,
    C.CheckBanks: DeviceSession.check_banks, C.GetBanks: DeviceSession.get_banks,
    C.ReadBank: DeviceSession.read_bank, C.WriteBank: DeviceSession.write_bank,
    C.CopyBank: DeviceSession.copy_bank, C.SetEmulationBank: DeviceSession.set_emulation_bank,
    C.TraceStart: DeviceSession.trace_start, C.TraceStop: DeviceSession.trace_stop,
    C.TracePoll: DeviceSession.trace_poll, C.OneRomCommit: DeviceSession.onerom_commit,
    C.ScanPorts: DeviceSession.scan_ports, C.HardwareCheck: DeviceSession.hardware_check,
}
