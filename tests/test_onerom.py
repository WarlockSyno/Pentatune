"""One ROM support, against a stand-in for the `onerom` tool (no board needed)."""
from pathlib import Path

import pytest

from conftest import FIX
from tsmec.onerom import OneRom, OneRomError, board_id, parse_scan
import test_app_smoke

window = test_app_smoke.window      # the GUI fixture

SCAN = "One ROM Fire 28 C - Firmware: v0.8.0 State: Running Serial: FC9D67248E8E8023\n"


class FakeTool:
    """Answers scan / peek / poke / program like the CLI manual describes, over a 32K image."""

    def __init__(self, image: bytes, state="Running", file_output=True, restarts=False):
        self.image, self.flash = bytearray(image), bytes(image)
        self.state, self.file_output, self.calls = state, file_output, []
        # restarts=True models the board after `program`: it restarts, reports the freshly programmed firmware
        # (v0.9.0) and answers nothing else until it has been scanned again, so a caller that does not
        # re-detect after a commit cannot read the image back (`DeviceSession.onerom_commit` re-detects).
        self.restarts, self.rescan_needed, self.fw = restarts, False, "v0.8.0"

    def __call__(self, argv, timeout):
        a = argv[1:]
        while a and a[0].startswith("--"):               # global options
            a = a[2:] if a[0] == "--serial" else a[1:]
        self.calls.append(a)
        cmd, opt = a[0], dict(zip(a[1::2], a[2::2]))
        if cmd == "scan":
            self.rescan_needed = False
            return 0, SCAN.replace("Running", self.state).replace("v0.8.0", self.fw)
        if self.rescan_needed and cmd in ("peek", "poke"):
            return 1, "no One ROM found: the board restarted, scan again"
        if cmd == "peek":
            off, n = int(opt["--address"], 16), int(opt["--length"])
            data = bytes(self.image[off:off + n])
            if self.file_output:
                Path(opt["--output"]).write_bytes(data)
                return 0, f"Read {n} byte(s)"
            lines = [f"0x{off + i:04x}  " + " ".join(f"{b:02x}" for b in data[i:i + 16]) + "  |....|"
                     for i in range(0, n, 16)]
            return 0, f"Read {n} byte(s) from live ROM offset {off:#010x}\n" + "\n".join(lines)
        if cmd == "poke":
            off, data = int(opt["--address"], 0), Path(opt["--input"]).read_bytes()
            self.image[off:off + len(data)] = data
            return 0, "ok"
        if cmd == "program":
            spec = dict(kv.split("=") for kv in opt["--slot"].split(","))
            assert spec["type"] == "27256" and opt["--plugin"] == "usb" and opt["--board"] == "fire-28-c"
            self.flash = Path(spec["file"]).read_bytes()
            self.image = bytearray(self.flash)
            if self.restarts:
                self.rescan_needed, self.fw = True, "v0.9.0"
            return 0, "programmed"
        return 1, "unknown command"


def _dev(tool=None):
    tool = tool or FakeTool((FIX / "car_3bar.bin").read_bytes())
    return OneRom("onerom", run=tool), tool


def test_scan_and_board_names():
    assert parse_scan(SCAN) == [{"board": "Fire 28 C", "fw": "v0.8.0", "state": "Running",
                                 "serial": "FC9D67248E8E8023"}]
    assert board_id("Fire 28 C") == "fire-28-c"


def test_detect_refuses_bootloader_mode():
    dev, _ = _dev(FakeTool(b"\0" * 0x8000, state="Stopped"))
    with pytest.raises(OneRomError, match="not serving"):
        dev.detect()


@pytest.mark.parametrize("file_output", [True, False])
@pytest.mark.needs_fixtures("car_3bar.bin")
def test_read_maps_rom_addresses(file_output):
    img = (FIX / "car_3bar.bin").read_bytes()
    dev, _ = _dev(FakeTool(img, file_output=file_output))
    dev.detect()
    assert dev.read(0x8000, 16) == img[:16] and dev.read(0xFFFE, 2) == img[-2:]
    assert dev.read_rom() == img
    with pytest.raises(ValueError):
        dev.read(0x7FFF, 2)


@pytest.mark.needs_fixtures("car_3bar.bin")
def test_live_write_marks_uncommitted_and_commit_saves():
    dev, tool = _dev()
    dev.detect()
    dev.write(0x8100, b"\x12\x34")
    assert tool.image[0x100:0x102] == b"\x12\x34" and dev.uncommitted
    dev.commit(bytes(tool.image))
    assert tool.flash == bytes(tool.image) and not dev.uncommitted


@pytest.mark.needs_fixtures("car_3bar.bin")
def test_no_banks():
    dev, _ = _dev()
    with pytest.raises(OneRomError, match="no banks"):
        dev.set_emulation_bank(1)


def test_live_sync_over_onerom(car_mpt):
    from tsmec.cal.parser import CalFile
    from tsmec.ostrich import LiveSync
    dev, tool = _dev()
    dev.detect()
    cal = CalFile.load(car_mpt)
    live = LiveSync(dev, cal)
    assert live.firmware_ok() and live.layout_mismatches() == []
    t = cal.by_name["MPSHFT"]
    cal.set_raw(t, 0, t.data[0].value - 1)
    assert live.push() >= 1 and live.in_sync()
    assert bytes(tool.image) == bytes(live.image)


def test_gui_connects_and_has_no_panic(window, car_mpt, monkeypatch):
    import tsmec.onerom as O
    w, _app = window
    tool = FakeTool((FIX / "car_3bar.bin").read_bytes())
    monkeypatch.setattr(O, "find_tool", lambda: "onerom")
    monkeypatch.setattr(O.OneRom, "_subprocess", staticmethod(tool))
    w._load(str(car_mpt))
    assert w.onerom_connect()
    assert w.live and "One ROM" in w.ost_label.text()
    w.ostrich_panic("overboost")                     # no bank to switch to: says so, stays connected
    assert w.ostrich_dev is not None and not w.panicked
    t = w.tune.cal.by_name["MPSHFT"]
    w.tune.cal.set_raw(t, 0, t.data[0].value - 1)
    w.ostrich_push(manual=True)
    assert "not saved to its flash" in w.ost_label.text()
    from PySide6.QtWidgets import QMessageBox
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    w.onerom_commit()
    assert tool.flash == bytes(tool.image) and "not saved" not in w.ost_label.text()
