"""Checks on the CI and release workflow files and pyproject: cheap, no network, no runner.

They parse the YAML, so they only prove the files say what the ticket (#18) asks for; they do not prove
GitHub accepts them. (actionlint is the syntax check; see docs/development.md.)"""
import re
import tomllib
from pathlib import Path

import pytest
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


def test_requires_python_floor_is_within_the_runners_python():
    """Do not promise a Python the suite is not run on (and 3.10 does not pass: no tomllib, #18 P15).

    CI moved to self-hosted runners (#58): both carry their own Python 3.14 (setup-python cannot
    provision on Debian 12), so the guard is now "the floor does not exceed what CI actually runs"."""
    floor = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["requires-python"]
    m = re.fullmatch(r">=\s*(\d+\.\d+)", floor)
    assert m, floor
    assert _minor(m.group(1)) <= (3, 14), floor
    venv_steps = [s for _j, s in all_steps(workflow("ci.yml"))
                  if "venv (self-hosted Pythons" in str(s.get("name", ""))]
    assert venv_steps, "ci.yml must build in a venv (self-hosted Pythons are PEP-668 managed)"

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

# ---------- P7: current actions, caches, concurrency, permissions, short-lived artifacts ----------
# Minimum majors (Node 24 builds; the Node 20 ones are deprecated). Dependabot raises them; this only stops a
# revert to an old major.
ACTION_MIN_MAJOR = {"checkout": 7, "setup-python": 7, "upload-artifact": 7, "download-artifact": 8, "cache": 6}


def all_steps(wf: dict):
    for name, job in wf["jobs"].items():
        for step in job.get("steps", []):
            yield name, step


@pytest.mark.parametrize("name", ["ci.yml", "release.yml"])
def test_actions_are_current_majors(name):
    seen = set()
    for _job, step in all_steps(workflow(name)):
        m = re.fullmatch(r"actions/([\w-]+)@v(\d+)", str(step.get("uses", "")))
        if m:
            seen.add(m.group(1))
            assert int(m.group(2)) >= ACTION_MIN_MAJOR[m.group(1)], step["uses"]
    assert {"checkout"} <= seen           # setup-python is gone: runners carry their own Python (#58)


def test_ci_is_read_only_and_cancels_superseded_runs():
    wf = workflow("ci.yml")
    assert wf["permissions"] == {"contents": "read"}
    c = wf["concurrency"]
    assert "github.ref" in c["group"] and "github.workflow" in c["group"]
    assert "refs/heads/main" in str(c["cancel-in-progress"])         # main always finishes; others are superseded


def test_ci_upload_is_main_only_one_day_and_does_not_gate_the_run():
    """The CI's job is proving the code; the exe is a convenience download (PR #44 follow-up).

    The storage quota must not fail a run whose checks passed, so the upload is
    continue-on-error, and retention stays at one day so CI stops competing with
    the release workflow for artifact storage."""
    ups = [s for _j, s in all_steps(workflow("ci.yml")) if str(s.get("uses", "")).startswith("actions/upload-artifact@")]
    assert len(ups) == 1
    assert ups[0]["if"] == "github.ref == 'refs/heads/main'"
    assert ups[0]["continue-on-error"] is True
    assert ups[0]["with"]["retention-days"] == 1


@pytest.mark.parametrize("name,jobs", [("ci.yml", ["test-and-package"]),
                                       ("release.yml", ["check", "windows", "appimage", "flatpak"])])
def test_jobs_that_install_packages_build_in_a_venv(name, jobs):
    """#58: the self-hosted runners' Pythons are PEP-668 externally managed, so every installing job
    creates its venv first and puts it on GITHUB_PATH for the later steps."""
    wf = workflow(name)
    for job in jobs:
        venv = [s for s in wf["jobs"][job]["steps"] if "venv (self-hosted Pythons" in str(s.get("name", ""))]
        assert len(venv) == 1, job
        run = str(venv[0].get("run", ""))
        assert "python -m venv .venv" in run and "GITHUB_PATH" in run, job
        installs = [s for s in wf["jobs"][job]["steps"] if str(s.get("run", "")).startswith("pip install")]
        assert installs, job
        assert wf["jobs"][job]["steps"].index(venv[0]) < wf["jobs"][job]["steps"].index(installs[0]), job


def test_flatpak_job_caches_the_user_flatpak_directory_before_installing_runtimes():
    steps = workflow("release.yml")["jobs"]["flatpak"]["steps"]
    cache = [i for i, s in enumerate(steps) if str(s.get("uses", "")).startswith("actions/cache@")]
    install = [i for i, s in enumerate(steps) if "flatpak install" in str(s.get("run", ""))]
    assert len(cache) == 1 and install and cache[0] < install[0]
    assert steps[cache[0]]["with"]["path"] == "~/.local/share/flatpak"
    assert "kde6.10" in steps[cache[0]]["with"]["key"]


def test_ci_starts_the_windowed_exe_on_the_real_windows_platform():
    """#37: removing a bundled Qt file is only proven by starting the GUI with qwindows; offscreen would not load it."""
    steps = workflow("ci.yml")["jobs"]["test-and-package"]["steps"]
    gui = [s for s in steps if "pentatune.exe" in str(s.get("run", ""))]
    assert len(gui) == 1
    step = gui[0]
    assert step["if"] == "runner.os == 'Windows'" and step["shell"] == "pwsh"
    assert "env" not in step and "$env:QT_QPA_PLATFORM" not in step["run"]
    assert "HasExited" in step["run"] and "Stop-Process" in step["run"]
    assert "MainWindowTitle" in step["run"] and "throw" in step["run"]      # waits for the real main window
    assert steps.index(step) > steps.index(next(s for s in steps if "tsmec.spec" in str(s.get("run", ""))))


def test_ci_runs_once_per_change_not_twice_for_a_pull_request_branch():
    """#38: `push` on every branch plus `pull_request` ran the whole matrix twice for a PR branch. Push is limited to
    main (the build artifact and the per-OS skip budget still run there); other branches are tested by their PR."""
    wf = workflow("ci.yml")
    triggers = wf.get("on", wf.get(True))      # PyYAML reads the bare key `on` as the boolean True
    assert set(triggers) == {"push", "pull_request"}
    assert triggers["push"] == {"branches": ["main"]}
    assert not triggers["pull_request"] or "branches" not in triggers["pull_request"]   # every PR, whatever its base


def test_release_builds_wait_for_check_and_ci_lints_once():
    """#36: the release build jobs must not start before the check job, and ruff runs once, as the
    first gate of scripts/check_all.py, not as a separate ci.yml step."""
    wf = workflow("release.yml")
    for job in ("windows", "appimage", "flatpak"):
        needs = wf["jobs"][job]["needs"]
        assert "check" in needs and "version" in needs, (job, needs)
    standalone = [s for _j, s in all_steps(workflow("ci.yml")) if str(s.get("run", "")).strip() == "ruff check ."]
    assert standalone == []
    check_all = (ROOT / "scripts" / "check_all.py").read_text(encoding="utf-8")
    assert 'GATE_ORDER = ("ruff"' in check_all


def test_release_version_job_is_lenient_only_for_manual_runs():
    steps = workflow("release.yml")["jobs"]["version"]["steps"]
    run = "\n".join(str(s.get("run", "")) for s in steps)
    assert "--lenient" in run and "GITHUB_REF_TYPE" in run
    # the tag path still passes --tag, so a tag run never takes the lenient shortcut
    assert "--tag" in run
