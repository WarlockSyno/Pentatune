"""Feature pages, fault codes, tuning mode and the pump shot calculator, on the car's tune and the v19 ASM."""
import re

import pytest

from tsmec.cal import curves, faults, firmware_features as ff, pumpshot, tuningmode as tm
from tsmec.cal.parser import CalFile
from tsmec.logger.channels import load_channels

from conftest import FIX
ASM = FIX / "T-SMEC_v19.asm"
needs_asm = pytest.mark.skipif(not ASM.exists(), reason="firmware ASM not present")


@pytest.fixture
def cal(car_mpt):
    return CalFile.load(car_mpt)


def _code_lines():
    """ASM lines with their comments stripped (the alky code is all comment)."""
    return [l.split(";")[0] for l in ASM.read_text(encoding="latin-1").splitlines()]


# ---------- feature pages ----------

def test_every_feature_table_is_in_the_car_tune(cal):
    for f in ff.features(cal):
        assert not f.missing, (f.key, f.missing)
        assert f.tables and f.description


@needs_asm
def test_feature_tables_are_used_by_the_firmware(cal):
    code = "\n".join(_code_lines())
    indexed = {"FANTMP2", "FANTMP3", "FANTMP4"}       # read as FANTMP + offset (ASM 1707-1724)
    for f in ff.features(cal):
        for t in f.tables:
            used = re.search(r"\b" + re.escape(t.label) + r"\b", code, re.I) or t.cname in indexed
            assert bool(used) == (f.key != "alky"), (f.key, t.cname)   # alky routines are commented out


@needs_asm
def test_feature_channels_exist(cal):
    names = {c.name for c in load_channels(ASM)}
    for f in ff.features(cal):
        assert set(f.channels) <= names, (f.key, set(f.channels) - names)


def test_bits_come_from_the_firmware_symbols(cal):
    launch = ff.feature(cal, "launch")
    assert launch.bits[0][:3] == ("OPTN2", 2, "Launch Control")      # opt_StageLim, the 'Suppress EMR' bit
    assert launch.bits[0].is_set                                     # 0x8D on the car
    no2 = ff.feature(cal, "nitrous")
    assert [b.index for b in no2.bits] == [2, 3]                     # not MPTune's bits 5 and 6
    assert any("Bit2" in n for n in no2.notes)
    assert ff.bit_symbols(cal, "OPTN2")["opt_WB2NB"][0] == 7


def test_missing_tables_are_reported(cal):
    del cal.by_name["STGBST"], cal.by_name["OPTN2"]
    f = ff.feature(cal, "launch")
    assert "STGBST" in f.missing and "OPTN2" in f.missing and not f.bits


def test_set_bit_is_one_undo_step(cal):
    ff.set_bit(cal, "OPTN1", 2, True)
    assert cal.raw("OPTN1") == 0x14 and len(cal.undo_stack) == 1
    cal.undo()
    assert cal.raw("OPTN1") == 0x10
    with pytest.raises(ValueError):
        ff.set_bit(cal, "MPSHFT", 0, True)


# ---------- wideband to narrowband ----------

def test_nb_curve_switches_near_stoich(cal):
    afr = ff.nb_switch_afr(cal)
    assert 14.4 < afr < 14.9
    assert "WB2AFR" in ff.nb_axis_mismatch(cal)       # the car's AFR2NB x tag wasn't rescaled
    assert len(ff.nb_curve(cal)) == 256


def test_set_nb_switch_afr(cal):
    before = cal.text()
    got = ff.set_nb_switch_afr(cal, 14.2)
    assert abs(got - 14.2) < 0.05
    assert len(cal.undo_stack) == 1
    assert curves.slope_mismatches(cal.by_name["AFR2NB"]) == []
    cal.undo()
    assert cal.text() == before
    with pytest.raises(ValueError):
        ff.set_nb_switch_afr(cal, 19.9)


# ---------- faults ----------

@needs_asm
def test_fault_map_from_the_dash_table():
    fm = {f.index: f for f in faults.fault_map(ASM)}
    assert len(fm) == 49
    assert (fm[7].code, fm[7].description) == (45, "Overboost")       # thrown by the overboost cut
    assert fm[2].code == 53 and fm[36].code == fm[37].code == 14
    assert fm[47].code == 61 and fm[47].source == "chrysler"
    assert fm[1].code == 54 and fm[1].legacy_register == "ErrorBitRegister0"


@needs_asm
def test_decode_newest_first():
    got = faults.decode({"ERS3": 7, "ErrorBitRegisterStored2": 0x24, 0x1E: 0}, ASM)
    assert [f.code for f in got] == [45, 14]
    refs = faults.channels_needed(ASM)
    assert [r.address for r in refs] == list(range(0x1E, 0x26)) and all(r.in_channel_list for r in refs)


@needs_asm
def test_fault_masks(cal):
    by = {(m.table, m.bit): m for m in faults.masks(cal, ASM)}
    assert [f.code for f in by["PIAMSK", 1].faults] == [31]           # purge solenoid
    assert [f.code for f in by["PIBMSK", 6].faults] == [36]           # wastegate solenoid
    assert [f.code for f in by["IPLMSK", 7].faults] == [13]           # MAP stuck
    faults.set_mask(cal, "PIAMSK", 0, True)
    assert by["PIAMSK", 0].is_set is False and cal.raw("PIAMSK") == 0x3B and len(cal.undo_stack) == 1


