"""68HC11 emulation.

Today: `hc11mini.CPU`, a subroutine-level interpreter (no interrupts, no timer).
Next: the full-system emulator from T-SMEC_EMULATOR_PROJECT.md, behind the
`Emulator` interface below so the app doesn't change when it lands.
"""
from __future__ import annotations

from pathlib import Path

from .hc11mini import CPU, load_symbols


class Emulator:
    """Thin facade over the interpreter. Grows into the full-system emulator."""

    def __init__(self, image: bytes, listing: str | Path | None = None):
        self.cpu = CPU(image)
        self.symbols = load_symbols(str(listing)) if listing else {}

    def ram(self, name: str) -> int:
        return self.cpu.m[self.symbols[name]]

    def set_ram(self, name: str, value: int) -> None:
        self.cpu.m[self.symbols[name]] = value & 0xFF

    def call(self, routine: str, max_steps: int = 200_000) -> None:
        """Run one subroutine to its rts. Raises on opcodes the core lacks."""
        self.cpu.call(self.symbols[routine], max_steps)

    def run_scenario(self, script) -> None:  # pragma: no cover - placeholder
        raise NotImplementedError("Full-system scenarios need timer, interrupts and PIA models (emulator plan items 2-11)")
