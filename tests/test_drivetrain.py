"""Drivetrain maths: tire sizes, rpm per mph, gear from a log, true speed, writing the proposed tables."""
import pytest

from tsmec.cal import drivetrain as D
import test_app_smoke

window = test_app_smoke.window      # the GUI fixture


def _dt(**k):
    return D.Drivetrain(**{"ratios": [2.69, 1.55, 1.0], "final": 3.02, "tire": "205/60R15", **k})


def test_tire_diameter():
    assert D.tire_diameter("205/60R15") == pytest.approx(24.69, abs=0.01)
    assert D.tire_diameter("P205/60-15") == pytest.approx(24.69, abs=0.01)
    assert D.tire_diameter("26") == 26
    with pytest.raises(ValueError):
        D.tire_diameter("big")


def test_rpm_per_mph_and_back():
    dt = _dt()
    k3 = 1056 * 3.02 / (3.141592653589793 * D.tire_diameter("205/60R15"))
    assert dt.rpm_per_mph(3) == pytest.approx(k3)
    assert dt.mph_at(1, dt.rpm_at(1, 37)) == pytest.approx(37)
    b = dt.bands()
    assert len(b) == 2 and dt.rpm_per_mph(1) > b[0] > dt.rpm_per_mph(2) > b[1] > dt.rpm_per_mph(3)


def test_gear_from_log_allows_converter_slip():
    dt = _dt()
    assert dt.gear_of(dt.rpm_at(2, 50), 50) == 2
    assert dt.gear_of(dt.rpm_at(1, 20) * 1.05, 20) == 1        # 5% slip still 1st
    assert dt.gear_of(dt.rpm_at(1, 20) * 1.3, 20) is None      # mid-shift / flaring
    assert dt.gear_of(3000, 3) is None                         # too slow to tell
    assert dt.gear_of(900, 40) is None                         # neutral, coasting


def test_true_speed_uses_the_stock_tire():
    dt = _dt(tire="26", stock_tire="24.7")
    rows = D.annotate(dt, [{"RPM": dt.rpm_per_mph(3, ecu_mph=True) * 60, "VEHSPD": 60.0}])
    assert rows[0]["TrueMPH"] == pytest.approx(60 * 26 / 24.7)
    assert rows[0]["Gear"] == 3


def test_check():
    assert D.Drivetrain().check()
    assert "down" in " ".join(_dt(ratios=[1.0, 1.55]).check())
    assert _dt().check() == []


def test_write_to_tune_without_the_firmware_tables(car_mpt):
    from tsmec.cal.parser import CalFile
    cal = CalFile.load(car_mpt)
    assert D.write_to_tune(cal, _dt()) == ([], [D.BAND_TABLE, D.SPEED_TABLE])
    assert not cal.undo_stack


def test_dialog_plots_a_log(window):
    from tsmec.app.drivetrain import DrivetrainDialog
    w, _app = window
    dt = _dt()
    rows = [{"RPM": dt.rpm_at(g, m), "VEHSPD": m} for g, m in ((1, 20), (2, 40), (3, 70))]
    dlg = DrivetrainDialog(w, w.settings, None, rows)
    dlg.ratios.setText("2.69, 1.55, 1.0")
    dlg.final.setValue(3.02)
    dlg.tire.setText("205/60R15")
    assert dlg.table.rowCount() == 3 and [dlg.table.item(i, 3).text() for i in range(3)] == ["1", "1", "1"]
    assert not dlg.write_btn.isEnabled()            # no gear tables in this firmware yet
    from tsmec.app.drivetrain import load
    assert load(w.settings).final == pytest.approx(3.02)
    dlg.close()
