"""The command and result vocabulary of the hardware service (S7 slice 1).

Commands are frozen values: ints, strings, `bytes` and tuples, most importantly `binimage.cal_bytes(cal)`, a
snapshot of the cal region taken on the GUI thread. A command never carries a `CalFile`, a widget or a device.
(One exception, slice 1 only: `HardwareCheck` carries the open `CalFile` and a progress callback, because
`hwcheck.ostrich_check` takes them; it has to be turned into values before the work moves off the GUI thread.)

Results come back as frozen values too. A failure travels as `HwFailure`, whose `message` is `str(exception)`
unchanged, so the driver's wording (the S6/S12 "mixed old and new bytes" text) reaches the user as it does today.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .imagesync import Probe


@dataclass(frozen=True)
class DeviceInfo:
    """What the GUI may know about the connected device, copied once so it never reads the live object."""
    name: str = "Ostrich"
    version: str = ""
    has_banks: bool = True
    can_trace: bool = True
    uncommitted: bool = False      # a One ROM serving an image that is not yet saved to its flash

    @classmethod
    def of(cls, dev) -> DeviceInfo:
        return cls(name=getattr(dev, "name", "Ostrich"), version=getattr(dev, "version", ""),
                   has_banks=bool(getattr(dev, "has_banks", True)), can_trace=bool(getattr(dev, "can_trace", True)),
                   uncommitted=bool(getattr(dev, "uncommitted", False)))


@dataclass(frozen=True)
class HwFailure:
    """Why a command failed. Exceptions do not cross the service boundary, so a worker can hand this to the GUI."""
    message: str
    kind: str                  # the exception's class name
    mixed: bool = False        # the device may hold mixed old and new bytes (a PushError partway)
    fatal: bool = True         # today every failure ends the session; only a bad argument (ValueError) does not

    def __str__(self) -> str:
        return self.message

    @classmethod
    def from_exception(cls, e: BaseException) -> HwFailure:
        from ..ostrich import OperationCancelled, PushError
        mixed = isinstance(e, PushError) or (isinstance(e, OperationCancelled) and e.mixed)
        return cls(message=str(e), kind=type(e).__name__, mixed=mixed,
                   fatal=not isinstance(e, ValueError))


# ---------------------------------------------------------------- commands
@dataclass(frozen=True)
class Connect:
    """Open an Ostrich on `port` ("" = the simulator, holding `sim_image`) and ask its version."""
    port: str = ""
    sim_image: bytes | None = None


@dataclass(frozen=True)
class ConnectOneRom:
    """Find a One ROM over USB through the `onerom` tool."""


@dataclass(frozen=True)
class Disconnect:
    """Stop any trace, close the link, drop the device."""


@dataclass(frozen=True)
class Bind:
    """Select the working bank and read the whole ROM: the device's image becomes the baseline for pushes."""
    work_bank: int


@dataclass(frozen=True)
class Push:
    """Send the bytes that differ between the device's image and the tune (`cal`: `cal_bytes` snapshot)."""
    cal: bytes
    probes: tuple[Probe, ...]
    manual: bool = False


@dataclass(frozen=True)
class ReadRom:
    """Read the ROM; with `work_bank` first select it for reads and writes. `refresh` replaces the image the
    device is believed to hold (a compare does, a plain BIN save does not)."""
    work_bank: int | None = None
    size: int | None = None
    refresh: bool = False


@dataclass(frozen=True)
class WriteRom:
    """Write a whole 32K image to the working bank and verify it."""
    image: bytes
    work_bank: int
    forbid_running_bank: bool = False


@dataclass(frozen=True)
class CheckBanks:
    """Read each bank in `banks` and say whether the car could run it (`ostrich.bank_problem`)."""
    banks: tuple[int, ...]
    ref: bytes | None = None
    cal_len: int = 0


@dataclass(frozen=True)
class GetBanks:
    """Which bank the car runs, and (with `rw`) which one reads and writes go to."""
    rw: bool = True


@dataclass(frozen=True)
class ReadBank:
    bank: int


@dataclass(frozen=True)
class WriteBank:
    bank: int
    image: bytes
    forbid_running_bank: bool = False


@dataclass(frozen=True)
class CopyBank:
    src: int
    dst: int
    forbid_running_bank: bool = False


@dataclass(frozen=True)
class BankCheck:
    """A precondition of `SetEmulationBank`, run by the worker immediately before the switch: read the target
    bank again and refuse the switch unless the car could run it (`ostrich.bank_problem`). `ref` and `cal_len` are
    what `CheckBanks` takes; `why` is the earlier verdict that made the window ask, which stands if the bank cannot
    be read (an unread bank is not a reason to switch onto one already known bad)."""
    ref: bytes | None = None
    cal_len: int = 0
    why: str = ""


@dataclass(frozen=True)
class SetEmulationBank:
    """Switch the bank the car runs. With `check`, the worker first re-reads the bank (see `BankCheck`): the check and
    the switch are one command, so nothing can run between them.

    `panic` marks the safety switch (the PANIC button, F12, the watchdog). The queue never lets a switch that is not
    one replace or overtake a queued PANIC (`hw.queue`); it changes nothing about how the worker runs the command."""
    bank: int
    check: BankCheck | None = None
    panic: bool = False


@dataclass(frozen=True)
class TraceStart:
    lo: int
    hi: int


@dataclass(frozen=True)
class TraceStop:
    pass


@dataclass(frozen=True)
class TracePoll:
    pass


@dataclass(frozen=True)
class OneRomCommit:
    """Save `image` to the One ROM's flash, wait for it to come back, and read it back to compare."""
    image: bytes


@dataclass(frozen=True)
class ScanPorts:
    """Probe the likely USB serial ports for an Ostrich (never `skip`)."""
    last: str = ""
    last_serial: str = ""
    skip: tuple[str, ...] = ()


@dataclass(frozen=True)
class HardwareCheck:
    """The hardware check dialog's Ostrich test: it opens its own link, apart from the connected device."""
    target: Any                                 # a port name or a simulated port
    cal: Any = None                             # the open CalFile (slice 1 only, see the module docstring)
    progress: Callable | None = field(default=None, compare=False)
    port_name: str | None = None


# ---------------------------------------------------------------- results
@dataclass(frozen=True)
class Done:
    """Success with nothing to report."""


@dataclass(frozen=True)
class Connected:
    info: DeviceInfo


@dataclass(frozen=True)
class Disconnected:
    name: str = "Ostrich"
    uncommitted: bool = False
    was_open: bool = False


@dataclass(frozen=True)
class Bound:
    image: bytes


@dataclass(frozen=True)
class Pushed:
    sent: int
    image: bytes
    uncommitted: bool = False             # One ROM live bytes are not yet saved to flash


@dataclass(frozen=True)
class RomRead:
    image: bytes


@dataclass(frozen=True)
class BankVerdicts:
    verdicts: dict[int, str | None]            # bank -> why the car could not run it, None when it could or unknown
    errors: dict[int, str]                     # bank -> the read error, for banks that could not be read


@dataclass(frozen=True)
class BankState:
    emulation: int
    rw: int | None = None


@dataclass(frozen=True)
class BankRead:
    image: bytes


@dataclass(frozen=True)
class TraceHits:
    hits: tuple[int, ...]


@dataclass(frozen=True)
class Committed:
    ok: bool
    uncommitted: bool = False             # the commit result also refreshes the GUI's immutable device copy


@dataclass(frozen=True)
class PortsFound:
    found: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class CheckReport:
    report: Any
