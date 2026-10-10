"""Find the Ostrich, the ECU logger cable and the serial wideband without asking.

Each role remembers the USB serial number of its adapter, so it is found again when Linux or Windows
hands it a new name after a replug (ttyUSB1 <-> ttyUSB2, COM3 <-> COM5). Nothing is guessed for a
role the user pinned to a port by hand. Only USB-serial adapters are looked at, so a laptop's LTE
modem or a built-in COM port is never opened.

`resolve` is pure (ports, settings-like dict, probe) so it is tested without hardware; the app runs it
on a timer in a worker thread.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace

from .ostrich import BAUD, FTDI

# USB-serial bridge chips: FTDI, WCH CH340/CH341, Silicon Labs CP210x, Prolific PL2303
USB_SERIAL_VIDS = {0x0403, 0x1A86, 0x10C4, 0x067B}
ROLES = ("ost", "log", "wb")
LABELS = {"ost": "Ostrich", "log": "ECU logger", "wb": "Wideband"}
INTERVAL_MS = 5000
AUTO_KEY = "ports/auto"


@dataclass
class Role:
    port: str = ""
    serial: str = ""
    manual: bool = False     # the user picked this port; auto-detect leaves it alone
    guess: bool = False      # filled by elimination (the one adapter left), not proven yet


@dataclass
class Scan:
    roles: dict[str, Role]
    changed: list[str] = field(default_factory=list)
    tried: set[str] = field(default_factory=set)   # adapters that didn't answer as an Ostrich
    versions: dict[str, str] = field(default_factory=dict)


def is_usb_serial(p) -> bool:
    return getattr(p, "vid", None) in USB_SERIAL_VIDS


def _key(p) -> str:
    return getattr(p, "serial_number", None) or p.device


def load(settings) -> dict[str, Role]:
    def b(v):
        return v in (True, "true", "1", 1)
    return {r: Role(settings.value(f"{r}_port", "") or "", settings.value(f"{r}_serial", "") or "",
                    b(settings.value(f"{r}_manual", False)), b(settings.value(f"{r}_guess", False)))
            for r in ROLES}


def store(settings, role: str, r: Role) -> None:
    settings.setValue(f"{role}_port", r.port)
    settings.setValue(f"{role}_serial", r.serial)
    settings.setValue(f"{role}_manual", r.manual)
    settings.setValue(f"{role}_guess", r.guess)


def serial_of(device: str, ports=None) -> str:
    if ports is None:
        ports = comports()
    return next((p.serial_number or "" for p in ports if p.device == device), "")


def pin(settings, role: str, device: str, ports=None) -> None:
    """The user picked `device` for `role`: keep it there (following its adapter if renamed)."""
    store(settings, role, Role(device, serial_of(device, ports) if device else "", manual=bool(device)))


def unpin(settings, role: str) -> None:
    """Back to auto-detect for `role`."""
    r = load(settings)[role]
    store(settings, role, replace(r, manual=False))


def confirm(settings, role: str, device: str, ports=None) -> None:
    """`device` just worked for `role` (an Ostrich answered, logging started): remember its adapter."""
    r = load(settings)[role]
    sn = serial_of(device, ports)
    store(settings, role, replace(r, port=device, serial=sn or (r.serial if device == r.port else ""), guess=False))


def resolve(ports, roles: dict[str, Role], probe=None, busy: dict[str, str] | None = None,
            tried: set[str] | None = None) -> Scan:
    """Where each role is now.

    ports: list_ports entries. roles: the current assignment (from `load`). busy: role -> device for
    links open right now; those roles don't move and their devices are never probed. probe(device)
    returns an Ostrich version string or None; it is only called on unclaimed FTDI adapters, once per
    plug-in (`tried` carries the ones that didn't answer between scans).
    """
    busy = busy or {}
    present = {p.device for p in ports}
    usb = [p for p in ports if is_usb_serial(p)]
    tried = {k for k in (tried or set()) if k in {_key(p) for p in usb}}   # unplugged: probe again next time
    by_serial = {p.serial_number: p.device for p in usb if p.serial_number}
    new: dict[str, Role] = {}
    claimed: set[str] = set(busy.values())

    # 1. links in use, then manual pins, then remembered adapters
    order = sorted(ROLES, key=lambda r: (r not in busy, not roles[r].manual))
    for role in order:
        r = roles[role]
        if role in busy:
            new[role] = replace(r, port=busy[role])
            continue
        if r.guess and not r.manual:
            new[role] = Role()               # guesses are made again below, after the Ostrich probe
            continue
        if r.serial and r.serial in by_serial:
            dev = by_serial[r.serial]
        elif r.manual:
            dev = r.port                     # pinned: stays even while unplugged
        elif r.port and r.port in present and not r.serial and not r.guess:
            dev = r.port                     # set before serial numbers were remembered (older settings)
        else:
            dev = ""
        if dev and dev in claimed and not r.manual:
            dev = ""
        if dev:
            claimed.add(dev)
        sn = r.serial or next((s for s, d in by_serial.items() if d == dev), "")
        new[role] = replace(r, port=dev, serial=sn)
    scan = Scan(new, tried=tried)

    # 2. an Ostrich not found yet: ask unclaimed FTDI adapters for their version (read-only "VV")
    ost = new["ost"]
    if not ost.port and not ost.manual and probe:
        for p in usb:
            if p.device in claimed or (getattr(p, "vid", None), getattr(p, "pid", None)) != FTDI:
                continue
            if _key(p) in tried:
                continue
            try:
                ver = probe(p.device)
            except Exception:
                ver = None
            if ver:
                new["ost"] = Role(p.device, p.serial_number or "")
                scan.versions["ost"] = ver
                claimed.add(p.device)
                break
            tried.add(_key(p))

    # 3. the logger by elimination: exactly one USB-serial adapter left over
    lg = new["log"]
    if not lg.port and not lg.manual and "log" not in busy:
        remembered = {new[r].serial for r in ROLES if r != "log" and new[r].serial}
        free = [p for p in usb if p.device not in claimed
                and not (p.serial_number and p.serial_number in remembered)]
        if len(free) == 1 and free[0].serial_number:   # no serial (many CH340s): could be the wideband
            new["log"] = Role(free[0].device, free[0].serial_number or "", guess=True)
            if lg.serial and lg.serial != (free[0].serial_number or ""):
                new["log"] = replace(new["log"], port="", guess=False, serial=lg.serial)   # its own cable is out

    scan.changed = [r for r in ROLES if (new[r].port, new[r].guess) != (roles[r].port, roles[r].guess)
                    or new[r].serial != roles[r].serial]
    return scan


def comports() -> list:
    try:
        from serial.tools import list_ports
    except ImportError:
        return []
    return list(list_ports.comports())


def probe_ostrich(device: str) -> str | None:
    """The Ostrich's version on `device`, or None. Sends only the read-only version query."""
    import serial
    from .ostrich import Ostrich
    try:
        s = serial.Serial(device, BAUD, timeout=0.3, exclusive=True)   # never share a port another program has open
    except Exception:
        return None
    try:
        return Ostrich(s).detect()
    except Exception:
        return None
    finally:
        s.close()


def describe(role: str, r: Role) -> str:
    if not r.port:
        return f"{LABELS[role]}: not found"
    how = "set by hand" if r.manual else "best guess" if r.guess else "found"
    return f"{LABELS[role]}: {r.port} ({how})"
