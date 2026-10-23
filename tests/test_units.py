
import pytest

from tsmec.cal import units
from tsmec.cal.model import Axis
from tsmec.cal.parser import CalFile
from tsmec.cal.units import Prefs
from tsmec.logger.channels import load_channels

from conftest import FIX
METRIC = Prefs("C", "kPa", "lambda", "km/h")

# Every axis unit in the car's tune, lower-cased, and what it may classify as.
EXPECTED = {
    "degf": {"temperature"}, "f": {"temperature", None},     # F on ADVCLS's timer axis
    "deg": {"temperature", None}, "degrees": {"temperature", None},
    "psi": {"pressure", "pressure_abs"}, "ratio": {"afr"},
    "mph": {"speed"}, "mph/sec": {"speed_rate"},
}
UNCHANGED = {"count", "pulsewidth", "rpm", "sec", "v", "volts", "x", "y", "factor", "in", "out", "msec",
             "ms/volt", "percent", "retard", "scale", "step", "steps", "temp", "tps", "us/torr", "usec",
             "units/psi", "value", "mask"}


@pytest.fixture(scope="module")
def cal():
    return CalFile.load(FIX / "car_3bar.mpt")


def _axes(cal):
    for t in cal.tables:
        for a in (t.xaxis, t.yaxis):
            if a:
                yield t, a


@pytest.mark.needs_fixtures("car_3bar.mpt")
def test_every_tune_unit_classified(cal):
    seen = set()
    for t, a in _axes(cal):
        u = a.unit.lower()
        seen.add(u)
        q = units.quantity(a.unit, (t, a))
        if u in UNCHANGED or (u == "psi" and t.cname in units.NOT_PRESSURE):
            assert q is None, (t.cname, a)
        else:
            assert u in EXPECTED, f"unknown unit {a.unit!r} on {t.cname}"
            assert q in EXPECTED[u], (t.cname, a, q)
    assert seen <= UNCHANGED | set(EXPECTED)


@pytest.mark.needs_fixtures("car_3bar.mpt")
def test_temperatures_and_spark(cal):
    for t, a in _axes(cal):
        q = units.quantity(a.unit, (t, a))
        if (a.lo, a.hi) == units.TEMP_RANGE and a.unit.lower() in ("deg", "degrees", "degf", "f") \
                and t.cname not in units.NOT_TEMPERATURE:
            assert q == "temperature", t.cname
        if any(w in a.name.lower() for w in ("advance", "retard")):
            assert q is None, t.cname
    by = cal.by_name
    for name in ("CLDMAP", "HOTMAP", "WOTMAP", "GOVNER", "SPKLMT", "RETMAX", "SPKADD", "PTTIME", "NO2RET", "INCSRT"):
        a = by[name].yaxis
        assert units.quantity(a.unit, (by[name], a)) is None
        assert units.to_display(20.0, a.unit, METRIC, (by[name], a)) == (20.0, a.unit)
    # MP Tuner's wrong temperature axes
    assert units.quantity(by["ADVCLS"].xaxis.unit, (by["ADVCLS"], by["ADVCLS"].xaxis)) is None
    assert units.quantity(by["CLDLMT"].yaxis.unit, (by["CLDLMT"], by["CLDLMT"].yaxis)) is None
    assert units.quantity(by["LOTTRG"].xaxis.unit, (by["LOTTRG"], by["LOTTRG"].xaxis)) is None
    # bare "Degrees" with no context is never assumed to be a temperature
    assert units.quantity("Degrees") is None and units.quantity("degF") == "temperature"


@pytest.mark.needs_fixtures("car_3bar.mpt")
@pytest.mark.synth_twin("test_synth_units.py::test_pressure_nature")
def test_pressure_nature(cal):
    by = cal.by_name
    assert units.quantity("psi", (by["MAPTBL"], by["MAPTBL"].xaxis)) == "pressure"
    assert units.quantity("psi", (by["MPSHFT"], by["MPSHFT"].yaxis)) == "pressure"
    assert units.quantity("PSI", (by["MINAMP"], by["MINAMP"].yaxis)) == "pressure_abs"
    assert units.label("psi", METRIC, "MAP") == "kPa abs"
    assert units.label("psi", METRIC, by["MAPTBL"].xaxis) == "kPa"
    assert units.label("psi", Prefs(pressure="bar"), by["MAPTBL"].xaxis) == "bar"
    v, lab = units.to_display(-14.7, "psi", METRIC, by["MAPTBL"].xaxis)
    assert lab == "kPa" and v == pytest.approx(-101.35, abs=0.01)


