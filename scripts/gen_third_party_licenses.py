#!/usr/bin/env python3
"""Write THIRD_PARTY_LICENSES.txt: what Pentatune bundles, and where the upstream licence texts are.

    python scripts/gen_third_party_licenses.py [OUT]     (default: build/licenses/THIRD_PARTY_LICENSES.txt)

The report is built from the metadata of the packages installed in the build environment, so it
describes what PyInstaller actually bundled. It does not reproduce or paraphrase any licence text and
is not legal advice: it names each component, its declared licence and the upstream place to read the
full terms. The owner decides how much more to ship (for example the full Qt/LGPL texts).
Standard library only. The PyInstaller spec calls write() so the file is always generated at build time.
"""
from __future__ import annotations

import re
import sys
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT / "build" / "licenses" / "THIRD_PARTY_LICENSES.txt"

# (distribution name, what it is, where to read the upstream licence terms)
COMPONENTS = [
    ("PySide6", "Qt for Python bindings (bundles the Qt libraries)", "https://www.qt.io/licensing"),
    ("PySide6_Essentials", "Qt for Python, essential modules (Qt libraries)", "https://doc.qt.io/qtforpython-6/licenses.html"),
    ("PySide6_Addons", "Qt for Python, add-on modules (Qt libraries)", "https://doc.qt.io/qtforpython-6/licenses.html"),
    ("shiboken6", "Qt for Python binding runtime", "https://doc.qt.io/qtforpython-6/licenses.html"),
    ("pyserial", "serial port access", "https://github.com/pyserial/pyserial/blob/master/LICENSE.txt"),
    ("PyYAML", "YAML parser", "https://github.com/yaml/pyyaml/blob/main/LICENSE"),
    ("pyinstaller", "freezes the app into the packaged folder (its bootloader is in the executable)",
     "https://github.com/pyinstaller/pyinstaller/blob/develop/COPYING.txt"),
]
PYTHON_LICENSE_URL = "https://docs.python.org/3/license.html"
QT_SOURCE_URL = "https://download.qt.io/"
_LICENCE_FILE = re.compile(r"(^|/)(LICEN[CS]E|COPYING|NOTICE)[^/]*$", re.I)


def _field(md, name: str) -> str | None:
    value = md.get(name)
    return " ".join(str(value).split()) if value else None


def collect(lookup=metadata.distribution) -> list[dict]:
    """One entry per component; `installed` is False when the distribution is not in this environment."""
    out = []
    for name, what, url in COMPONENTS:
        entry = {"name": name, "what": what, "url": url, "installed": False}
        try:
            dist = lookup(name)
        except metadata.PackageNotFoundError:
            out.append(entry)
            continue
        md = dist.metadata
        classifiers = md.get_all("Classifier") if hasattr(md, "get_all") else None
        entry.update(
            installed=True,
            version=dist.version,
            license=_field(md, "License-Expression") or _field(md, "License"),
            classifiers=[c.split("::")[-1].strip() for c in (classifiers or []) if c.startswith("License ::")],
            files=sorted({Path(str(f)).name for f in (dist.files or []) if _LICENCE_FILE.search(str(f).replace("\\", "/"))}),
        )
        out.append(entry)
    return out


def render(entries: list[dict], python_version: str) -> str:
    lines = [
        "Pentatune third-party licence notices",
        "=====================================",
        "",
        "Pentatune itself is GPL-3.0-or-later: see LICENSE and NOTICE next to this file.",
        "",
        "This file lists the components bundled into this package, as declared by their own package",
        "metadata when it was built, and where to read each full licence. It is not a substitute for",
        "those licences and is not legal advice. Where the declared licence is blank, read upstream.",
        "",
        "Python",
        "------",
        f"  Python {python_version}, the interpreter bundled by PyInstaller.",
        f"  Licence: {PYTHON_LICENSE_URL}",
        "",
        "Components",
        "----------",
    ]
    for e in entries:
        lines.append("")
        if not e["installed"]:
            lines += [f"{e['name']}: not installed in the environment that built this file.",
                      f"  {e['what']}", f"  Licence terms: {e['url']}"]
            continue
        lines.append(f"{e['name']} {e['version']}")
        lines.append(f"  {e['what']}")
        lines.append(f"  Declared licence: {e['license'] or ', '.join(e['classifiers']) or '(none in metadata)'}")
        if e["files"]:
            lines.append("  Licence files shipped in the package metadata: " + ", ".join(e["files"]))
        lines.append(f"  Licence terms: {e['url']}")
    lines += [
        "",
        "Qt",
        "--",
        "  The Qt libraries inside the PySide6 packages are Qt Group software. Licence options:",
        "  https://www.qt.io/licensing . Qt source code: " + QT_SOURCE_URL,
        "",
    ]
    return "\n".join(lines)


def write(out: Path = DEFAULT_OUT, lookup=metadata.distribution) -> Path:
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(collect(lookup), sys.version.split()[0]), encoding="utf-8", newline="\n")
    return out


if __name__ == "__main__":
    print(write(Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_OUT))
