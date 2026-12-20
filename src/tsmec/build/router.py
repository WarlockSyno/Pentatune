"""Output router (module system step 2): a table in the ROM decides which logical output drives
which driver pin, instead of each feature owning a fixed pin.

The firmware already funnels the switched outputs through two places in
`DRB_UpdatePIA1AndCheckOuputs_MM`:

* PIA1 port A (cruise vent, CEL, ASD, fan, A/C, PTU, purge, cruise vacuum) is copied from the RAM
  byte `PIA1_A_Buffer` once a loop;
* PIA1 port B's switched pins (EGR solenoid, baro solenoid, emissions lamp) are built from the flag
  byte `BitFlags_2d`, and its driver check compares the pins with that byte.

`router_patch` replaces those three loads with calls to `OutputRouterA` / `OutputRouterB`. Each
returns the byte to write: the stock byte, with up to four pins per port moved by OUTMAP:

    OUTMAP (at 0x8F00, in free ROM after the calibration)
      +0      flags: bit 0 routes outputs; 0 = stock behaviour (a few extra instructions per loop)
      +1..+8  port A moves: 4 x (pin, source)
      +9..+16 port B moves: 4 x (pin, source)
    pin:    0-7, or 0xFF = slot unused (moves are packed: the first unused slot ends the list)
    source: bits 0-3 function (0-7 = PIA1_A_Buffer bit n, 8-15 = BitFlags_2d bit n-8)
            bit 6 invert, bit 7 pin always off

A move replaces that pin's value with the source's; pins without a move keep their own function,
so the empty table is the stock firmware (tests/test_router.py checks that on the interpreter).
Pins whose function also has its own read-back check (the cruise solenoids, inside the cruise
code) or special driver handling (A/C, pin 3) must only be moved when that feature is built out;
`ROUTABLE` lists the safe ones.
"""
from __future__ import annotations

import re

from ..platform import TSMEC_V19

# The OUTMAP slot the router patch reserves with its own `.org`; the address is profile
# data (the `outmap` window) since ticket 03, so a later platform can route elsewhere.
OUTMAP = TSMEC_V19.need_window("outmap").start
SIZE = 17
SLOTS = 4
FLAG_ON = 0x01
OFF, INVERT, EMPTY = 0x80, 0x40, 0xFF

PORT_A = ["Cruise vacuum", "Purge solenoid", "Part throttle unlock", "A/C clutch relay", "Fan relay",
          "ASD relay", "Check engine light", "Cruise vent"]
PORT_B = {7: "EGR solenoid", 5: "Baro read solenoid", 4: "Emissions reminder lamp"}
SOURCES = {**{n: f"{PORT_A[n]} (PIA1_A_Buffer bit {n})" for n in range(8)},
           8 + 7: "EGR (BitFlags_2d bit 7)", 8 + 5: "Baro read (BitFlags_2d bit 5)",
           8 + 4: "Emissions lamp (BitFlags_2d bit 4)"}
# driver pins that may take another function: (port, pin) -> needs this feature built out first
ROUTABLE = {("A", 0): "cruise", ("A", 7): "cruise", ("A", 1): None, ("A", 2): None, ("A", 4): None,
            ("B", 7): None, ("B", 4): None}


def identity() -> bytes:
    """OUTMAP with no moves and routing off: the stock firmware's behaviour."""
    return bytes([0]) + bytes([EMPTY, 0] * SLOTS * 2)


def outmap(moves_a: dict[int, int] | None = None, moves_b: dict[int, int] | None = None,
           on: bool = True) -> bytes:
    """Build OUTMAP from {pin: source} per port."""
    out = bytearray(identity())
    out[0] = FLAG_ON if on else 0
    for base, moves in ((1, moves_a or {}), (1 + 2 * SLOTS, moves_b or {})):
        if len(moves) > SLOTS:
            raise ValueError(f"at most {SLOTS} moved pins per port")
        for i, (pin, src) in enumerate(sorted(moves.items())):
            if not 0 <= pin <= 7:
                raise ValueError(f"pin {pin} is not 0-7")
            out[base + 2 * i:base + 2 * i + 2] = bytes([pin, src & 0xFF])
    return bytes(out)


def route_byte(slots: bytes, stock: int, buf_a: int, flags_2d: int) -> int:
    """What the router writes for one port (Python model of OutputRouterA/B): `slots` is that port's
    8 OUTMAP bytes, `stock` the byte the stock firmware would write."""
    out = stock
    for i in range(0, len(slots), 2):
        pin, e = slots[i], slots[i + 1]
        if pin & 0x80:
            break                      # moves are packed; the first empty slot ends the list
        pin &= 7
        out &= ~(1 << pin) & 0xFF
        if e & OFF:
            continue
        src = buf_a if e & 0x08 == 0 else flags_2d
        if bool(src >> (e & 0x07) & 1) ^ bool(e & INVERT):
            out |= 1 << pin
    return out


