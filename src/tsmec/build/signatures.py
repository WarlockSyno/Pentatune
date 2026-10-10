"""Known byte patterns that tell good builds from known-bad ones."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Signature:
    id: str
    offset: int
    good: bytes
    bad: bytes
    meaning: str


SIGNATURES = [
    Signature("B6", 0x1365, bytes.fromhex("CE8608"), bytes.fromhex("CE0000"),
              "Fan/speed symbol case bug: bad pattern turns the fan on at about 107°F"),
]


def scan(image: bytes) -> list[tuple[Signature, str]]:
    out = []
    for s in SIGNATURES:
        got = image[s.offset:s.offset + len(s.good)]
        out.append((s, "good" if got == s.good else "bad" if got == s.bad else "unknown"))
    return out
