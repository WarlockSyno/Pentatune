"""Calibration values the firmware reads only at key-on.

Found by tracing T-SMEC_v19.asm from the reset vector (line 7145) to the main
loop (line 7407): these four are read in that start-up path and nowhere else,
so changing them live on an Ostrich does nothing until the key is cycled.
AMTPSW and CLTIME are loaded into timers every main loop while the engine is
stopped, so an edit takes effect at the next engine start, without a key cycle.

Values read at start-up *and* in the main loop (BAUDLO, BAUDHI, MTHRMX, AISTEP,
TMPTL1, TMPTL2, BAROHI, BAROLO, BARDFT) are live and are not listed.
"""
from __future__ import annotations

KEY_CYCLE = {
    "PRSHOT": ("Key-on prime shot: looked up from coolant once and fired at key-on.", 7360),
    "TTEMPL": ("Sets the coolant window that arms the thermostat check at start-up.", 7355),
    "TTEMPH": ("Sets the coolant window that arms the thermostat check at start-up.", 7357),
    "MININC": ("Added once to the learned closed-throttle TPS at key-on.", 7378),
}

NEXT_START = {
    "AMTPSW": ("Loaded into the adaptive learn delay timer while the engine is stopped.", 3373),
    "CLTIME": ("Loaded into the closed loop delay timer while the engine is stopped.", 3377),
}


def when_read(name: str) -> str | None:
    """'key' (needs a key cycle), 'start' (next engine start) or None (read while running)."""
    return "key" if name in KEY_CYCLE else "start" if name in NEXT_START else None


def note(name: str) -> str:
    if name in KEY_CYCLE:
        why, line = KEY_CYCLE[name]
        return f"Needs a key cycle: the ECU reads this only at key-on (ASM line {line}). {why}"
    if name in NEXT_START:
        why, line = NEXT_START[name]
        return f"Takes effect at the next engine start (ASM line {line}). {why}"
    return ""
