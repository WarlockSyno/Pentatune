"""check_all runs ruff as its first gate and says so when ruff is missing."""
import importlib.util
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_all.py"
_spec = importlib.util.spec_from_file_location("check_all_ruff_t", SCRIPT)
CA = importlib.util.module_from_spec(_spec)
sys.modules["check_all_ruff_t"] = CA
_spec.loader.exec_module(CA)


def test_ruff_is_the_first_gate():
    assert CA.GATE_ORDER[0] == "ruff"
    assert [g.name for g in CA.build_gates({"TSMEC_FIXTURES": "/nonexistent"})][0] == "ruff"


def test_ruff_gate_skips_visibly_when_ruff_is_absent(monkeypatch):
    monkeypatch.setattr(CA.importlib.util, "find_spec", lambda name: None)
    monkeypatch.setattr(CA.shutil, "which", lambda name: None)
    g = CA.build_gates({"TSMEC_FIXTURES": "/nonexistent"})[0]
    assert g.cmd is None and "ruff is not installed" in g.skip_reason


def test_ruff_gate_runs_when_ruff_is_importable(monkeypatch):
    monkeypatch.setattr(CA.importlib.util, "find_spec", lambda name: object())
    g = CA.build_gates({"TSMEC_FIXTURES": "/nonexistent"})[0]
    assert g.skip_reason is None and g.cmd[-2:] == ["check", "."]
