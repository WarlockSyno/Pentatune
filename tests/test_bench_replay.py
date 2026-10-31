"""Replay: recorded bytes through the real parsers, no hardware, regressions fail."""
import json
from pathlib import Path

import pytest

from tsmec.bench import fixtures, replay
from tsmec.bench.replay import ReplayError, ReplayPort
from tsmec.logger import wideband as wb
from tsmec.logger.protocol import SmecLink
from tsmec.ostrich import Ostrich

TABLE = Path(__file__).parent / "bench_fixtures"
ALL = sorted(TABLE.glob("*.json"))


def load(name: str) -> fixtures.Fixture:
    return fixtures.load_fixture(TABLE / name)


def test_the_fixture_set_is_not_empty_and_every_file_loads():
    assert len(ALL) >= 1   # the fixtures dir is gitignored and environment-dependent
    for p in ALL:
        fx = fixtures.load_fixture(p)
        assert fx.provenance == "synthetic"
        assert fx.label.upper().startswith("SYNTHETIC")
        assert all(c.provenance == "synthetic" for c in fx.captures)


def test_logger_transcript_decodes_the_recorded_ram():
    fx = load("synthetic-logger-transcript.json")
    out = replay.replay_fixture(fx)["logger"]
    assert out["reads"] == {a: (a * 3 + 0x10) & 0xFF for a in range(16)}


def test_ostrich_image_goes_through_simulated_ostrich():
    fx = load("synthetic-ostrich-image.json")
    out = replay.replay_fixture(fx)["ostrich"]
    assert out["image"] and out["checksum"] and out["bytes"] == 0x8000
    assert out["reset_vector"] == 0xF000
    assert out["captures"] == ["rom_image", "first_eight"]


def test_wideband_aem_and_innovate_decode_their_recorded_values():
    assert replay.replay_fixture(load("synthetic-wideband-aem.json"))["wideband"]["afr"] == \
        [14.7, 15.02, 14.55]
    assert replay.replay_fixture(load("synthetic-wideband-innovate.json"))["wideband"]["afr"] == \
        [14.7, 15.0]


def test_drb_and_rbcp_captures_replay_through_their_parsers():
    assert replay.replay_fixture(load("synthetic-drb-actuator.json"))["drb"] == {"fan_relay": True}
    assert replay.replay_fixture(load("synthetic-rbcp-frames.json"))["rbcp"] == {"three_frames": 3}


def test_a_logger_transcript_that_lacks_a_read_fails():
    d = json.loads((TABLE / "synthetic-logger-transcript.json").read_text())
    d["captures"][0]["exchanges"] = [e for e in d["captures"][0]["exchanges"] if e[0] != "0f"]
    bad = fixtures.validate(d)
    with pytest.raises(ReplayError, match="holds 15 of the 16 reads"):
        replay.replay_fixture(bad)


def test_the_replay_port_refuses_a_request_the_recording_lacks():
    port = ReplayPort([(b"\x12", b"\x12"), (b"\x00", b"\x2a")])
    port.write(b"\x12")
    assert port.read(1) == b"\x12"
    with pytest.raises(ReplayError, match="does not match the recording"):
        port.write(b"\x13")


def test_aem_parser_regression_is_caught(monkeypatch):
    fx = load("synthetic-wideband-aem.json")
    monkeypatch.setattr(wb.AemParser, "feed", lambda self, data: [15.0, 15.02, 14.55])
    with pytest.raises(ReplayError, match="decoded readings"):
        replay.replay_fixture(fx)


def test_innovate_parser_regression_is_caught(monkeypatch):
    fx = load("synthetic-wideband-innovate.json")
    monkeypatch.setattr(wb.InnovateParser, "feed", lambda self, data: [14.7])
    with pytest.raises(ReplayError, match="decoded readings"):
        replay.replay_fixture(fx)


def test_logger_link_regression_is_caught(monkeypatch):
    fx = load("synthetic-logger-transcript.json")
    original = SmecLink.read

    def wrong(self, address):
        original(self, address)          # consume the recording, then lie about the value
        return 0

    monkeypatch.setattr(SmecLink, "read", wrong)
    with pytest.raises(ReplayError, match="RAM 0x00"):
        replay.replay_fixture(fx)


def test_ostrich_driver_regression_is_caught(monkeypatch):
    fx = load("synthetic-ostrich-image.json")
    monkeypatch.setattr(Ostrich, "read_rom", lambda self, size=None: b"\x00" * 0x8000)
    with pytest.raises(ReplayError, match="read-back differs"):
        replay.replay_fixture(fx)


def test_fixture_rules_refuse_mislabelled_or_unknown_data():
    d = json.loads((TABLE / "synthetic-logger-transcript.json").read_text())
    d["label"] = "logger session"
    with pytest.raises(fixtures.FixtureError, match="SYNTHETIC"):
        fixtures.validate(d)

    d = json.loads((TABLE / "synthetic-logger-transcript.json").read_text())
    d["provenance"] = "capture"
    with pytest.raises(fixtures.FixtureError, match="cannot hold synthetic bytes"):
        fixtures.validate(d)

    d = json.loads((TABLE / "synthetic-logger-transcript.json").read_text())
    d["captures"][0]["surprise"] = 1
    with pytest.raises(fixtures.FixtureError, match="unknown key"):
        fixtures.validate(d)

    d = json.loads((TABLE / "synthetic-ostrich-image.json").read_text())
    d["captures"][0]["bytes"] = "AAAA"
    with pytest.raises(fixtures.FixtureError, match="32768 bytes"):
        fixtures.validate(d)
