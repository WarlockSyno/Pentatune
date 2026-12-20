"""Single-cable logging through a One ROM (RBCP pipes), so one USB lead both tunes and logs.

The ECU sends bytes to the One ROM by *reading* ROM addresses: RBCP (piersfinlayson/
rom-bus-control-protocol, spec 0.1.3) decodes the low address byte A0-A7 of each read on a
chosen "command page" as one command byte. PIPE_WRITE (group 0x04, command 0x02) passes up to
four bytes to pipe 0, which One ROM forwards to the PC on its USB serial port (/dev/ttyACM*).
The One ROM answers in a small "back-channel" it overlays on the ROM image, which the ECU reads
as ordinary ROM data.

This module has three parts:

* `firmware_patch(asm_text, layout)`: adds the ECU side to the T-SMEC ASM. At reset (before the
  RAM clear) it resets the One ROM's RBCP state and enters command-response mode; the knock and
  ENTER have to be contiguous ROM reads, so they run from a routine copied into internal RAM
  (internal RAM is never on the ROM bus). Then every `every`-th main loop, before the 10.75 ms
  wait, it sends one frame of RAM values. With an Ostrich or a plain EPROM the back-channel byte
  never reads 0xBB, so the loop hook does nothing.
* `FrameParser`: finds frames in the serial stream, which also carries One ROM's own log text.
* `RbcpSource`: a log source like `SerialSource`, for the app and `pentatune rbcp log`.

Frame: A5 5A, sequence (Counter_MainLoop), layout id, the channel bytes (words high byte first),
then a checksum byte that makes the whole frame sum to 0.

Memory map (27C256 at 0x8000): code at 0xF000, back-channel 0xFC00-0xFC0F (zeros in the image),
command page 0xFD00-0xFDFF (read only, contents unused). All in the free ROM 0xD4EA-0xFE9F.
The key-off ROM checksum (CaculateChecksum) is corrected for the back-channel bytes the One ROM
changes, so it doesn't set code 53.

Everything here is tested against an emulated One ROM only (tests/test_rbcp.py); the timings
One ROM needs between reset steps and how fast it answers are not documented (inferred).
"""
from __future__ import annotations

import json
import re
import time
import zlib
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .channels import Channel
from ..platform import TSMEC_V19 as _V19

ROM_BASE = _V19.need_window("rom").start     # ECU address of image offset 0 (ticket 03)
CODE_ORG = 0xF000
BCH = 0xFC00                 # back-channel (4-byte aligned), ROM offset 0x7C00
BCH_SIZE = 16
PAGE = 0xFD00                # command page, page value 0x7D relative to the ROM
RAM_BUF = 0x80               # internal RAM for the knock routine, cleared by the reset code after
COMPLETE, STATUS_OK = 0xBB, 0xCC
KNOCK = b"!RBCP!"
RESET = 0xAA
SYNC = b"\xa5\x5a"
SETUP_POLLS = 600            # x ~13 cycles: ~4 ms at 2 MHz, inside the 16 ms COP timeout
LOOP_POLLS = 60              # ~0.4 ms per command before giving up on this frame
PAUSE = 400                  # x 6 cycles: ~1.2 ms between reset steps
SEQ_SYMBOL = "Counter_MainLoop"


@dataclass
class Layout:
    """What goes in a frame: these channels' RAM bytes, every `every`-th main loop (1, 2, 4, 8)."""
    channels: list[Channel]
    every: int = 2
    seq_addr: int = 0x80
    lid: int = field(default=-1)

    def __post_init__(self):
        if self.every not in (1, 2, 4, 8, 16):
            raise ValueError("every must be 1, 2, 4, 8 or 16 main loops")
        if any(a >= 0x100 for c in self.channels for a in c.addresses):
            raise ValueError("only internal RAM (0x00-0xFF) can be logged this way")
        if self.lid < 0:
            key = ";".join(f"{c.symbol}:{c.address}:{c.size}" for c in self.channels) + f";{self.every}"
            self.lid = zlib.crc32(key.encode()) & 0xFF

    @property
    def addresses(self) -> list[int]:
        return [a for c in self.channels for a in c.addresses]

    @property
    def frame_len(self) -> int:
        return len(SYNC) + 2 + len(self.addresses) + 1

    def decode(self, data: bytes) -> dict[str, float]:
        out, i = {}, 0
        for c in self.channels:
            raw = 0
            for _ in range(c.size):
                raw = raw << 8 | data[i]
                i += 1
            out[c.name] = c.to_eng(raw)
        return out

    def to_json(self) -> str:
        return json.dumps({"every": self.every, "seq_addr": self.seq_addr, "lid": self.lid,
                           "channels": [asdict(c) for c in self.channels]}, indent=1)

    @classmethod
    def from_json(cls, text: str) -> "Layout":
        d = json.loads(text)
        return cls([Channel(**c) for c in d["channels"]], d["every"], d.get("seq_addr", 0x80), d["lid"])

    @classmethod
    def load(cls, path: str | Path) -> "Layout":
        return cls.from_json(Path(path).read_text())


