"""Bench-validation 07: the analysis paths against a REAL captured log.

The real KOEO log lives on the bench machine, not in the repo (car data stays
out of git): these tests skip unless TSMEC_LOG points at a captured CSV. The
2026-10-31 capture is 301 samples over 12 s at key-on engine-off — rpm near 0
throughout, no wide-open throttle, no knock — so every expectation here is
computed from the file inside the test (never copied from the code under
test), and the analyses that are meaningless on key-on data are recorded as
such with the reason (bench-validation 07's fourth box).
"""
import os

import pytest

from tsmec.analysis.report import analyze, load_log
from tsmec.analysis.histogram import Histogram
from tsmec.analysis.filters import compile_filter
from tsmec.analysis import logtools

LOG = os.environ.get("TSMEC_LOG", "")
pytestmark = pytest.mark.skipif(not LOG, reason="TSMEC_LOG not set: no real log on this machine")


def _rows():
    return load_log(LOG)[1]


def test_report_matches_the_hand_count():
    """analyze's headline numbers equal values computed from the file here."""
    rows = _rows()
    rep = analyze(rows)
    assert rep.samples == len(rows) == 301
    assert rep.peak_rpm == max(r.get("RPM") or 0.0 for r in rows)
    assert rep.knock_max == 0.0                       # no knock channels fire at KOEO


def test_histogram_bins_the_static_log_by_hand():
    """At key-on the battery sits in one bin and every rpm sample lands in the
    lowest bin: the histogram's counts must equal the hand tally (nearest-
    centre assignment, computed here independently)."""
    rows = _rows()
    breaks = [12.0, 12.5, 13.0, 13.5, 14.0, 14.5]
    hist = Histogram(x_channel="BATV", x_breaks=breaks, mode="count")
    hist.fill(rows)
    hand = [0] * len(breaks)
    for r in rows:
        v = r["BATV"]
        hand[min(range(len(breaks)), key=lambda b: abs(breaks[b] - v))] += 1
    assert hist.hits[0] == hand
    assert sum(hand) == len(rows)


def test_filter_includes_and_excludes_known_samples():
    """A filter that includes every sample and one whose count is tallied by
    hand from the file — both must match the independent computation."""
    rows = _rows()
    assert min(r["BATV"] for r in rows) > 13.0          # the include case is real
    keep = compile_filter("BATV > 13")
    assert sum(1 for v in keep.values(rows) if v) == len(rows)
    expected = sum(1 for r in rows if r["RPM"] > 0.5)   # rpm wobbles slightly at KOEO
    rpm = compile_filter("RPM > 0.5")
    assert sum(1 for v in rpm.values(rows) if v) == expected


def test_markers_roundtrip_on_the_real_log(tmp_path):
    """A marker written next to the real log reads back identical; an unnamed
    marker gets the automatic 'Marker N' label."""
    sidecar = str(tmp_path / "marks")
    logtools.add_marker(sidecar, 5.0, "mid-capture")
    logtools.add_marker(sidecar, 11.0)
    assert logtools.read_markers(sidecar) == [(5.0, "mid-capture"), (11.0, "Marker 2")]


def test_self_compare_is_zero_and_shifted_compare_matches_hand_check():
    """Aligning the log against itself is exact; a 1 s shift equals reading
    the neighbour sample — checked by hand on a small window."""
    rows = _rows()
    times = [r["t"] for r in rows]
    same = logtools.align(times, rows, times, "BATV")
    assert max(abs(a - r["BATV"]) for a, r in zip(same, rows)) == 0.0
    shifted = logtools.align(times, rows, times, "BATV", offset_s=1.0)
    hand = []
    for i in (50, 150, 250):
        j = min(i + 25, len(rows) - 1)                  # ~1 s later at ~25 Hz
        hand.append(abs(shifted[i] - rows[j]["BATV"]))
    assert max(hand) == 0.0                             # the shift lands on the sampled neighbour


def test_wot_and_knock_analyses_are_meaningless_here():
    """Recorded as such (bench 07 box 4): key-on engine-off means no WOT
    samples (TPSV ~0.59 against the 4.0 V trigger), so the WOT-scoped AFR
    stats stay None and the report says so. The mean-AFR cell itself DOES
    fill (from the O2-derived AFR: one cell, AFR 18.94, all 301 samples) —
    that is correct real-data behaviour, not a WOT result. Knock never fires."""
    rows = _rows()
    rep = analyze(rows)
    assert max(r["TPSV"] for r in rows) < 4.0           # the WOT trigger never fires
    assert rep.wot_afr_min is None and rep.wot_afr_max is None
    assert any("No wide-open-throttle samples" in f for f in rep.findings)
    assert rep.knock_max == 0.0
    cells = rep.cells
    assert len(cells) == 1 and next(iter(cells.values())).n == len(rows)
