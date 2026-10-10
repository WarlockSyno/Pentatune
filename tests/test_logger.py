from tsmec.logger.logfile import LogWriter, read_log


def test_log_round_trip(tmp_path):
    p = tmp_path / "x.csv"
    w = LogWriter(p, ["RPM", "MAP"], bin_sha256="abc")
    w.write(0.0, {"RPM": 900, "MAP": -10.5})
    w.write(0.05, {"RPM": 950})
    w.close()
    header, rows = read_log(p)
    assert header["bin_sha256"] == "abc"
    assert rows[1] == {"t": 0.05, "RPM": 950.0}
