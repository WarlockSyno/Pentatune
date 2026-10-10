"""One ROM (piersfinlayson/one-rom, the RP2350 "Fire" boards) as a live-tuning EPROM emulator.

It sits in the SMEC's 27C256 socket and serves the image from RAM. With the USB system plugin
("Standard" deployment, firmware v0.6.7 and later) the image being served can be read and changed
while the car runs. This class drives the official `onerom` command-line tool and gives the suite
the same calls as an Ostrich (`detect`, `read_rom`, `read`, `write`, `write_rom`, `close`), so live
updates, compare-on-connect and read-back verify all work unchanged.

Differences from the Ostrich, from One ROM's docs (docs/CLI-MANUAL.md):
- Live changes are RAM only: "Changes are transient — lost on reboot". Saving them needs a full
  `onerom program`, which restarts the board, so the key must be off. `uncommitted` tracks this.
- No banks: the image is picked by jumpers at power-up. No instant safe-bank switch, no address trace.

Offsets: the ECU's ROM address 0x8000 is the chip's address 0 (a 27C256 has no A15), so a ROM
address maps to the logical offset `addr - 0x8000` the CLI uses (inferred: the manual's only example
is part of a bigger chip).
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .ostrich import ROM_BASE, ROM_SIZE, OstrichError

CHIP = "27256"


class OneRomError(OstrichError):
    pass


_SCAN = re.compile(r"One ROM\s+(?P<board>Fire\s+\d+\s*\w*)\s*-\s*Firmware:\s*(?P<fw>v?[\d.]+)"
                   r"\s+State:\s*(?P<state>\w+)\s+Serial:\s*(?P<serial>\S+)", re.I)
_HEXLINE = re.compile(r"^\s*0x[0-9a-fA-F]+\s+((?:[0-9a-fA-F]{2}\s+)+)")


def find_tool() -> str | None:
    """The `onerom` program: $TSMEC_ONEROM, then PATH, then ~/.local/bin."""
    for c in (os.environ.get("TSMEC_ONEROM"), shutil.which("onerom"),
              str(Path.home() / ".local" / "bin" / "onerom")):
        if c and Path(c).is_file():
            return c
    return None


def parse_scan(text: str) -> list[dict]:
    """`onerom scan` lines -> [{board, fw, state, serial}], e.g. board "Fire 28 C"."""
    return [{k: m[k].strip() for k in ("board", "fw", "state", "serial")} for m in _SCAN.finditer(text)]


def board_id(board: str) -> str:
    """"Fire 28 C" -> "fire-28-c", the name `onerom program --board` takes."""
    return "-".join(board.lower().split())


class OneRom:
    name = "One ROM"
    has_banks = False
    can_trace = False

    def __init__(self, tool: str | None = None, serial: str = "", run=None):
        self.tool = tool or find_tool()
        if not self.tool:
            raise OneRomError("The onerom tool isn't installed (onerom.org); or set TSMEC_ONEROM to it")
        self.serial = serial
        self._run = run or self._subprocess
        self.version = ""
        self.board = ""
        self.uncommitted = False     # live changes not yet saved to the board's flash
        self._tmp = Path(tempfile.mkdtemp(prefix="onerom-"))

    # ----- the CLI -----
    @staticmethod
    def _subprocess(args: list[str], timeout: float) -> tuple[int, str]:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout or "") + (p.stderr or "")

    def _cli(self, *args: str, timeout: float = 20.0, yes: bool = False) -> str:
        glob = (["--serial", self.serial] if self.serial else []) + (["--yes"] if yes else [])  # before the command
        argv = [self.tool, *glob, *args]
        try:
            code, out = self._run(argv, timeout)
        except subprocess.TimeoutExpired:
            raise OneRomError(f"onerom {args[0]} timed out") from None
        except OSError as e:
            raise OneRomError(f"couldn't run onerom: {e}") from None
        if code != 0:
            raise OneRomError(f"onerom {' '.join(args[:2])} failed: {out.strip()[-300:]}")
        return out

    # ----- Ostrich-compatible calls -----
    def detect(self) -> str:
        found = parse_scan(self._cli("scan"))
        if self.serial:
            found = [f for f in found if f["serial"] == self.serial]
        if not found:
            raise OneRomError("no One ROM found over USB (plugged in? the udev rule installed?)")
        if len(found) > 1:
            raise OneRomError("more than one One ROM is plugged in; unplug the others")
        f = found[0]
        if f["state"].lower() != "running":
            raise OneRomError(f"the One ROM is in {f['state']} mode, not serving the ROM. Program it with the "
                              "USB plugin (Standard deployment), or remove the BOOTSEL (B) jumper")
        self.serial, self.board = f["serial"], f["board"]
        self.version = f"{f['board']} {f['fw']}"
        return self.version

    def close(self) -> None:
        shutil.rmtree(self._tmp, ignore_errors=True)

    @staticmethod
    def _offset(addr: int, n: int) -> int:
        off = addr - ROM_BASE
        if off < 0 or off + n > ROM_SIZE:
            raise ValueError(f"{n} byte(s) at {addr:#06x} are outside the 32K ROM (0x8000-0xFFFF)")
        return off

    def read(self, addr: int, n: int) -> bytes:
        off = self._offset(addr, n)
        out = self._tmp / "peek.bin"
        out.unlink(missing_ok=True)
        text = self._cli("peek", "--address", hex(off), "--length", str(n), "--output", str(out))
        data = out.read_bytes() if out.exists() else b""
        if len(data) != n:                      # no file: read the hex dump it printed instead
            data = bytes(int(b, 16) for line in text.splitlines()
                         if (m := _HEXLINE.match(line)) for b in m[1].split())
        if len(data) != n:
            raise OneRomError(f"read {n} byte(s) at {addr:#06x}, got {len(data)}")
        return data

    def read_rom(self, size: int = ROM_SIZE) -> bytes:
        return self.read(ROM_BASE + ROM_SIZE - size, size)

    def write(self, addr: int, data: bytes, verify: bool = True) -> None:
        off = self._offset(addr, len(data))
        src = self._tmp / "poke.bin"
        src.write_bytes(bytes(data))
        self.uncommitted = True
        self._cli("poke", "--address", hex(off), "--input", str(src))
        if verify and self.read(addr, len(data)) != bytes(data):
            raise OneRomError(f"verify failed at {addr:#06x}")

    def write_rom(self, image: bytes, verify: bool = True) -> None:
        """Make the served image `image` (live, RAM only): only the bytes that differ go over."""
        if len(image) != ROM_SIZE:
            raise ValueError("expected a 32K image")
        src = self._tmp / "image.bin"
        src.write_bytes(bytes(image))
        self.uncommitted = True
        self._cli("poke", "--address", "0", "--input", str(src), "--delta", timeout=120)
        if verify and self.read_rom() != bytes(image):
            raise OneRomError("verify failed after writing the image")

    def commit(self, image: bytes, verify: bool = True) -> None:
        """Save `image` to the board's flash so it survives power-off. The board restarts and stops
        serving for a moment: KEY OFF. Single image, USB plugin kept, turbo boot (no jumper read)."""
        if len(image) != ROM_SIZE:
            raise ValueError("expected a 32K image")
        if not self.board:
            raise OneRomError("connect first (the board type comes from the scan)")
        src = self._tmp / "commit.bin"
        src.write_bytes(bytes(image))
        args = ["program", "--board", board_id(self.board), "--slot", f"file={src},type={CHIP}",
                "--plugin", "usb", "--turbo-boot"]
        self._cli(*args, *(["--verify"] if verify else []), timeout=180, yes=True)
        self.uncommitted = False

    # ----- Ostrich-only features: no banks, no trace -----
    def set_rw_bank(self, n: int) -> None:
        pass                       # one image: reads and writes always go to the served image

    def rw_bank(self) -> int:
        return 0

    def _no_banks(self, *_a, **_k):
        raise OneRomError("a One ROM has no banks: its image is chosen by jumpers at power-up")

    set_emulation_bank = emulation_bank = read_bank = write_bank = copy_bank = _no_banks

    def start_trace(self, *_a, **_k):
        raise OneRomError("a One ROM can't show where the ECU is reading")

    def stop_trace(self) -> None:
        pass