# ----- ECU side -----

def _ram_routine(values: bytes) -> bytes:
    """68HC11 code for internal RAM: one `ldaa $FDvv` per byte, then rts. Nothing but these
    reads touches the ROM bus (ldaa extended has no dummy $FFFF cycles)."""
    return b"".join(bytes((0xB6, PAGE >> 8, v)) for v in values) + b"\x39"


def setup_sequences() -> list[bytes]:
    """The four read bursts at reset: the spec's reset sequence (5 resets, 1 reset, knock + reset)
    and then knock + ENTER_CMD_RESP."""
    page = (PAGE - ROM_BASE) >> 8
    off = BCH - ROM_BASE
    enter = bytes((0x00, 0x01, page & 0xFF, page >> 8, off & 0xFF, off >> 8 & 0xFF, off >> 16,
                   BCH_SIZE & 0xFF, BCH_SIZE >> 8, COMPLETE, STATUS_OK))
    return [bytes([RESET]) * 10, bytes([RESET]) * 2, KNOCK + bytes([RESET]) * 2, KNOCK + enter]


def _db(name: str, data: bytes) -> list[str]:
    out = [f"{name}:"]
    for i in range(0, len(data), 12):
        out.append("\t.db " + ", ".join(f"0x{b:02x}" for b in data[i:i + 12]))
    return out


def _ram(symbols: dict[int, str], a: int) -> str:
    """A RAM address as the ASM names it (Name, Name+1 for a word's low byte, or hex)."""
    if a in symbols:
        return symbols[a]
    if a - 1 in symbols:
        return symbols[a - 1] + "+1"
    return f"0x{a:02x}"


def _frame_sources(layout: Layout, symbols: dict[int, str]) -> list[str]:
    """One `ldab` operand per frame byte, the checksum excluded."""
    def ram(a: int) -> str:
        return _ram(symbols, a)
    return (["#0xa5", "#0x5a", ram(layout.seq_addr), f"#0x{layout.lid:02x}"]
            + [ram(a) for a in layout.addresses])


