"""CLI file errors (#38): a missing or unreadable file is one stderr line and exit 2, not a traceback.

Exit codes: 0 done, 1 findings or a failed operation, 2 usage error or a file that cannot be read or written.
Synthetic tune only (tests/synth.py), so these run without the private fixtures."""
import pytest


def _run(capsys, argv):
    from tsmec.cli import main
    rc = main([str(a) for a in argv])
    cap = capsys.readouterr()
    return rc, cap.out, cap.err


def test_check_on_a_missing_file_is_one_line_and_exit_two(tmp_path, capsys):
    missing = tmp_path / "nope.mpt"
    rc, out, err = _run(capsys, ["check", missing])
    assert rc == 2 and out == ""
    assert err.count("\n") == 1 and "Traceback" not in err
    assert err.startswith("pentatune: error: ") and str(missing) in err


def test_a_directory_where_a_file_is_expected_is_the_same_error(tmp_path, capsys):
    # IsADirectoryError on POSIX, PermissionError on Windows: both are OSError, both must be one line
    rc, out, err = _run(capsys, ["show", tmp_path])
    assert rc == 2 and err.count("\n") == 1 and str(tmp_path) in err


@pytest.mark.parametrize("argv", [["bin"], ["diff", "{mpt}"], ["analyze"]])
def test_other_commands_that_read_files_report_the_same_way(argv, tmp_path, synth_lf, capsys):
    missing = tmp_path / "gone.bin"
    args = [a.format(mpt=synth_lf) for a in argv] + [missing]
    rc, out, err = _run(capsys, args)
    errs = [l for l in err.splitlines() if not l.startswith("WARNING  ")]   # the undeclared-ECU notice may ride along
    assert rc == 2 and len(errs) == 1 and str(missing) in errs[0]


def test_a_file_that_cannot_be_written_is_the_same_error(tmp_path, synth_lf, capsys):
    out_path = tmp_path / "no-such-dir" / "out.mpt"
    rc, out, err = _run(capsys, ["mapsensor", synth_lf, "3", "-o", out_path])
    errs = [l for l in err.splitlines() if not l.startswith("WARNING  ")]   # the undeclared-ECU notice rides along
    assert rc == 2 and len(errs) == 1 and "Traceback" not in err


def test_findings_keep_exit_one_distinct_from_a_file_error(synth_lf, capsys, monkeypatch):
    from tsmec.checks.rules import ERROR, Finding
    monkeypatch.setattr("tsmec.cli.run_all", lambda cal: [Finding("x", ERROR, "an error", ())])
    rc, out, err = _run(capsys, ["check", synth_lf])
    assert rc == 1 and out.splitlines()[-1] == "1 finding(s)"
    # stderr carries only the undeclared-ECU notice (synth declares no ';mpassmfile', ticket 05)
    assert err and all(l.startswith("WARNING  ") for l in err.splitlines())


def test_a_clean_check_still_exits_zero(synth_lf, capsys, monkeypatch):
    monkeypatch.setattr("tsmec.cli.run_all", lambda cal: [])
    assert _run(capsys, ["check", synth_lf])[0] == 0


def test_help_documents_the_exit_codes(capsys):
    from tsmec.cli import main
    with pytest.raises(SystemExit) as e:
        main(["--help"])
    assert e.value.code == 0
    out = capsys.readouterr().out
    assert "exit status" in out.lower()
    for line in ("0 ", "1 ", "2 "):
        assert line in out.split("xit status", 1)[1]


def test_a_device_open_failure_is_exit_1_with_the_message_not_an_io_path_error(monkeypatch, capsys):
    """serial.SerialException is an OSError with no filename: a failed device step is exit 1 (see the epilog)."""
    import serial

    from tsmec import cli

    def boom(argv):
        raise serial.SerialException("could not open port COM9")

    monkeypatch.setattr(cli, "_main", boom)
    assert cli.main(["log"]) == 1
    err = capsys.readouterr().err
    assert "could not open port COM9" in err and "I/O" not in err


def test_the_help_epilog_documents_exit_2():
    from tsmec import cli
    assert "2  usage error, or a file that cannot be read or written" in cli.EXIT_EPILOG
