"""CLI usage mistakes (windows-smoke-2026-12 #01-#03): one stderr line and exit 2, never a traceback; output that a
legacy Windows code page cannot encode is replaced, not fatal.  Synthetic tune only, so no private fixtures needed."""
import io
import subprocess
import sys

import pytest


def _run(capsys, argv):
    from tsmec.cli import main
    rc = main([str(a) for a in argv])
    cap = capsys.readouterr()
    return rc, cap.out, cap.err


def _one_line_error(rc, err):
    assert rc == 2 and "Traceback" not in err
    errs = [l for l in err.splitlines() if not l.startswith("WARNING  ")]
    # one error line; the undeclared-ECU notice (ticket 05) may ride along above it
    assert len(errs) == 1 and errs[0].startswith("pentatune: error: ")


def test_show_with_an_unknown_table_is_one_line_and_exit_two(synth_lf, capsys):
    rc, out, err = _run(capsys, ["show", synth_lf, "NOSUCH"])
    _one_line_error(rc, err)
    assert "NOSUCH" in err and out == ""


def test_show_offers_close_matches(synth_lf, capsys):
    from tsmec.cal.parser import CalFile
    real = CalFile.load(synth_lf).tables[0].cname
    rc, out, err = _run(capsys, ["show", synth_lf, real[:-1] + "Q"])
    _one_line_error(rc, err)
    assert "did you mean" in err and real in err


def test_show_fails_before_printing_when_any_name_is_bad(synth_lf, capsys):
    from tsmec.cal.parser import CalFile
    real = CalFile.load(synth_lf).tables[0].cname
    rc, out, err = _run(capsys, ["show", synth_lf, real, "NOSUCH"])
    _one_line_error(rc, err)
    assert out == ""


def test_set_with_an_unknown_table_is_the_same_error(synth_lf, capsys):
    rc, out, err = _run(capsys, ["set", synth_lf, "NOSUCH", "1"])
    _one_line_error(rc, err)


def test_feature_with_an_unknown_key_lists_the_known_ones(synth_lf, capsys):
    rc, out, err = _run(capsys, ["feature", synth_lf, "zzz"])
    _one_line_error(rc, err)
    assert "launch" in err


def test_bin_on_a_file_that_is_not_a_32k_image_is_exit_two(synth_lf, capsys):
    rc, out, err = _run(capsys, ["bin", synth_lf])
    _one_line_error(rc, err)
    assert "32768" in err and out == ""


@pytest.mark.parametrize("size", [0, 1, 0x7FFF, 0x8001])
def test_bin_size_off_by_anything_is_rejected(size, tmp_path, capsys):
    p = tmp_path / "x.bin"
    p.write_bytes(bytes(size))
    rc, out, err = _run(capsys, ["bin", p])
    _one_line_error(rc, err)


def test_bin_on_a_real_size_image_still_runs(tmp_path, capsys):
    p = tmp_path / "x.bin"
    p.write_bytes(bytes(0x8000))
    rc, out, err = _run(capsys, ["bin", p])
    assert rc == 0 and out.startswith("checksum:")


def test_injectors_with_a_bad_size_names_the_size_not_the_cal(synth_lf, capsys):
    rc, out, err = _run(capsys, ["injectors", synth_lf, "0"])
    assert rc == 2 and "greater than 0" in err and "no injector size" not in err


@pytest.mark.parametrize("cmd", [["check"], ["bin"], ["show"], ["feature"], ["info"], ["faults"], ["diff"]])
def test_every_file_command_survives_a_wrong_type_file(cmd, tmp_path, capsys):
    """Sweep: a text file that is neither a tune nor a BIN may fail, but never with a traceback or an unhandled
    exception out of main()."""
    junk = tmp_path / "junk.txt"
    junk.write_text("not a calibration\n")
    argv = cmd + [junk] + ([junk] if cmd == ["diff"] or cmd == ["faults"] else [])
    from tsmec.cli import main
    try:
        rc = main([str(a) for a in argv])
    except SystemExit as e:                                  # argparse usage errors exit 2 by themselves
        rc = e.code
    assert rc in (0, 1, 2)
    assert "Traceback" not in capsys.readouterr().err


# ---------- output encoding ----------

def test_output_a_legacy_code_page_cannot_encode_is_replaced_not_fatal(synth_lf, monkeypatch):
    """`show` printed U+2265 into a cp1252 pipe and died with UnicodeEncodeError (Windows, redirected stdout)."""
    import tsmec.cli as cli
    raw = io.BytesIO()
    fake = io.TextIOWrapper(raw, encoding="cp1252", newline="")          # errors="strict", like a real cp1252 pipe
    monkeypatch.setattr(sys, "stdout", fake)
    monkeypatch.setattr(cli, "_show", lambda cal, name: "limit \u2265 5 \u00b0F")
    rc = cli.main(["show", str(synth_lf)])
    fake.flush()
    assert rc == 0
    data = raw.getvalue()
    assert b"limit ? 5 \xb0F" in data                       # the degree sign still encodes as cp1252


def test_cli_exits_zero_with_a_cp1252_stdout_in_a_real_subprocess(synth_lf):
    code = "import sys; from tsmec.cli import main; sys.exit(main(['show', sys.argv[1]]))"
    env = {**__import__("os").environ, "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"}
    r = subprocess.run([sys.executable, "-c", code, str(synth_lf)], capture_output=True, env=env, timeout=120)
    assert r.returncode == 0, r.stderr.decode("cp1252", "replace")[-400:]
    assert b"Traceback" not in r.stderr


def test_a_windowed_exe_with_no_stdout_still_runs(monkeypatch, synth_lf):
    import tsmec.cli as cli
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    cli._tolerate_console_encoding()          # must not raise
