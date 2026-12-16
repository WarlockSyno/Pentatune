"""The liability disclaimer: ONE constant, shown by Help > Disclaimer, the About box and the
first-run dialog, and copied verbatim into NOTICE and the bottom of README.md (a drift test,
tests/test_synth_disclaimer.py, fails if any copy diverges). The wording is owner-approved
(ticket 14); edit it only as a whole, and never add markdown -- the copies are plain paragraphs.
"""
from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from PySide6.QtCore import QSettings

DISCLAIMER_TITLE = "Disclaimer"

# Where the seen-flag lives in QSettings. It stores a hash of the text, so an edited wording
# (a new hash) shows the disclaimer again; the same wording never does.
DISCLAIMER_SEEN_KEY = "disclaimer_seen_version"

DISCLAIMER_TEXT = (
    "Use at your own risk. Pentatune edits engine calibrations and can write them to hardware such "
    "as an Ostrich or a One ROM. A wrong calibration can damage or destroy an engine, cause a fire, "
    "cause a crash, injure or kill people, and may break emissions and road-use law where you live. "
    "Pentatune and its safety checks cannot see your engine, your fuel system or your car, and they "
    "can be wrong.\n"
    "\n"
    "Pentatune is provided \"as is\", without warranty of any kind. The author and contributors are not "
    "responsible or liable for any harm or damage to equipment, vehicles, property or persons, or for "
    "lost data, however caused, arising from using this software or from any tune made with it. You "
    "are responsible for checking every change, keeping a backup of your original tune and BIN, and "
    "testing safely (off-road or on a dyno, with a way to stop). Nothing here is professional tuning "
    "or legal advice. This notice sits beside, and does not replace, the warranty and liability "
    "disclaimer in the GNU General Public License (sections 15 and 16, see LICENSE)."
)

DISCLAIMER_HASH = hashlib.sha256(DISCLAIMER_TEXT.encode("utf-8")).hexdigest()[:16]


def disclaimer_needed(settings: "QSettings") -> bool:
    """True until this exact wording has been acknowledged (a changed text re-arms the flag)."""
    return str(settings.value(DISCLAIMER_SEEN_KEY, "")) != DISCLAIMER_HASH


def mark_disclaimer_seen(settings: "QSettings") -> None:
    settings.setValue(DISCLAIMER_SEEN_KEY, DISCLAIMER_HASH)
    settings.sync()
