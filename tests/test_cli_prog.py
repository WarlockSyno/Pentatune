"""The command line calls itself `pentatune` (the package, file-format ids and TSMEC_* env vars keep their names).
No private fixtures needed."""
import pytest


def _help(capsys):
    from tsmec.cli import main
    with pytest.raises(SystemExit) as e:
        main(["--help"])
    assert e.value.code == 0
    return capsys.readouterr().out


def test_help_first_line_names_pentatune(capsys):
    first = _help(capsys).splitlines()[0]
    assert first.startswith("usage: pentatune [-h]")
    assert "tsmec" not in first


def test_prog_name_is_pentatune_in_errors_and_subcommand_help(capsys):
    from tsmec.cli import main
    with pytest.raises(SystemExit) as e:
        main([])                                  # a subcommand is required
    assert e.value.code == 2
    assert capsys.readouterr().err.splitlines()[0].startswith("usage: pentatune ")
    with pytest.raises(SystemExit):
        main(["check", "--help"])
    assert capsys.readouterr().out.splitlines()[0].startswith("usage: pentatune check ")


def test_hand_written_usage_lines_say_pentatune(capsys):
    from tsmec.cli import main
    assert main(["rbcp", "patch", "one-arg"]) == 2
    assert capsys.readouterr().err.strip() == "usage: pentatune rbcp patch ASM OUT.asm"
    assert main(["rbcp", "log", "one-arg"]) == 2
    assert capsys.readouterr().err.strip() == "usage: pentatune rbcp log LAYOUT.json OUT.csv [PORT]"


def test_both_entry_points_still_exist_and_point_at_the_same_main():
    import tomllib
    from pathlib import Path
    scripts = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text())["project"]["scripts"]
    assert scripts["pentatune"] == scripts["tsmec"] == "tsmec.cli:main"


def test_file_format_ids_keep_their_names():
    from pathlib import Path
    src = Path(__file__).resolve().parents[1] / "src" / "tsmec"
    text = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in src.rglob("*.py"))
    assert "tsmec-log/1" in text and "tsmec-marks/1" in text
