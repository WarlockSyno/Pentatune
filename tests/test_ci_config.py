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

# ---------- P6: bounded dependencies, pinned release builds, Dependabot, Inno Setup ----------
def pyproject() -> dict:
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]


def release_pins() -> dict[str, str]:
    """name -> version of every line in packaging/requirements-release.txt (comments and `# via` lines skipped)."""
    pins = {}
    for line in (ROOT / "packaging" / "requirements-release.txt").read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = re.fullmatch(r"([A-Za-z0-9_.\-]+)==([^\s;]+)(\s*;.*)?", line.strip())
        assert m, f"not an exact pin: {line!r}"
        pins[m.group(1).lower().replace("_", "-")] = m.group(2)
    return pins


def test_every_runtime_dependency_has_an_upper_bound():
    deps = pyproject()["dependencies"]
    assert deps and all("<" in d for d in deps), deps
    assert any(d.startswith("PySide6>=6.6,<7") for d in deps)


def test_pyinstaller_is_a_build_extra_and_not_a_dev_extra():
    extras = pyproject()["optional-dependencies"]
    assert any(d.lower().startswith("pyinstaller") and "<7" in d for d in extras["build"])
    assert not any("pyinstaller" in d.lower() for d in extras["dev"])
    assert all("<" in d for d in extras["dev"] + extras["build"])


def test_release_requirements_are_exact_pins_that_satisfy_pyproject():
    from packaging.requirements import Requirement
    pins = release_pins()
    proj = pyproject()
    wanted = [Requirement(d) for d in proj["dependencies"] + proj["optional-dependencies"]["build"]]
    for req in wanted:
        name = req.name.lower().replace("_", "-")
        assert name in pins, f"{req.name} is not pinned in packaging/requirements-release.txt"
        assert req.specifier.contains(pins[name]), f"{name}=={pins[name]} breaks {req}"
    # PySide6 ships as matching pieces: every piece has to be the same release
    qt = {v for n, v in pins.items() if n in ("pyside6", "pyside6-essentials", "pyside6-addons", "shiboken6")}
    assert len(qt) == 1, qt


def _steps(wf: dict, job: str) -> list[dict]:
    return wf["jobs"][job]["steps"]


def test_release_builds_install_the_pinned_file():
    wf = workflow("release.yml")
    for job in ("windows", "appimage", "flatpak"):
        runs = " ".join(str(s.get("run", "")) for s in _steps(wf, job))
        assert "pip install -r packaging/requirements-release.txt" in runs, job
        assert "pyinstaller" in runs
    for job in ("version", "check", "release"):
        assert "requirements-release" not in " ".join(str(s.get("run", "")) for s in _steps(wf, job))


def test_ci_installs_the_build_extra_for_its_packaging_smoke_build():
    runs = " ".join(str(s.get("run", "")) for s in _steps(workflow("ci.yml"), "test-and-package"))
    assert '.[dev,build]' in runs and "pyinstaller packaging/tsmec.spec" in runs


def test_dependabot_watches_actions_and_pip():
    cfg = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8"))
    assert cfg["version"] == 2
    eco = {(u["package-ecosystem"], u["directory"]) for u in cfg["updates"]}
    assert ("github-actions", "/") in eco and ("pip", "/") in eco and ("pip", "/packaging") in eco
    assert all(u["schedule"]["interval"] for u in cfg["updates"])
    # the Qt pieces must move together, so Dependabot has to group them
    pip_pack = next(u for u in cfg["updates"] if u["directory"] == "/packaging")
    patterns = [p for g in pip_pack["groups"].values() for p in g["patterns"]]
    assert "pyside6*" in patterns and "shiboken6" in patterns


def test_inno_setup_is_pinned_in_the_choco_call():
    text = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    calls = re.findall(r"choco (?:install|upgrade)[^\n]*", text)
    assert calls and all(re.search(r"--version[= ]\d+\.\d+(\.\d+)?", c) for c in calls), calls