def routines() -> str:
    return f"""
; ----- output router (tsmec router patch): OUTMAP moves functions between driver pins -----
OUTMAP_Flags == 0x{OUTMAP:04x}
OUTMAP_A == 0x{OUTMAP + 1:04x}
OUTMAP_B == 0x{OUTMAP + 1 + 2 * SLOTS:04x}
; A = port A byte to write. Keeps B, X and Y.
OutputRouterA:
	ldaa OUTMAP_Flags
	bita #0x{FLAG_ON:02x}
	bne  RtAOn
	ldaa PIA1_A_Buffer
	rts
RtAOn:	pshy
	ldy  #OUTMAP_A
	ldaa PIA1_A_Buffer
	bra  RouteMoves
; A = port B flag byte (stock: BitFlags_2d). Keeps B, X and Y.
OutputRouterB:
	ldaa OUTMAP_Flags
	bita #0x{FLAG_ON:02x}
	bne  RtBOn
	ldaa BitFlags_2d
	rts
RtBOn:	pshy
	ldy  #OUTMAP_B
	ldaa BitFlags_2d
; Y = this port's slots, A = stock byte, caller's Y pushed. Stack frame (tsx): +0 slots left,
; +1 byte being built.
RouteMoves:
	pshx
	pshb
	psha
	ldaa #{SLOTS}
	psha
RmLoop:	ldab 0,y
	bmi  RmDone
	andb #0x07
	ldx  #RouterMasks
	abx
	ldaa 0,x
	coma
	tsx
	anda 1,x
	staa 1,x
	ldab 1,y
	bmi  RmNext
	pshb
	andb #0x07
	ldx  #RouterMasks
	abx
	ldaa 0,x
	pulb
	bitb #0x08
	bne  RmFromB
	anda PIA1_A_Buffer
	bra  RmGot
RmFromB:	anda BitFlags_2d
RmGot:	beq  RmLow
	ldaa #0xff
RmLow:	bitb #0x{INVERT:02x}
	beq  RmSet
	coma
RmSet:	ldab 0,y
	andb #0x07
	ldx  #RouterMasks
	abx
	anda 0,x
	tsx
	oraa 1,x
	staa 1,x
RmNext:	iny
	iny
	tsx
	dec  0,x
	bne  RmLoop
RmDone:	pula
	pula
	pulb
	pulx
	puly
	rts
RouterMasks:
	.db 0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80
"""


def segment(outmap: bytes | None = None) -> str:
    data = identity() if outmap is None else bytes(outmap)
    if len(data) != SIZE:
        raise ValueError("OUTMAP is 17 bytes: flags, 4 port A moves, 4 port B moves")
    return (f"\t.org 0x{OUTMAP:04x}\nOUTMAP_Segment:\n\t.db " + ", ".join(f"0x{b:02x}" for b in data[:9])
            + "\n\t.db " + ", ".join(f"0x{b:02x}" for b in data[9:]) + "\n")


class PatchError(ValueError):
    pass


def _sub(lines: list[str], pattern: str, repl, what: str, start: int = 0) -> int:
    rx = re.compile(pattern)
    for i in range(start, len(lines)):
        if rx.match(lines[i].split(";")[0]):
            lines[i:i + 1] = repl(lines[i]) if callable(repl) else repl
            return i
    raise PatchError(f"hook not found: {what}")


def router_patch(asm_text: str, outmap: bytes | None = None) -> str:
    """The v19 ASM with the output router added. With the default OUTMAP (routing off) the firmware
    behaves as stock; the suite turns routing on by editing OUTMAP in the tune."""
    if "OutputRouterA" in asm_text:
        raise PatchError("this ASM already has the output router")
    L = asm_text.splitlines()
    i = _sub(L, r"^UPDATE_PIA1_A_PDR_DDR_REGISTER:\s*$", lambda l: [l], "port A update label")
    _sub(L, r"^\s+ldaa\s+PIA1_A_Buffer\s*$", ["\tjsr  OutputRouterA\t; router: port A byte"], "port A load", i)
    j = _sub(L, r"^L1314:\s*ldaa\s+BitFlags_2d\s*$", ["L1314:\tjsr  OutputRouterB\t; router: port B pins"],
             "port B load")
    k = _sub(L, r"^\s+ldx\s+#PIA1AManipulation_Table\s*$",
             lambda l: ["\tjsr  OutputRouterB\t; router: port B pins for the driver check", "\tpsha", l],
             "port B check table", j)
    _sub(L, r"^\s+ldab\s+BitFlags_2d\s*$", ["\tpulb\t\t; router: port B pins (pushed above)"], "port B check load", k)
    # routines go at the end of the main code (free ROM from ~0xD4EA); OUTMAP sits in its own .org
    _sub(L, r"^\s+\.org\s+0HFEA0\s*$", lambda l: [routines(), segment(outmap), l],
               "end of code (.org 0HFEA0)")
    return "\n".join(L) + "\n"
