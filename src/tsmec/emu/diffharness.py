"""Differential execution harness: the equivalence proof for a change that is
claimed to alter nothing.

Every other module in `tsmec.emu` answers "what does the firmware do". This
one answers "did two versions of it do the same thing": it runs an
*original* and a *candidate* firmware image through identical inputs on the
real `hc11mini.CPU` interpreter, one instruction at a time, and reports the
first point the two runs disagree -- the address of the instruction, which
named routine it is in, the interpreter's cycle count, and (when it is a data
difference rather than a control-flow one) the RAM address and the two
values.

Two input sources, both named in the ticket this module closes
(`.scratch/test-harness/issues/06-differential-harness.md`):

- `diff_routine` runs one named routine from a chosen RAM state to
  completion on both images and locksteps them. States come from either
  `seeded_ram_state` (a `random.Random(seed)` fill of the firmware's direct-
  page variable window, 0x00-0x100, so the same seed always rebuilds the
  same inputs) or `capture_scenario_states` (real RAM snapshots taken while
  a `scenarios.Scenario` runs on a real `Chip`, at a handful of evenly
  spaced main-loop arrivals) -- "the same scenarios" the ticket asks for,
  used as a source of realistic inputs rather than as a second, full
  instruction-lockstepped system simulation (see "Scope" below).
- `mutate()` builds the candidate: a private bytearray copy of the
  original's ROM image with one or more bytes patched, wrapped in a
  `MutatedFirmware` that answers `.addr()`/`.image` like `Firmware` does.
  Nothing here ever touches the original `Firmware`, its image, or the
  shared `hc11mini.CPU` class -- every mutation test in this repository runs
  the real interpreter over two independent, ordinary image bytes.

Tolerances
----------
A real, intended difference (a planted comparison change you actually want,
a known-divergent scratch byte, ...) is listed as a `Tolerated(ram_addr,
routine=..., label=...)`. During the lockstep, a RAM byte that differs at a
tolerated address is folded into the candidate (so it cannot retrigger
later in the same run) instead of failing the run, and is recorded on the
report's `tolerated` list so it is visible, not swallowed. Removing the
entry from the list makes the same run fail again at that address --
proof the mechanism does something, not that it always passes
(see test_diffharness.py).

Scope (what this module does NOT do)
-------------------------------------
`diff_routine` locksteps two bare `CPU` instances over one routine call --
no timers, no interrupts, no peripherals. That is deliberate: it is cheap
enough to run per seed and per scenario-captured state, and it is where a
"this changes nothing" firmware edit actually needs proving (routine by
routine, the same unit `firmware.py`'s own routine-level tests already
exercise). A full two-`Chip` instruction-lockstepped drive cycle would also
be possible (nothing here is `Chip`-specific) but is not implemented: the
first divergence it would find is, after the first few instructions, almost
always the same divergence `diff_routine` already finds on that routine's
real inputs, at a fraction of the interpreted-instruction cost. `scenarios.py`
is still used directly, as the source of the realistic RAM states fed to
`diff_routine` via `capture_scenario_states`.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Iterable

from ..platform import TSMEC_V19
from .hc11mini import CPU

_ROM_BASE = TSMEC_V19.need_window("rom").start   # image offset 0 (ticket 03)

RETURN_SENTINEL = 0xBEEF   # same convention as hc11mini.CPU.call()
RAM_LIMIT = _ROM_BASE      # compare RAM only; images may legitimately differ in ROM (the boundary is where the ROM window starts)
DIRECT_PAGE = range(0x00, 0x100)   # where the firmware's own variables live


# ---------------------------------------------------------------- candidates
@dataclass(frozen=True)
class MutatedFirmware:
    """A candidate: `image` is a private copy with `patches` already applied.
    Duck-types enough of `Firmware` (`.image`, `.addr()`) to drop into
    `diff_routine` wherever a `Firmware` would go."""
    image: bytes
    symbols: dict
    patches: tuple = ()        # [(address, new_byte), ...], for the report

    def addr(self, name: str) -> int:
        try:
            return {k.lower(): v for k, v in self.symbols.items()}[name.lower()]
        except KeyError:
            raise KeyError(f"no symbol {name} in the firmware") from None


def mutate(fw, *patches: tuple[int, int]) -> MutatedFirmware:
    """The candidate side of every differential run in this module: `fw`'s
    image with each (address, new_byte) patch applied to a private bytearray
    copy. `fw` itself and its image are never written to."""
    img = bytearray(fw.image)
    for addr, value in patches:
        img[addr - _ROM_BASE] = value & 0xFF
    return MutatedFirmware(bytes(img), dict(fw.symbols), tuple(patches))


# ---------------------------------------------------------------- tolerances
@dataclass(frozen=True)
class Tolerated:
    """One excluded difference. `routine=None` tolerates the RAM address in
    every routine; `label` is free text for the report (why it's expected)."""
    ram_addr: int
    routine: str | None = None
    label: str = ""

    def applies_to(self, routine: str) -> bool:
        return self.routine is None or self.routine == routine


# ---------------------------------------------------------------- report
@dataclass
class Divergence:
    routine: str
    address: int                    # PC of the instruction at the divergence
    cycle: int                      # interpreter cycle count at the divergence
    step: int                       # instruction count since the call began
    ram_addr: int | None            # set for a RAM difference, None for a flow one
    original: int | str             # byte value, or a pc (flow), or "timeout"
    candidate: int | str

    def __str__(self) -> str:
        if self.ram_addr is not None:
            return ("%s: RAM $%04X diverged at $%04X (cycle %d, step %d): "
                    "original=%s candidate=%s" % (self.routine, self.ram_addr,
                    self.address, self.cycle, self.step, self.original, self.candidate))
        return ("%s: control flow diverged at $%04X (cycle %d, step %d): "
                "original pc %s vs candidate pc %s" % (self.routine, self.address,
                self.cycle, self.step, self.original, self.candidate))


@dataclass
class DiffReport:
    routine: str
    label: str                      # identifies the run: a seed, a scenario name, ...
    ok: bool
    divergence: Divergence | None = None
    tolerated: list = field(default_factory=list)   # Tolerated entries actually hit

    def __str__(self) -> str:
        tol = ("; tolerated: " + ", ".join(
            "$%04X%s" % (t.ram_addr, " (%s)" % t.label if t.label else "")
            for t in self.tolerated)) if self.tolerated else ""
        if self.ok:
            return "%s/%s: equal%s" % (self.routine, self.label, tol)
        return "%s/%s: FAIL -- %s%s" % (self.routine, self.label, self.divergence, tol)


# ---------------------------------------------------------------- lockstep
def diff_routine(routine: str, fw_original, fw_candidate, ram_state: dict,
                  *, tolerated: Iterable[Tolerated] = (), max_steps: int = 200_000,
                  label: str | None = None) -> DiffReport:
    """Run `routine` from `ram_state` on a fresh CPU per image, one
    instruction at a time, and return the first divergence (or none). Any
    RAM address at a matching `Tolerated` entry is folded into the candidate
    instead of failing the run, and recorded on the report.
    """
    label = label if label is not None else routine
    tol = [t for t in tolerated if t.applies_to(routine)]
    tol_addrs = {t.ram_addr: t for t in tol}

    cpu_o, cpu_c = CPU(fw_original.image), CPU(fw_candidate.image)
    for cpu, fw in ((cpu_o, fw_original), (cpu_c, fw_candidate)):
        for a, v in ram_state.items():
            cpu.m[a & 0xFFFF] = v & 0xFF
        cpu.sp = 0xFD
        cpu.push8(RETURN_SENTINEL & 0xFF)
        cpu.push8(RETURN_SENTINEL >> 8)
        cpu.pc = fw.addr(routine)

    hit: dict = {}
    step = 0
    while cpu_o.pc != RETURN_SENTINEL or cpu_c.pc != RETURN_SENTINEL:
        if step >= max_steps:
            d = Divergence(routine, cpu_o.pc, cpu_o.cycles, step, None, "timeout", "timeout")
            return DiffReport(routine, label, False, d, list(hit.values()))
        pc_before = cpu_o.pc if cpu_o.pc != RETURN_SENTINEL else cpu_c.pc
        if cpu_o.pc != RETURN_SENTINEL:
            cpu_o.step()
        if cpu_c.pc != RETURN_SENTINEL:
            cpu_c.step()
        step += 1

        if cpu_o.pc != cpu_c.pc:
            d = Divergence(routine, pc_before, min(cpu_o.cycles, cpu_c.cycles), step,
                            None, cpu_o.pc, cpu_c.pc)
            return DiffReport(routine, label, False, d, list(hit.values()))

        if cpu_o.m[:RAM_LIMIT] != cpu_c.m[:RAM_LIMIT]:
            diverged = None
            for a in range(RAM_LIMIT):
                if cpu_o.m[a] != cpu_c.m[a]:
                    t = tol_addrs.get(a)
                    if t is not None:
                        hit[a] = t
                        cpu_c.m[a] = cpu_o.m[a]        # fold it in, keep stepping
                        continue
                    diverged = a
                    break
            if diverged is not None:
                d = Divergence(routine, pc_before, cpu_o.cycles, step,
                                diverged, cpu_o.m[diverged], cpu_c.m[diverged])
                return DiffReport(routine, label, False, d, list(hit.values()))

    return DiffReport(routine, label, True, None, list(hit.values()))


# ---------------------------------------------------------------- state sources
def seeded_ram_state(seed: int, addrs: Iterable[int] = DIRECT_PAGE) -> dict:
    """A random byte per address in `addrs`, deterministic in `seed`: the
    same seed always rebuilds the same state (acceptance criterion 4)."""
    rng = random.Random(seed)
    return {a: rng.randrange(256) for a in addrs}


def capture_scenario_states(sc, fw, *, snapshots: int = 3,
                             window: tuple = (0x00, 0x400)) -> list:
    """Run `sc` from reset on a real `Chip` and return up to `snapshots` full
    copies of the RAM window (0x00-0x400, where the firmware's variables
    live) taken at evenly spaced main-loop arrivals -- real, scenario-induced
    states rather than only random bytes, as the ticket asks for."""
    from .hardware import Chip, HardwareError
    from .scenarios import bring_up, _schedule_ad, _schedule_brake, _schedule_edges

    chip = Chip(fw.image, fw.symbols)
    bring_up(chip, fw)
    _schedule_ad(chip, sc)
    _schedule_brake(chip, sc)
    for t_ms, _label, fn in sc.events:
        chip.at(t_ms * 1000.0, lambda fn=fn: fn(chip))
    _schedule_edges(chip, sc)

    main = fw.addr("MainProgramLoop")
    lo, hi = window
    out = []
    max_loops = int(2 * sc.duration_ms / 10.75) + 30
    expected_loops = max(1, int(sc.duration_ms / 10.75))   # the loops the slot budget allows
    every = max(1, expected_loops // max(1, snapshots))
    loops = 0
    while chip.us < sc.duration_ms * 1000.0 and loops < max_loops and len(out) < snapshots:
        budget = 2_000_000
        try:
            while chip.cpu.pc != main:
                if chip.watch_hits:           # Stop_Routine entered (key_off): done early
                    return out
                chip.run_steps(1)
                budget -= 1
                if budget < 0:
                    return out
            loops += 1
            if loops % every == 0:
                out.append({a: chip.cpu.m[a] for a in range(lo, hi)})
            chip.run_steps(1)    # off `main` so the inner while is live again next pass
        except HardwareError:
            # a scenario can legitimately end the chip outside the normal
            # code region (Stop_Routine's shutdown idle, an escalation the
            # budget gate would also catch): whatever was captured stands.
            return out
    return out


# ---------------------------------------------------------------- orchestration
def diff_many(routines: Iterable[str], fw_original, fw_candidate, states: Iterable[tuple],
              *, tolerated: Iterable[Tolerated] = (), max_steps: int = 200_000) -> list:
    """Run `diff_routine` for every (routine, label, ram_state) combination
    and return every report (not only failures), so a clean run's evidence
    is visible too."""
    return [diff_routine(r, fw_original, fw_candidate, state, tolerated=tolerated,
                         max_steps=max_steps, label=label)
            for r in routines for label, state in states]


def format_report(reports: Iterable[DiffReport]) -> str:
    lines = [str(r) for r in reports]
    failed = [r for r in reports if not r.ok]
    lines.append("")
    lines.append("%d run(s), %d failed" % (len(lines) - 1, len(failed)))
    return "\n".join(lines)
