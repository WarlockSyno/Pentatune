"""Group-description overrides, stored OUTSIDE the tune (windows-smoke-2026-12 #47).

A tune's group descriptions are the comment lines between `;mpgroupstart` and
`;mpgroupend` (meta.group_descriptions). Some tunes carry garbage there - formula
fragments saved by old tools - and the fix must not cost the owner their tune:
Pentatune never rewrites an open .mpt just because the user tidied a description.
Overrides therefore live in a `<tune>.descriptions.yaml` NEXT TO the tune (it
travels with it, like views.yaml), with a per-user fallback file in the app data
root for tunes kept on read-only media. The tune-adjacent file wins. The tune
file itself is never touched.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

CAP = 200                     # editor character cap; stored text may be longer (tests use 255)
_WS = re.compile(r"\s+")


def tune_overrides_file(cal_path: str | Path) -> Path:
    return Path(cal_path).with_name(Path(cal_path).name + ".descriptions.yaml")


def user_overrides_file() -> Path:
    """Per-user fallback for tunes on read-only media (same root as reports and logs)."""
    from .. import appdata
    return appdata.data_root() / "group-descriptions.yaml"


def clean(text: str) -> str:
    """One line, whitespace collapsed: a description renders as a single wrapped paragraph."""
    return _WS.sub(" ", text).strip()


def _read(path: Path) -> dict[str, str]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    try:
        import yaml
        data = yaml.safe_load(text)
    except ImportError:                      # PyYAML missing: what we wrote ourselves is JSON
        try:
            data = json.loads(text)
        except ValueError:
            return {}
    except Exception:                        # a hand-edited file with a YAML error: keep browsing
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): str(v) for k, v in data.items()}


def _dump(data: dict[str, str]) -> str:
    try:
        import yaml
    except ImportError:                      # JSON is valid YAML: readable by our own reader
        return json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    return yaml.safe_dump(data, allow_unicode=True, default_flow_style=False, width=4096)


def _write(path: Path, data: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_dump(data), encoding="utf-8")


def load_overrides(cal_path: str | Path, user_file: Path | None = None) -> dict[str, str]:
    """Group path -> description, tune-adjacent overrides merged over the per-user fallback."""
    out = _read(user_overrides_file() if user_file is None else user_file)
    out.update(_read(tune_overrides_file(cal_path)))
    return out


def override_for(cal_path: str | Path, key: str, user_file: Path | None = None) -> str | None:
    """The stored override for `key`, or None; an empty string means "override to blank"."""
    ov = load_overrides(cal_path, user_file)
    return ov[key] if key in ov else None


def save_override(cal_path: str | Path, key: str, text: str) -> str:
    """Store the cleaned `text` for `key` in <tune>.descriptions.yaml (always the tune-adjacent
    file; the per-user fallback is read-only for overrides); returns the cleaned text. The .mpt
    is never opened for writing."""
    text = clean(text)
    f = tune_overrides_file(cal_path)
    data = _read(f)
    data[key] = text
    _write(f, data)
    return text


def reset_override(cal_path: str | Path, key: str, user_file: Path | None = None) -> None:
    """Drop the override for `key` from both stores: the tune's own text is the default again."""
    for f in (tune_overrides_file(cal_path), user_overrides_file() if user_file is None else user_file):
        data = _read(f)
        if key in data:
            del data[key]
            _write(f, data)
