"""Checks on the CI and release workflow files and pyproject: cheap, no network, no runner.

They parse the YAML, so they only prove the files say what the ticket (#18) asks for; they do not prove
GitHub accepts them. (actionlint is the syntax check; see docs/development.md.)"""
import re
import tomllib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def _minor(v: str) -> tuple[int, int]:
    a, b = re.match(r"(\d+)\.(\d+)", str(v)).groups()
    return int(a), int(b)


def workflow(name: str) -> dict:
    return yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))


def python_versions(wf: dict) -> list[str]:
    out = []
    for job in wf["jobs"].values():
        for step in job.get("steps", []):
            if str(step.get("uses", "")).startswith("actions/setup-python@"):
                v = step["with"]["python-version"]
                out += [str(x) for x in (v if isinstance(v, list) else [v])]
    return out


def test_requires_python_floor_is_the_oldest_python_ci_tests():
    """Do not promise a Python the suite is not run on (and 3.10 does not pass: no tomllib, #18 P15)."""
    floor = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["requires-python"]
    m = re.fullmatch(r">=\s*(\d+\.\d+)", floor)
    assert m, floor
    tested = [_minor(v) for v in python_versions(workflow("ci.yml"))]
    assert tested and min(tested) == _minor(m.group(1))
