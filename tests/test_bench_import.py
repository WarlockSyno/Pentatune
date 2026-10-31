"""The importer: reports in, fixtures out, refusals rather than half-imports."""
import json
from pathlib import Path

import pytest

from tsmec import hwcheck
from tsmec.bench import importer, replay
from tsmec.bench import fixtures
from tsmec.bench.capture import read_stream
from tsmec.bench.importer import ReportFormatError
from tsmec.build import checksum
from tsmec.logger.protocol import SimulatedEcu
from tsmec.ostrich import SimulatedOstrich

TABLE = Path(__file__).parent / "bench_fixtures"


def synthetic_rom() -> bytes:
    img = bytearray(b"\xff" * 0x8000)
    img[:0x100] = bytes(range(0x100))
    img[0x7000:0x7003] = b"\x7e\x00\x00"
    img[-2:] = b"\xf0\x00"
    return checksum.fix(bytes(img), checksum.MP_TUNER_FIX)


def logger_report(folder: Path, port_name: str = "/dev/ttyUSB0") -> Path:
    rep = hwcheck.logger_check(SimulatedEcu(bytearray(range(256))), n_rate=5, port_name=port_name)
    return hwcheck.save(rep, folder)


def test_logger_json_and_txt_import_the_same_session(tmp_path):
    p = logger_report(tmp_path)
    assert p.suffix == ".txt" and p.with_suffix(".json").is_file()

    from_json = importer.fixture_from_report(p.with_suffix(".json"))
    from_text = importer.fixture_from_report(p)

    assert [(s["name"], s["ok"], s["detail"], s["hint"]) for s in from_json["steps"]] == \
           [(s["name"], s["ok"], s["detail"], s["hint"]) for s in from_text["steps"]]
    assert from_json["captures"] == from_text["captures"]
    assert from_json["device"] == from_text["device"] == {"port": "/dev/ttyUSB0"}
    assert from_json["provenance"] == "capture"
    assert not from_json["label"].upper().startswith("SYNTHETIC")
    assert [c["format"] for c in from_json["captures"]] == ["ram"]
    assert from_json["captures"][0]["address"] == 0
    assert bytes.fromhex(from_json["captures"][0]["bytes"]) == bytes(range(16))


def test_imported_logger_fixture_replays_the_captured_ram(tmp_path):
    p = logger_report(tmp_path)
    out = importer.import_report(p)
    assert out.is_file() and out.name.endswith(".fixture.json")
    fx = fixtures.load_fixture(out)
    result = replay.replay_fixture(fx)
    assert result["logger"]["reads"] == {a: a for a in range(16)}
    assert fx.source["report"] == p.name
    assert fx.source["importer"] == fixtures.IMPORTER


def test_failed_report_imports_its_failure_but_has_nothing_to_replay(tmp_path):
    class DeadPort:
        baudrate = 0

        def reset_input_buffer(self):
            pass

        def write(self, data):
            return len(data)

        def read(self, n=1):
            return b""

    rep = hwcheck.logger_check(DeadPort(), port_name="/dev/ttyUSB0")
    p = hwcheck.save(rep, tmp_path)
    d = importer.fixture_from_report(p)
    assert [s["ok"] for s in d["steps"]] == [True, False] + [None] * 5
    assert d["steps"][1]["hint"].startswith("key on")
    assert d["captures"] == []
    fx = fixtures.validate(d)
    with pytest.raises(fixtures.FixtureError, match="no captures to replay"):
        replay.replay_fixture(fx)


def test_ostrich_report_keeps_the_rom_beside_it_and_cal_identity(tmp_path):
    img = synthetic_rom()
    rep = hwcheck.ostrich_check(SimulatedOstrich(img), port_name="/dev/ttyUSB0")
    p = hwcheck.save(rep, tmp_path)
    p.with_suffix(".rom.bin").write_bytes(img)

    out = importer.import_report(p)
    fx = fixtures.load_fixture(out)
    assert fx.firmware == "20.09"
    assert fx.device["banks"] == {"edit": 0, "car_runs": 0}
    image = next(c for c in fx.captures if c.format == "image")
    assert image.data == img
    assert image.provenance == "raw"
    small = next(c for c in fx.captures if c.format == "read")
    assert small.address == 0x8000 and small.data == img[:8]
    result = replay.replay_fixture(fx)
    assert result["ostrich"]["bytes"] == 0x8000 and result["ostrich"]["checksum"]
    assert result["ostrich"]["reset_vector"] == 0xF000