def routines(layout: Layout, symbols: dict[int, str] | None = None) -> str:
    """The patch's own code and data, placed at CODE_ORG and BCH."""
    symbols = symbols or {}
    seqs = setup_sequences()
    src = _frame_sources(layout, symbols) + ["CHECKSUM"]
    L = [";", "; ----- RBCP single-cable logging (One ROM pipe 0), added by tsmec rbcp patch -----",
         f"; frame: A5 5A seq id + {len(layout.addresses)} data bytes + checksum, every {layout.every} loop(s)",
         f"; channels: {', '.join(c.name for c in layout.channels)}",
         f"RBCP_BCH == 0x{BCH:04x}", f"RBCP_PAGE == 0x{PAGE:04x}", f"RBCP_RAM == 0x{RAM_BUF:02x}",
         f"\t.org 0x{CODE_ORG:04x}",
         "; at reset, interrupts off, before the RAM clear: put the One ROM in command-response mode",
         "RbcpSetup:", "\tpshx", "\tpshy"]
    for i, s in enumerate(seqs[:3], 1):
        L += [f"\tldx #RbcpT{i}", f"\tldab #{len(_ram_routine(s))}", "\tjsr RbcpRam", "\tjsr RbcpPause"]
    L += ["\tldab RBCP_BCH+2", "\tpshb", "\tldx #RbcpT4", f"\tldab #{len(_ram_routine(seqs[3]))}",
          "\tjsr RbcpRam", "\tpulb", f"\tldx #{SETUP_POLLS}", "\tjsr RbcpWait",
          "\tpuly", "\tpulx", "\trts",
          "; copy B bytes from X to internal RAM and run them there",
          "RbcpRam:", "\tldy #RBCP_RAM",
          "RbcpR1:", "\tldaa 0,x", "\tstaa 0,y", "\tinx", "\tiny", "\tdecb", "\tbne RbcpR1", "\tjmp RBCP_RAM",
          "RbcpPause:", "\tjsr ResetCopTimer", f"\tldx #{PAUSE}",
          "RbcpP1:", "\tdex", "\tbne RbcpP1", "\trts",
          "; B = token LSB before the command, X = poll budget. Carry clear = done and OK. Keeps A.",
          "RbcpWait:",
          "RbcpW1:", "\tcmpb RBCP_BCH+2", "\tbne RbcpW2", "\tdex", "\tbne RbcpW1", "\tsec", "\trts",
          "RbcpW2:", "\tldab RBCP_BCH+4", f"\tcmpb #0x{COMPLETE:02x}", "\tbeq RbcpW3", "\tdex", "\tbne RbcpW2",
          "\tsec", "\trts",
          "RbcpW3:", "\tldab RBCP_BCH+5", f"\tcmpb #0x{STATUS_OK:02x}", "\tbeq RbcpW4", "\tsec", "\trts",
          "RbcpW4:", "\tclc", "\trts",
          "; send byte B (one read on the command page), add it to the checksum in A",
          "RbcpData:", "\tldx #RBCP_PAGE", "\tabx", "\tcmpb 0,x", "\taba", "\trts",
          "; key-off ROM checksum: take out the back-channel bytes (zero in the image). Keeps X.",
          "RbcpChkAdj:", "\tpshx", "\tldx #RBCP_BCH",
          "RbcpC1:", "\tsuba 0,x", "\tinx", f"\tcpx #RBCP_BCH+{BCH_SIZE}", "\tbne RbcpC1", "\tpulx", "\trts",
          "; main loop: one frame every few loops, only when a One ROM is in command-response mode",
          "RbcpLoop:", "\tldab RBCP_BCH+4", f"\tcmpb #0x{COMPLETE:02x}", "\tbne RbcpNo",
          f"\tldab {_ram(symbols, layout.seq_addr)}",
          f"\tandb #0x{layout.every - 1:02x}", "\tbeq RbcpGo", "RbcpNo:", "\trts", "RbcpGo:", "\tclra"]
    for g in range(0, len(src), 4):
        part = src[g:g + 4]
        L += [f"; PIPE_WRITE {len(part)} byte(s)", "\tldab RBCP_BCH+2", "\tpshb",
              "\tcmpb RBCP_PAGE+0x04", "\tcmpb RBCP_PAGE+0x02"]
        for s in part + ["#0x00"] * (4 - len(part)):
            L += ["\tnega", "\ttab"] if s == "CHECKSUM" else [f"\tldab {s}"]
            L.append("\tjsr RbcpData")
        L += ["\tcmpb RBCP_PAGE+0x00", f"\tcmpb RBCP_PAGE+0x{len(part):02x}", "\tpulb",
              f"\tldx #{LOOP_POLLS}", "\tjsr RbcpWait", f"\tbcc RbcpG{g // 4}", "\trts", f"RbcpG{g // 4}:"]
    L += ["\trts"]
    for i, s in enumerate(seqs, 1):
        L += _db(f"RbcpT{i}", _ram_routine(s))
    L += [f"\t.org 0x{BCH:04x}", "RbcpBackChannel:", "\t.db " + ", ".join(["0"] * BCH_SIZE), ";"]
    return "\n".join(L) + "\n"


def symbols_addr(symbols: dict[int, str], name: str) -> int | None:
    return next((a for a, n in symbols.items() if n == name), None)


_EQU = re.compile(r"^(\w+)\s*==\s*(0x[0-9A-Fa-f]+)")


def ram_symbols(asm_text: str) -> dict[int, str]:
    out: dict[int, str] = {}
    for line in asm_text.splitlines():
        m = _EQU.match(line.strip())
        if m and int(m[2], 16) < 0x100:
            out.setdefault(int(m[2], 16), m[1])
    return out


class PatchError(ValueError):
    pass


