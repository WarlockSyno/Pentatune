from tsmec.analysis.report import analyze, load_log


def _write(tmp_path, text):
    p = tmp_path / "log.csv"
    p.write_text(text)
    return p


def test_generic_csv_columns_are_matched(tmp_path):
    p = _write(tmp_path, "Time,Engine RPM,MAP,AFR,TPS\n0,3000,30.0,13.5,4.6\n0.1,3100,31.0,11.8,4.6\n")
    _, rows = load_log(p)
    assert rows[0]["RPM"] == 3000 and rows[1]["AFRatio"] == 11.8


def test_lean_under_boost_and_overshoot_are_flagged(tmp_path):
    p = _write(tmp_path, "RPM,MAP,BARO,AFRatio,TPSV,BSTT,RT1\n"
                         "4000,34.7,14.7,13.4,4.8,18,0\n"   # 20 psi, lean-ish, 2 over target
                         "4500,38.7,14.7,11.5,4.8,20,1.5\n"  # 24 psi, 4 over target, knock
                         "900,5.0,14.7,14.7,0.6,0,0\n")
    _, rows = load_log(p)
    rep = analyze(rows)
    assert round(rep.peak_boost) == 24
    assert round(rep.max_overshoot) == 4
    assert rep.knock_max == 1.5
    assert any("leaner" in f for f in rep.findings)
    assert rep.wot_afr_min == 11.5