def test_redaction_removes_car_and_owner_but_keeps_labelled_calibration_identity(tmp_path):
    vin, plate = "1M8GDM9AXKP042788", "ABC123"
    rep = hwcheck.Report("logger", "/dev/ttyUSB0")
    rep.steps = [
        hwcheck.Step("Open the port", True,
                     f"opened at 7812 baud; VIN: {vin}; plate: {plate}; log in /home/warlock/x", ms=3),
        hwcheck.Step("Read RAM", True,
                     "RAM 00-0F: " + " ".join(f"{a:02x}" for a in range(16)), ms=2),
        hwcheck.Step("Read speed", True, "5 reads in 4 ms", ms=4),
    ]
    rep.extra = {"cal_id": "1234", "part_number": "P4529123", "note": f"owner's VIN {vin}",
                 "bytes_per_second": 1234}
    p = hwcheck.save(rep, tmp_path)
    out = importer.import_report(p)
    text = out.read_text()
    fx = fixtures.load_fixture(out)

    for secret in (vin, plate, "/home/warlock", "owner's VIN"):
        assert secret not in text
    assert "[VIN removed]" in fx.steps[0]["detail"]
    assert "[plate removed]" in fx.steps[0]["detail"]
    assert fx.steps[0]["detail"].endswith("log in ~/x")
    assert fx.identity == {"cal_id": "1234", "part_number": "P4529123"}
    assert fx.extras == {"bytes_per_second": 1234}
    assert fx.source["dropped_fields"] == ["note"]
    assert {r["kind"] for r in fx.redactions} == {"vin", "plate", "path"}
    assert all("count" in r and "value" not in r for r in fx.redactions)


@pytest.mark.parametrize("name,text", [
    ("empty.txt", ""),
    ("header-only.txt", "Pentatune 0.9.0 hardware check: logger on /dev/ttyUSB0\n"),
    ("no-result.txt",
     "Pentatune 0.9.0 hardware check: logger on /dev/ttyUSB0\n"
     "2026-10-19T12:00:00  Linux  Python 3.13.12\n\n"
     "[PASS] Open the port  (1 ms)\n       opened at 7812 baud\n"),
    ("result-disagrees.txt",
     "Pentatune 0.9.0 hardware check: logger on /dev/ttyUSB0\n"
     "2026-10-19T12:00:00  Linux  Python 3.13.12\n\n"
     "[PASS] Open the port  (1 ms)\n\nRESULT: stopped at 'ECU echoes 0x12'\n"),
    ("unknown-kind.txt",
     "Pentatune 0.9.0 hardware check: wideband on COM4\n"
     "2026-10-19T12:00:00  Linux  Python 3.13.12\n\n"
     "[PASS] Open the port  (1 ms)\n\nRESULT: all steps passed\n"),
])
def test_malformed_text_reports_are_refused_and_nothing_is_written(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text)
    with pytest.raises(ReportFormatError):
        importer.import_report(p)
    assert not (tmp_path / "fixtures").exists()


@pytest.mark.parametrize("doc", [
    [],
    {},
    {"kind": "logger", "port": "/dev/ttyUSB0", "started": "2026-01-01T00:00:00", "steps": []},
    {"kind": "wideband", "port": "COM4", "started": "2026-01-01T00:00:00",
     "steps": [{"name": "x", "ok": True}]},
    {"kind": "logger", "port": "/dev/ttyUSB0", "started": "2026-01-01T00:00:00",
     "steps": [{"name": "Open the port"}]},
])
def test_malformed_json_reports_are_refused(tmp_path, doc):
    p = tmp_path / "report.json"
    p.write_text(json.dumps(doc))
    with pytest.raises(ReportFormatError):
        importer.import_report(p)
    assert not (tmp_path / "fixtures").exists()


