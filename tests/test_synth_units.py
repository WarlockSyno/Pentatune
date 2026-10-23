"""Display units on the synthetic tune (tests/synth.py): pressure nature, step and snap. Runs without the private
fixtures; tests/test_units.py classifies every axis unit of the car's tune and the log channels (ASM) and stays there."""
import pytest
import synth

from tsmec.cal import units
from tsmec.cal.model import Axis
from tsmec.cal.parser import CalFile
from tsmec.cal.units import Prefs

METRIC = Prefs("C", "kPa", "lambda", "km/h")


@pytest.fixture
def cal(tmp_path):
    tables = synth.default_tables() + [
        synth.scalar("MINAMP", 10, "Min_MAP 0 29.4 PSI"),                     # an absolute pressure, by name
        synth.T("SGNCEL", 12, [(1, 0)], yaxis="Advance -64 63.5 deg")]        # type 12: a signed byte, 0.5 per count
    return CalFile.load(synth.write_synth_mpt(tmp_path / "u.mpt", tables=tables))


def test_pressure_nature(cal):
    by = cal.by_name
    assert units.quantity("psi", (by["MAPTBL"], by["MAPTBL"].xaxis)) == "pressure"
    assert units.quantity("psi", (by["MPSHFT"], by["MPSHFT"].yaxis)) == "pressure"
    assert units.quantity("PSI", (by["MINAMP"], by["MINAMP"].yaxis)) == "pressure_abs"
    assert units.label("psi", METRIC, "MAP") == "kPa abs"
    assert units.label("psi", METRIC, by["MAPTBL"].xaxis) == "kPa"
    assert units.label("psi", Prefs(pressure="bar"), by["MAPTBL"].xaxis) == "bar"
    v, lab = units.to_display(-14.7, "psi", METRIC, by["MAPTBL"].xaxis)
    assert lab == "kPa" and v == pytest.approx(-101.35, abs=0.01)          # -14.7 psi * 6.8948


def test_step_and_snap(cal):
    a = Axis("MAP", -14.7, 29.4, "psi")
    assert units.step(a) == pytest.approx(44.1 / 255)
    s = units.snap(a, 10.0)
    assert abs(s - 10.0) <= units.step(a) / 2 and a.to_eng(a.to_raw(s)) == pytest.approx(s)
    assert units.snap(a, 99.0) == pytest.approx(29.4)
    signed = cal.by_name["SGNCEL"].yaxis
    assert signed.signed
    assert units.step(signed) == pytest.approx(0.5)
    assert units.snap(signed, 12.3) == pytest.approx(12.5)
    assert units.snap(signed, -7.1) == pytest.approx(-7.0)
    word = Axis("Pulsewidth", 0, 65535, "uSec")
    assert units.step(word, 0xFFFF) == pytest.approx(1.0)
    assert units.snap(word, 1234.4, 0xFFFF) == pytest.approx(1234.0)
