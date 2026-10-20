"""Regenerate the synthetic bench fixtures in this folder.

Run from the repository root:

    PYTHONPATH=src python tests/bench_fixtures/make_fixtures.py

Everything written here is invented: no car, no ECU, no gauge. The files exist so the
replay tests exercise the real parsers on a machine with no hardware. Labels say
SYNTHETIC and provenance is "synthetic" so nothing can be mistaken for a bench capture.

The Ostrich image is a pattern plus a reset vector with a valid checksum, not a tune.
The RBCP frame values are computed from the same `Channel.to_eng` the logger uses, so
the fixture tests the framing, not a guessed scale.
"""
from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

from tsmec.bench import fixtures
from tsmec.build import checksum
from tsmec.logger.channels import Channel
from tsmec.logger import rbcp

HERE = Path(__file__).parent
WHEN = "2026-10-19T00:00:00"


def _write(d: dict, name: str) -> None:
    fixtures.validate(d, HERE / name)
    (HERE / name).write_text(json.dumps(d, indent=2) + "\n", encoding="utf-8")
    print("wrote", name)


def _step(name: str, detail: str = "", ok=True, ms=1.0) -> dict:
    return {"name": name, "ok": ok, "detail": detail, "hint": "", "ms": ms}


def _base(kind: str, label: str, steps: list[dict], captures: list[dict],
          firmware: str | None = None, banks: dict | None = None) -> dict:
    device = {"port": "simulated"}
    if firmware:
        device["firmware"] = firmware
    if banks:
        device["banks"] = banks
    return {"schema": fixtures.SCHEMA, "kind": kind, "label": label, "provenance": "synthetic",
            "created": WHEN, "device": device, "steps": steps, "captures": captures,
            "source": {"report": "make_fixtures.py", "format": "generated",
                       "importer": fixtures.IMPORTER, "dropped_fields": []},
            "notes": "Synthetic. Authored to exercise the parsers without hardware; not a "
                     "recording from a car."}


def logger_fixture() -> None:
    ram = {a: (a * 3 + 0x10) & 0xFF for a in range(0x10)}
    exchanges = [["12", "12"], ["f2", "f2"]]
    exchanges += [[f"{a:02x}", f"{ram[a]:02x}"] for a in sorted(ram)]
    exchanges += [["fe", "00"]]
    steps = [_step("Open the port", "opened at 7812 baud"),
             _step("ECU echoes 0x12 at 7812 baud", "ECU echoed 0x12"),
             _step("ECU confirms hi-speed mode (0xF2 at 62500)", "0xF2 confirmed at 62500 baud"),
             _step("Read RAM", "RAM 00-0F: " + " ".join(f"{ram[a]:02x}" for a in sorted(ram))),
             _step("Key-on values look sane", "no ASM set, so no channel addresses"),
             _step("Read speed", "20 reads in 4 ms", ms=4.0),
             _step("Leave hi-speed mode", "sent 0xFE")]
    cap = {"device": "logger", "name": "ram_00_0f", "format": "transcript", "encoding": "transcript",
           "provenance": "synthetic", "exchanges": exchanges, "reads": sorted(ram),
           "note": "Request and response bytes for a full hi-speed session over RAM 0x00-0x0F"}
    _write(_base("logger", "SYNTHETIC logger session, RAM 0x00-0x0F", steps, [cap]), "synthetic-logger-transcript.json")


def ostrich_fixture() -> None:
    img = bytearray(b"\xff" * 0x8000)
    img[:0x400] = bytes((i * 7 + 0x11) & 0xFF for i in range(0x400))
    img[0x400:0x600] = bytes(i & 0xFF for i in range(0x200))
    img[0x7000:0x7003] = b"\x7e\x00\x00"          # jmp, at 0xF000
    img[-2:] = b"\xf0\x00"                        # reset vector 0xF000
    img = bytearray(checksum.fix(bytes(img), checksum.MP_TUNER_FIX))
    assert checksum.is_valid(img) and checksum.reset_ok(img)
    steps = [_step("Open the port", "port open at 921600 baud"),
             _step("Ostrich answers its version", "Ostrich 20.09"),
             _step("Reads agree", "0x8000: " + img[:8].hex(" ") + " ... (two reads agree)"),
             _step("Harmless write and read-back", "wrote 16 bytes back unchanged at 0xFF00"),
             _step("Banks", "edits go to bank 0; the car runs bank 0"),
             _step("ROM checksum and reset vector", f"32K read; checksum OK, reset vector "
                                                    f"{checksum.reset_vector(bytes(img)):#06x}"),
             _step("Compare with the open tune", "no tune open to compare with")]
    caps = [{"device": "ostrich", "name": "rom_image", "format": "image", "encoding": "base64",
             "provenance": "synthetic", "bytes": base64.b64encode(bytes(img)).decode("ascii"),
             "note": "pattern image with a valid checksum, not a tune"},
            {"device": "ostrich", "name": "first_eight", "format": "read", "encoding": "hex",
             "provenance": "synthetic", "address": "0x8000", "bytes": img[:8].hex(" "),
             "note": "the bytes the check prints for 0x8000"}]
    d = _base("ostrich", "SYNTHETIC Ostrich session, pattern ROM", steps, caps,
              firmware="20.09", banks={"edit": 0, "car_runs": 0})
    _write(d, "synthetic-ostrich-image.json")


