"""The two halves of the old `ostrich.LiveSync` (S7 slice 1).

- Pure functions of `(image, cal_bytes)`: what the Ostrich should hold, what differs, whether the tune's
  layout matches. They read no `CalFile`, so the GUI can compute them from a snapshot
  (`cal.binimage.cal_bytes`) and a worker can later be handed only immutable bytes.
- `ImageSync`: the I/O half. It owns the device and its belief of what the device holds (`image`) and
  sends the runs that differ. It never sees a `CalFile`.

`ostrich.LiveSync` stays as a thin compatibility class composing both, for the CLI and the tests.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import NamedTuple

from .. import ostrich
from ..build import checksum
from ..cal.binimage import cal_bytes
from ..cal.parser import CalFile
from ..ostrich import ROM_SIZE, OperationCancelled, OstrichError, PushError


class Probe(NamedTuple):
    """One byte-or-word the layout check reads: where it sits in the ROM and its width."""
    cname: str
    offset: int       # into the ROM image (and into `cal_bytes`: the cal is contiguous from 0x8000)
    size: int


def layout_probes(cal: CalFile) -> tuple[Probe, ...]:
    """The datums that give a table's layout away: a curve's point count, a word curve's 0xFF end.
    Positions only, taken from the cal's structure; the values come from `cal_bytes` at those offsets."""
    at = {id(d): addr - checksum.ROM_BASE for addr, d in ostrich.cal_layout(cal)}
    out = []
    for t in cal.tables:
        if t.kind.value == "curve" and t.data:
            d = t.data[0]
        elif t.kind.value == "wcurve" and t.data:
            d = t.data[-1]
        else:
            continue
        out.append(Probe(t.cname, at[id(d)], d.size))
    return tuple(out)


def wanted_image(image: bytes | bytearray, cal: bytes, chkfix: int | None = checksum.MP_TUNER_FIX) -> bytes:
    """`image` with the tune's bytes laid over it and the checksum fix-up byte set: what the device should hold."""
    img = bytearray(image)
    img[:len(cal)] = cal
    if chkfix is not None:
        img = bytearray(checksum.fix(bytes(img), chkfix))
    return bytes(img)


def pending_runs(image: bytes | bytearray, cal: bytes, chkfix: int | None = checksum.MP_TUNER_FIX) -> list[tuple[int, int]]:
    return ostrich._runs(bytes(image), wanted_image(image, cal, chkfix))


def in_sync(image: bytes | bytearray, cal: bytes, chkfix: int | None = checksum.MP_TUNER_FIX) -> bool:
    return not pending_runs(image, cal, chkfix)


def firmware_ok(image: bytes | bytearray) -> bool:
    """False when the device holds no usable program (blank, or checksum bad)."""
    return bytes(image[-2:]) != b"\xFF\xFF" and checksum.is_valid(bytes(image))


def layout_mismatches(image: bytes | bytearray, cal: bytes, probes: tuple[Probe, ...]) -> list[str]:
    """Tables whose layout bytes on the device differ from the tune's: a tune for another build."""
    return [p.cname for p in probes
            if int.from_bytes(image[p.offset:p.offset + p.size], "big") != int.from_bytes(cal[p.offset:p.offset + p.size], "big")]


def mismatch_error(bad: list[str]) -> OstrichError:
    return OstrichError("the open tune's layout doesn't match the Ostrich's (" + ", ".join(bad[:5])
                        + "): nothing sent. Write a BIN built from this tune first.")


def push_runs(dev, image: bytearray, want: bytes, account: Callable[[int], None]) -> int:
    """Send every run where `image` differs from `want`, one 'W' chunk at a time, updating `image` as each is
    ACKed. A write that fails after any chunk was ACKed (including a single chunk that was ACKed and then failed
    its read-back) raises PushError; one that failed before anything was ACKed raises the plain error.
    `account` is told how many bytes went over, also when it raises."""
    sent = 0
    try:
        for s, e in ostrich._runs(bytes(image), want):
            for cs in range(s, e, ostrich.SMALL_MAX):       # one 'W' command at a time, so `sent` is exact
                ce = min(cs + ostrich.SMALL_MAX, e)
                dev.chunk_acked = False
                dev.write(checksum.ROM_BASE + cs, want[cs:ce])
                image[cs:ce] = want[cs:ce]
                sent += ce - cs
    except Exception as e:
        # Partway means some chunk was ACKed: an earlier one, or this one (ACKed, then failed verify).
        if not sent and not getattr(dev, "chunk_acked", False):
            raise
        raise PushError(f"{e}. The update stopped partway, so the Ostrich's checksum is probably bad: "
                        "the car will set code 53 at the next key-on. Reconnect and send the changes "
                        "again (or write a BIN) before you turn the key off.") from e
    except OperationCancelled as e:
        # A cancel never retries. Once a chunk went out the Ostrich holds a mix: same text as a failed push.
        if not sent and not getattr(dev, "chunk_acked", False):
            raise
        raise OperationCancelled(f"{e} The update stopped partway, so the Ostrich's checksum is probably bad: "
                                 "the car will set code 53 at the next key-on. Reconnect and send the changes "
                                 "again (or write a BIN) before you turn the key off.", mixed=True) from e
    finally:
        account(sent)
    return sent


class ImageSync:
    """The device and what it holds. Built by reading the whole ROM; pushes need only the tune's bytes."""

    def __init__(self, dev, progress: Callable | None = None):
        self.dev = dev
        self.chkfix = checksum.MP_TUNER_FIX     # MP Tuner's correction byte, free in every T-SMEC build
        if progress is None:
            image = dev.read_rom(ROM_SIZE)
        else:
            try:
                image = dev.read_rom(ROM_SIZE, progress=progress)
            except TypeError as e:
                if "unexpected keyword argument" not in str(e) or "progress" not in str(e):
                    raise
                image = dev.read_rom(ROM_SIZE)
        self.image = bytearray(image)
        self.bytes_sent = 0

    def firmware_ok(self) -> bool:
        return firmware_ok(self.image)

    def push(self, cal: bytes, probes: tuple[Probe, ...]) -> int:
        """Send every changed byte; returns how many went over. Refuses (nothing sent) when the tune's layout
        differs from what the device holds."""
        bad = layout_mismatches(self.image, cal, probes)
        if bad:
            raise mismatch_error(bad)
        return push_runs(self.dev, self.image, wanted_image(self.image, cal, self.chkfix), self._count)

    def _count(self, n: int):
        self.bytes_sent += n


class ImageView:
    """What the GUI keeps of a bound device: its last known image and the open tune. Answers the sync
    questions (lights, bind warnings, compare) with the pure functions; sends nothing."""

    def __init__(self, cal: CalFile, image: bytes | bytearray):
        self.cal, self.image = cal, bytearray(image)
        self.probes = layout_probes(cal)
        self.chkfix = checksum.MP_TUNER_FIX

    def firmware_ok(self) -> bool:
        return firmware_ok(self.image)

    def pending(self) -> list[tuple[int, int]]:
        return pending_runs(self.image, cal_bytes(self.cal), self.chkfix)

    def in_sync(self) -> bool:
        return not self.pending()

    def layout_mismatches(self) -> list[str]:
        return layout_mismatches(self.image, cal_bytes(self.cal), self.probes)