def test_a_declared_capture_with_bad_bytes_refuses_the_whole_report(tmp_path):
    p = logger_report(tmp_path)
    doc = json.loads(p.with_suffix(".json").read_text())
    doc["captures"] = [{"device": "logger", "name": "ram_00_0f", "format": "ram",
                        "encoding": "hex", "address": 0, "bytes": "not hex"}]
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(doc))
    with pytest.raises(ReportFormatError, match="does not decode"):
        importer.import_report(bad)
    assert not (tmp_path / "fixtures").exists()


def test_wideband_capture_is_attached_with_the_gauge_reading(tmp_path):
    p = logger_report(tmp_path)
    wb = tmp_path / "aem.bin"
    wb.write_bytes(b"14.7\r\n15.0\r\n")
    out = importer.import_report(p, wideband=wb, wideband_kind="aem", wideband_expect=[14.7, 15.0])
    fx = fixtures.load_fixture(out)
    cap = next(c for c in fx.captures if c.device == "wideband")
    assert cap.provenance == "raw" and cap.expect == [14.7, 15.0]
    assert replay.replay_fixture(fx)["wideband"]["afr"] == [14.7, 15.0]


def test_a_capture_file_for_a_device_hwcheck_does_not_cover(tmp_path):
    doc = {"schema": fixtures.CAPTURE_SCHEMA, "kind": "wideband", "label": "bench wideband",
           "provenance": "capture", "created": "2026-10-19T00:00:00", "device": {"port": "COM4"},
           "steps": [], "captures": [
               {"device": "wideband", "name": "aem", "format": "aem", "encoding": "ascii",
                "text": "14.7\r\n", "provenance": "raw"}]}
    p = tmp_path / "wideband.json"
    p.write_text(json.dumps(doc))
    out = importer.import_report(p)
    fx = fixtures.load_fixture(out)
    assert fx.steps == [] and fx.ok is None
    assert replay.replay_fixture(fx)["wideband"]["afr"] == [14.7]


def test_a_whole_reports_folder_imports_in_one_command(tmp_path):
    from tsmec.bench.__main__ import main

    logger_report(tmp_path)
    img = synthetic_rom()
    rep = hwcheck.ostrich_check(SimulatedOstrich(img), port_name="/dev/ttyUSB0")
    ostrich_p = hwcheck.save(rep, tmp_path)
    ostrich_p.with_suffix(".rom.bin").write_bytes(img)
    (tmp_path / "crash-20261019.txt").write_text("not a report")   # must be ignored

    chosen = importer.session_reports(tmp_path)
    assert [p.suffix for p in chosen] == [".json", ".json"]        # json wins over txt
    out = tmp_path / "fixtures"
    assert main(["import", str(tmp_path), "--out", str(out)]) == 0
    written = sorted(p.name for p in out.glob("*.fixture.json"))
    assert len(written) == 2
    kinds = {fixtures.load_fixture(p).kind for p in out.glob("*.fixture.json")}
    assert kinds == {"logger", "ostrich"}
    for p in out.glob("*.fixture.json"):
        replay.replay_fixture(fixtures.load_fixture(p))


def test_read_stream_collects_bytes_and_sends_nothing():
    class FakePort:
        def __init__(self):
            self.chunks = [b"14.7\r", b"\n15.0\r\n"]
            self.reads = 0

        def read(self, n):
            self.reads += 1
            return self.chunks.pop(0) if self.chunks else b""

        def write(self, data):
            raise AssertionError("the wideband capture must not send anything")

    ticks = iter([0.0, 0.01, 0.02, 0.03, 0.9])
    got = read_stream(FakePort(), 0.05, clock=lambda: next(ticks), sleep=lambda s: None)
    assert got == b"14.7\r\n15.0\r\n"


def test_the_synthetic_retry_ladder_replays_through_the_driver():
    """Bench-validation 13's recorded recovery ladder (nak, VV resync, page
    re-select, clean resend — measured on firmware 20.09) replays byte-exact
    through the real driver's retry path."""
    from pathlib import Path

    fx = fixtures.load_fixture(Path(__file__).parent / "bench_fixtures" / "synthetic-ostrich-retry.json")
    result = replay.replay_fixture(fx)["ostrich"]
    assert result["retry"] is True
    assert "retry_ladder" in result["captures"]