def wideband_fixtures() -> None:
    aem = b"14.7\r\n15.02\r\n14.55\r\n"
    steps = [_step("Open the wideband port", "opened at 9600 baud"),
             _step("Bytes arrive and decode", "14.7, 15.02, 14.55 AFR")]
    caps = [{"device": "wideband", "name": "aem_lines", "format": "aem", "encoding": "ascii",
             "provenance": "synthetic", "text": aem.decode("ascii"), "expect": [14.7, 15.02, 14.55],
             "chunk_size": 5, "note": "lines split across reads, as the serial port delivers them"}]
    _write(_base("wideband", "SYNTHETIC AEM wideband stream", steps, caps),
           "synthetic-wideband-aem.json")

    def mts(afr: float) -> bytes:
        lam = 500                            # (lam + 500) / 1000 = lambda 1.0
        af = int(round(afr * 10))            # AFR = 1.0 * af / 10
        w0 = ((af & 0x80) << 1) | (af & 0x7F)
        w1 = ((lam >> 7) & 0x7F) << 8 | (lam & 0x7F)
        return bytes([0xB2, 0x82, w0 >> 8, w0 & 0xFF, w1 >> 8, w1 & 0xFF])

    packets = mts(14.7) + mts(15.0)
    caps = [{"device": "wideband", "name": "innovate_packets", "format": "innovate",
             "encoding": "hex", "provenance": "synthetic", "bytes": packets.hex(" "),
             "expect": [14.7, 15.0], "note": "two MTS lambda packets, AFR multiplier 147"}]
    _write(_base("wideband", "SYNTHETIC Innovate MTS packets", [_step("Decode two MTS packets")], caps),
           "synthetic-wideband-innovate.json")


def drb_fixture() -> None:
    ex = [["13", "13"], ["08", "0808"]]       # 0x13, sub 0x08; echo, then the running answer
    steps = [_step("Stop the logger", "link closed, ECU back at 7812 baud"),
             _step("Key on, engine off", "ECU accepted the sub-test"),
             _step("Radiator fan relay", "0x08 ran, fan relay clicked")]
    cap = {"device": "drb", "name": "fan_relay", "format": "transcript", "encoding": "transcript",
           "provenance": "synthetic", "exchanges": ex, "actuator": 8, "expect_taken": True,
           "note": "DRB 0x13 sub 0x08 at 7812 baud, engine stopped"}
    _write(_base("drb", "SYNTHETIC DRB actuator session, fan relay", steps, [cap]), "synthetic-drb-actuator.json")


def rbcp_fixture() -> None:
    chans = [Channel("RPM", "EngineRpm", 0x5D, "rpm", 0.0, 8192.0, size=2),
             Channel("MAP", "MapValue", 0x40, "psi", 0.0, 30.0)]
    layout = rbcp.Layout(chans, every=2, seq_addr=0x80, lid=7)
    rows = [(0, 3000, 10.0), (2, 3500, 12.0), (4, 4000, 14.0)]

    def raw(ch: Channel, value: float) -> int:
        return int(round((value - ch.lo) / (ch.hi - ch.lo) * ch.raw_max))

    stream, expect = bytearray(), []
    for seq, rpm, psi in rows:
        body = bytes([seq, layout.lid, raw(chans[0], rpm) >> 8, raw(chans[0], rpm) & 0xFF,
                      raw(chans[1], psi)])
        frame = bytes([0xA5, 0x5A]) + body
        stream += frame + bytes([(-sum(frame)) & 0xFF])
        expect.append({"RPM": round(chans[0].to_eng(raw(chans[0], rpm)), 6),
                       "MAP": round(chans[1].to_eng(raw(chans[1], psi)), 6)})
    cap = {"device": "rbcp", "name": "three_frames", "format": "frames", "encoding": "hex",
           "provenance": "synthetic", "bytes": bytes(stream).hex(" "),
           "layout": json.loads(layout.to_json()), "expect": expect,
           "note": "A5 5A frames on pipe 0, layout id 7, every 2nd main loop"}
    _write(_base("rbcp", "SYNTHETIC One ROM RBCP frames", [_step("Decode three frames")], [cap]),
           "synthetic-rbcp-frames.json")


if __name__ == "__main__":
    logger_fixture()
    ostrich_fixture()
    wideband_fixtures()
    drb_fixture()
    rbcp_fixture()
    print("done", file=sys.stderr)