@needs_asm
def test_fault_mask_list(cal):
    assert faults.masked_faults(cal, ASM) == []
    assert faults.set_fault_masked(cal, 14, True, ASM) == [36, 37]
    faults.set_fault_masked(cal, 45, True, ASM)
    assert [f.code for f in faults.masked_faults(cal, ASM)] == [14, 14, 45]
    faults.set_fault_masked(cal, 14, False, ASM)                       # stays packed
    assert [cal.raw(n) for n in ("FLTMSK", "FLTMSK2", "FLTMSK3")] == [7, 0, 0]
    assert cal.raw("FLTMSKX") == 0 and len(cal.undo_stack) == 3


# ---------- tuning mode ----------

def test_tuning_mode_round_trip(cal, car_mpt):
    before = cal.text()
    tm.enable(cal)
    assert tm.is_enabled(cal) and len(cal.undo_stack) == 1
    assert (cal.raw("MAPLIM"), cal.raw("ARMPIC"), cal.raw("MPROOF")) == (0x00, 0xFF, 0xFF)
    assert tm.saved(cal)["MAPLIM"] == 0x66
    cal.save()
    again = CalFile.load(car_mpt)
    assert tm.is_enabled(again) and again.raw("ARMPIC") == 0xFF and again.raw("MDLCDE") == cal.raw("MDLCDE")
    tm.disable(again)
    assert again.text() == before
    cal.undo()
    assert cal.text() == before and not tm.is_enabled(cal)
    with pytest.raises(ValueError):
        tm.disable(cal)


def test_tuning_mode_line_is_a_plain_comment(synth_lf):
    cal = CalFile.load(synth_lf)
    before = cal.text()
    stock = {s.table: cal.raw(s.table) for s in tm.SETTINGS
             if s.table in cal.by_name and cal.by_name[s.table].data}
    tm.enable(cal)
    assert tm.is_enabled(cal)
    assert tm.saved(cal) == stock                                     # the stock bytes, kept verbatim
    line = next(l for l in cal.lines if tm.TAG_LINE_RE.match(l))
    assert line.startswith(";" + tm.TAG_NEW + " ")                    # the new plain-comment form
    assert tm.TAG_NEW not in cal.header_lines                         # never parsed as an ';mp' tag
    cal.save()
    again = CalFile.load(synth_lf)
    assert tm.is_enabled(again) and tm.saved(again) == stock          # survives the save/reload
    tm.disable(again)
    assert again.text() == before                                     # every byte back, the line gone
    with pytest.raises(ValueError):
        tm.disable(again)


def test_tuning_mode_still_reads_the_legacy_mptuningmode_line(synth_lf):
    cal = CalFile.load(synth_lf)
    before = cal.text()
    stock = {s.table: cal.raw(s.table) for s in tm.SETTINGS
             if s.table in cal.by_name and cal.by_name[s.table].data}
    legacy = ";mptuningmode " + ",".join(f"{k}=0x{v:02X}" for k, v in stock.items())
    cal.replace_lines(tm._insert_at(cal), 0, [legacy])                # hand-written, as an older Pentatune saved it
    assert tm.is_enabled(cal) and tm.saved(cal) == stock              # detected and parsed like before
    cal.save()
    again = CalFile.load(synth_lf)
    assert again.header_lines.get(tm.TAG) is not None                 # the parser registered the legacy ';mp' tag
    tm.disable(again)
    assert again.text() == before                                     # line removed, bytes restored
    assert tm.TAG not in again.header_lines and tm.TAG not in again.header   # stale registration forgotten
    cal.undo()
    assert cal.text() == before and not tm.is_enabled(cal)
    with pytest.raises(ValueError):
        tm.disable(cal)


def test_tuning_mode_writes_outside_mptunes_mp_namespace(synth_lf):
    # MPTune warns "Unknown table definition code" about any ';mp...' code it does not know, so
    # whatever enable() writes must stay out of that vocabulary. Guard this forever.
    cal = CalFile.load(synth_lf)
    tm.enable(cal)
    written = [l for l in cal.lines if tm.TAG_LINE_RE.match(l)]
    assert len(written) == 1
    assert not written[0].startswith(";mp")
    assert not tm.TAG_NEW.startswith("mp")


@needs_asm
def test_adaptive_channels():
    chans = tm.adaptive_channels(ASM, 3.0)
    assert len(chans) == 23
    assert [c.channel.name for c in chans if c.group == "Knock retard"] == ["RT1", "RT2", "RT3", "RT4"]
    assert chans[0].unit == "%"


# ---------- pump shot ----------

def test_pump_shot_by_hand(cal):
    # Car: MAPTRG 9, MAPMAX 34, AESLOP(195) 9; POSTRG 3, THRMAX 35, POSSLP(195) 20 (raw counts).
    r = pumpshot.calc(cal, dmap_psi=29 * 44.1 / 255, dtps_v=0.2, coolant=195, map_psi=5)
    assert (r.map.used_raw, r.map.slope_raw, r.map.raw) == (20, 9, 180)    # (29 - 9) x 9
    assert (r.tps.delta_raw, r.tps.used_raw, r.tps.raw) == (10, 7, 140)    # (10 - 3) x 20
    assert r.us == (180 + 140) * 4 and 0 < r.percent < 100
    assert {"AESLOP", "MAPTRG", "POSSLP", "AETIME"} <= set(r.explain)


def test_pump_shot_trigger_and_cap(cal):
    assert pumpshot.calc(cal, dmap_psi=1.0).map.raw == 0          # below MAPTRG
    big = pumpshot.calc(cal, dmap_psi=20.0, dtps_v=4.0)
    assert big.map.used_raw == 34 and big.tps.used_raw == 35      # capped at MAPMAX / THRMAX
    shots = pumpshot.decay(cal, dmap_psi=5, dtps_v=1)
    assert shots[0] > shots[-1] and all(a >= b for a, b in zip(shots, shots[1:]))