def _insert(lines: list[str], pattern: str, new: list[str], where: str) -> None:
    rx = re.compile(pattern)
    hits = [i for i, l in enumerate(lines) if rx.match(l.split(";")[0])]
    if len(hits) != 1:
        raise PatchError(f"expected one line matching {pattern!r} ({where}), found {len(hits)}")
    i = hits[0]
    if where == "label":          # "Label: instr" -> "Label: new..." then "\tinstr"
        lab, rest = lines[i].split(":", 1)
        lines[i:i + 1] = [f"{lab}:\t{new[0].strip()}", *new[1:], "\t" + rest.strip()]
    elif where == "after":
        lines[i + 1:i + 1] = new
    else:
        lines[i:i] = new


def firmware_patch(asm_text: str, layout: Layout) -> str:
    """T-SMEC v19 ASM text with RBCP logging added. Raises PatchError if a hook point isn't found
    exactly once (another firmware version), or if the ASM already has the patch."""
    if "RbcpSetup" in asm_text:
        raise PatchError("this ASM already has the RBCP logging patch")
    syms = ram_symbols(asm_text)
    if symbols_addr(syms, SEQ_SYMBOL) != layout.seq_addr:
        raise PatchError(f"{SEQ_SYMBOL} isn't at 0x{layout.seq_addr:02x} in this ASM")
    lines = asm_text.splitlines()
    _insert(lines, r"^L1605:\s*clrb\b", ["jsr  RbcpSetup\t; RBCP: One ROM command-response mode"], "label")
    _insert(lines, r"^\s+jsr\s+IncrementLoopCounters_MM\b", ["\tjsr  RbcpLoop\t; RBCP: send a log frame"], "after")
    _insert(lines, r"^L1290:\s*cmpa\s+ENDITM_ECUID\+1", ["jsr  RbcpChkAdj\t; RBCP: back-channel bytes"], "label")
    _insert(lines, r"^\s+\.org\s+0HFEA0\s*$", routines(layout, syms).splitlines(), "before")
    return "\n".join(lines) + "\n"


# ----- PC side -----

class FrameParser:
    """Bytes in, decoded frames out. Skips anything that isn't a whole frame with the right id and
    checksum (One ROM's log text shares the port)."""

    def __init__(self, layout: Layout):
        self.layout = layout
        self.buf = bytearray()
        self.frames = 0
        self.skipped = 0          # bytes thrown away while looking for a frame
        self.dropped = 0          # frames missing, from gaps in the sequence
        self._seq: int | None = None

    def feed(self, data: bytes) -> list[tuple[int, dict[str, float]]]:
        self.buf += data
        out, n = [], self.layout.frame_len
        while True:
            i = self.buf.find(SYNC)
            if i < 0:
                keep = 1 if self.buf[-1:] == SYNC[:1] else 0
                self.skipped += len(self.buf) - keep
                del self.buf[:len(self.buf) - keep]
                return out
            if i:
                self.skipped += i
                del self.buf[:i]
            if len(self.buf) < n:
                return out
            f = bytes(self.buf[:n])
            if f[3] != self.layout.lid or sum(f) & 0xFF:
                self.skipped += 1
                del self.buf[:1]
                continue
            del self.buf[:n]
            seq = f[2]
            if self._seq is not None:
                gap = ((seq - self._seq) & 0xFF) // self.layout.every - 1
                self.dropped += max(0, gap)
            self._seq = seq
            self.frames += 1
            out.append((seq, self.layout.decode(f[4:-1])))


def find_port() -> str | None:
    """The One ROM's USB serial port (vid 0x1209, pid 0xf542), if pyserial can see it."""
    try:
        from serial.tools import list_ports
    except ImportError:
        return None
    for p in list_ports.comports():
        if p.vid == 0x1209 and p.pid == 0xF542:
            return p.device
    return None


class RbcpSource:
    """Live values from the ECU through the One ROM's USB serial port (pipe 0)."""

    def __init__(self, port: str | object, layout: Layout):
        if isinstance(port, str):
            import serial  # pyserial; imported here so the app runs without it
            port = serial.Serial(port, timeout=0.2)
        self.port = port
        self.layout = layout
        self.channels = list(layout.channels)
        self.parser = FrameParser(layout)
        self._open = True

    def samples(self):
        t0 = time.monotonic()
        try:
            while self._open:
                data = self.port.read(256)
                if not data:
                    continue
                for _seq, vals in self.parser.feed(data):
                    yield time.monotonic() - t0, vals
        finally:
            close = getattr(self.port, "close", None)
            if close:
                close()

    def close(self):
        self._open = False