@pytest.mark.needs_fixtures("T-SMEC_v19.asm")
def test_log_channels():
    ch = {c.name: c for c in load_channels(FIX / "T-SMEC_v19.asm", 3.0)}
    q = {n: units.quantity(c.unit, c) for n, c in ch.items()}
    assert q["COOL"] == "temperature"
    assert q["MAP"] == q["BARO"] == q["AvMAP"] == "pressure_abs"
    assert q["BSTT"] == "pressure"
    assert q["AFRatio"] == "afr" and q["VEHSPD"] == "speed"
    assert q["FINADV"] is None and q["RT1"] is None and q["RPM"] is None and q["TPSV"] is None
    assert units.quantity("", "WBAFR") == "afr"


@pytest.mark.parametrize("unit,ctx,value", [
    ("Degrees", Axis("Coolant Temp", -200, 260, "Degrees"), 195.0),
    ("psi", "MAP", 29.4), ("psi", Axis("MAP", -14.7, 29.4, "psi"), -3.2),
    ("ratio", "AFRatio", 11.5), ("mph", None, 65.0), ("mph/sec", None, 2.5),
    ("rpm", None, 3000.0),
])
@pytest.mark.parametrize("prefs", [Prefs(), METRIC, Prefs("C", "bar", "lambda", "km/h", 9.8)])
def test_round_trip(unit, ctx, value, prefs):
    shown, _ = units.to_display(value, unit, prefs, ctx)
    assert units.from_display(shown, unit, prefs, ctx) == pytest.approx(value)


def test_conversions():
    cool = Axis("Coolant Temp", -200, 260, "Degrees")
    assert units.to_display(212.0, "Degrees", METRIC, cool) == (pytest.approx(100.0), "°C")
    assert units.to_display(212.0, "Degrees", Prefs(), cool) == (212.0, "°F")
    assert units.to_display(14.7, "ratio", METRIC, "AFRatio") == (pytest.approx(1.0), "λ")
    assert units.to_display(9.8, "ratio", Prefs(mixture="lambda", stoich=9.8), "AFRatio")[0] == pytest.approx(1.0)
    assert units.from_display(0.8, "ratio", METRIC, "AFRatio") == pytest.approx(11.76)
    assert units.to_display(60.0, "mph", METRIC) == (pytest.approx(96.56, abs=0.01), "km/h")
    assert units.label("mph/sec", METRIC) == "km/h/s"
    assert units.label("Volts", METRIC, "TPSV") == "Volts"


@pytest.mark.needs_fixtures("car_3bar.mpt")
@pytest.mark.synth_twin("test_synth_units.py::test_step_and_snap")
def test_step_and_snap(cal):
    a = Axis("MAP", -14.7, 29.4, "psi")
    assert units.step(a) == pytest.approx(44.1 / 255)
    s = units.snap(a, 10.0)
    assert abs(s - 10.0) <= units.step(a) / 2 and a.to_eng(a.to_raw(s)) == pytest.approx(s)
    assert units.snap(a, 99.0) == pytest.approx(29.4)
    signed = cal.by_name["WOTMAP"].yaxis
    assert signed.signed
    assert units.step(signed) == pytest.approx(0.5)
    assert units.snap(signed, 12.3) == pytest.approx(12.5)
    assert units.snap(signed, -7.1) == pytest.approx(-7.0)
    word = Axis("Pulsewidth", 0, 65535, "uSec")
    assert units.step(word, 0xFFFF) == pytest.approx(1.0)
    assert units.snap(word, 1234.4, 0xFFFF) == pytest.approx(1234.0)


class FakeSettings(dict):
    def value(self, key, default=None):
        return self.get(key, default)

    def setValue(self, key, value):
        self[key] = value


def test_prefs_settings():
    s = FakeSettings()
    units.save(s, METRIC)
    assert units.load(s) == METRIC
    s["units/stoich"] = "9.8"           # QSettings often hands back strings
    s["units/pressure"] = "furlongs"
    p = units.load(s)
    assert p.stoich == 9.8 and p.pressure == "psi"
    assert units.load(FakeSettings()) == Prefs()
    assert set(units.SYSTEMS) == {"temperature", "pressure", "mixture", "speed"}
