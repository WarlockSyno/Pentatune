"""Named channel presets for the Log tab and `pentatune log --preset` (ticket 09).

The default set stays pinned byte for byte by tests/test_tgtidl_channel.py: adding a
channel to it costs real ECU bandwidth, so presets are additive. The "Idle" preset is
the small set for idle-quality work (target idle speed, TgtIdl, included); "Default"
must be the default list itself, not a fork of it. Missing names are skipped by
pick(), never a crash.
"""
import pytest

from tsmec.logger.channels import DEFAULT_NAMES, PRESETS, Channel, pick, preset_names


# ---------- preset definitions ----------
def test_default_preset_is_the_default_list_unchanged():
    # Identity, not just equality: "Default" must be the default list itself, so a
    # future edit to DEFAULT_NAMES can't silently leave the preset behind.
    assert PRESETS["Default"] is DEFAULT_NAMES


def test_idle_preset_is_the_idle_quality_set():
    assert PRESETS["Idle"] == ["RPM", "TgtIdl", "MAP", "MAPV", "TPSV", "COOL", "BATV",
                               "InjPW", "FINADV", "AFRatio", "O2SensorValue", "O2CNTR",
                               "ERS2", "ERS3"]


def test_preset_names_is_case_insensitive_and_returns_a_copy():
    assert preset_names("idle") == PRESETS["Idle"]
    assert preset_names("IDLE") == PRESETS["Idle"]
    assert preset_names("Idle") is not PRESETS["Idle"]     # a caller can't mutate the preset
    assert preset_names("default") == DEFAULT_NAMES


def test_preset_names_unknown_raises_keyerror():
    with pytest.raises(KeyError):
        preset_names("bogus")


def test_pick_skips_missing_idle_names_without_crashing():
    chans = [Channel("RPM", "EngineRpm_HB", 0x5D, "rpm", 0, 8192, 2),
             Channel("MAP", "MapValue", 0x63, "psi", 0, 29),
             Channel("TgtIdl", "TargetIdleSpeed_HB", 0x57, "rpm", 0, 8192, 2)]
    got = pick(chans, preset_names("idle"))
    assert [c.name for c in got] == ["RPM", "TgtIdl", "MAP"]   # the preset's order, present names only


@pytest.mark.needs_fixtures("T-SMEC_v19.asm")
def test_idle_preset_names_all_exist_in_the_real_channel_table():
    # The preset was written against the channel table: every name must be a real
    # MPScan-tagged channel, or the preset silently shrinks on a real ASM.
    from conftest import FIX, skip_without_fixtures
    skip_without_fixtures("T-SMEC_v19.asm")
    from tsmec.logger.channels import load_channels
    have = {c.name for c in load_channels(FIX / "T-SMEC_v19.asm", 2.0)}
    assert [n for n in preset_names("idle") if n not in have] == []


# ---------- CLI ----------
def test_cli_log_rejects_an_unknown_preset_as_a_usage_error():
    from tsmec import cli
    assert cli.main(["log", "x.asm", "COM3", "out.csv", "--preset", "bogus"]) == 2


# ---------- Channels dialog ----------
@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_channel_picker_offers_the_named_presets(qapp):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QComboBox
    from tsmec.app.dialogs import ChannelPicker

    def ch(name):
        return Channel(name, f"Sym_{name}", 0x40, "unit", 0.0, 255.0)
    names = ["RPM", "TgtIdl", "MAP", "AFRatio"]
    picker = ChannelPicker(None, [ch(n) for n in names], [])
    assert isinstance(picker.preset, QComboBox)
    assert [picker.preset.itemText(i) for i in range(picker.preset.count())] == list(PRESETS)

    picker.preset.setCurrentIndex(1)
    picker.preset.activated.emit(1)                    # the Idle preset
    assert sorted(picker.chosen()) == sorted(names)    # every present Idle channel, TgtIdl included

    picker.preset.setCurrentIndex(0)
    picker.preset.activated.emit(0)                    # the Default preset
    assert sorted(picker.chosen()) == sorted(["RPM", "MAP", "AFRatio"])   # TgtIdl is not a default


# ---------- Log tab ModelAFR column ----------
def test_logtab_shows_model_afr_only_with_a_tune_open(qapp, synth_lf):
    pytest.importorskip("PySide6")
    from tsmec.app.logtab import LogTab
    from tsmec.cal import fuel
    from tsmec.cal.parser import CalFile
    cal = CalFile.load(synth_lf)
    tab = LogTab(lambda: "")
    tab._set_names(["RPM", "MAP", "TPSV", "AFRatio"])
    vals = {"RPM": 3000.0, "MAP": 20.0, "TPSV": 4.6, "AFRatio": 12.0}

    # no tune open: no ModelAFR value and no row
    assert "ModelAFR" not in tab._derived(vals)
    assert tab._model_row is None

    tab.set_cal(cal)
    assert tab._model_row is not None
    label = tab.values.item(tab._model_row, 0).text()
    assert label.startswith("ModelAFR") and "not measured" in label.lower()
    d = tab._derived(vals)
    assert d["ModelAFR"] == pytest.approx(fuel.model_afr(cal, vals["MAP"], vals["TPSV"]))
    tab._show_values(vals)
    assert tab.values.item(tab._model_row, 1).text() != ""

    # closing the tune takes the row away again
    tab.set_cal(None)
    assert tab._model_row is None


def test_logtab_model_afr_survives_a_calibration_without_the_fuel_header(qapp, synth_lf):
    pytest.importorskip("PySide6")
    from tsmec.app.logtab import LogTab
    from tsmec.cal.parser import CalFile
    cal = CalFile.load(synth_lf)
    tab = LogTab(lambda: "")
    tab._set_names(["RPM", "MAP", "TPSV"])
    tab.set_cal(cal)
    # no TPSV in the sample: the throttle mode is unknown, so no value — and no crash
    assert "ModelAFR" not in tab._derived({"RPM": 800.0, "MAP": 3.0})
