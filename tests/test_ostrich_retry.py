"""Bench-validation 13 regressions: the block-write retry on a real Ostrich.

Proved on hardware 2026-10-31 (key off, sacrificial bank): a partial frame gets
a proactive '?' reply ~0.55 s later — later than a useful retry pause — so the
retry's ack can eat that nak and fail spuriously; the un-consumed tail bytes
keep every later command answering '?' until a 'VV' resync; and a desync can
shift the device page, so a resend onto the shifted page writes into the wrong
bank (a bank-1 scratch retry landed in bank 0's last block, live). The retry
therefore: re-selects the tracked page when the first failure was a nak, runs
the 'VV' resync before one bounded extra send on the nak path, and gains no
device traffic on the ordinary (non-nak) retry path.
"""
import pytest

from tsmec.ostrich import Ostrich, OstrichError, RomWriteError


class RecordingOstrich(Ostrich):
    """An Ostrich over a bare object port, with the writes scripted by the test."""

    def __init__(self, script, fail_banks=(), resync_works=True):
        super().__init__(object())          # the port is never touched: everything is overridden
        self.script = list(script)          # each entry: Exception to raise, or None = ack OK
        self.calls = 0
        self.banks = []
        self.resyncs = 0
        self.fail_banks = set(fail_banks)   # set_rw_bank calls to fail (the desynced case)
        self.resync_works = resync_works
        self._rw_page = None

    def rw_bank(self):
        return self._rw_page

    def set_rw_bank(self, n):
        self.banks.append(n)
        self._rw_page = n                   # mirror the real driver's page tracking
        if n in self.fail_banks:
            raise OSError("bank set refused")

    def _resync(self):
        self.resyncs += 1
        if not self.resync_works:
            raise OstrichError("could not resync the Ostrich after a failed frame (3 tries)")

    def _write_block(self, addr, data):
        self.calls += 1
        outcome = self.script.pop(0) if self.script else None
        if outcome is not None:
            raise outcome


NAK = OstrichError("write 0x8000: Ostrich answered b'?' instead of 'O' (checksum or command rejected)")
PLAIN = OstrichError("write 0x8000: expected 1 bytes, got 0 (timeout)")


@pytest.fixture(autouse=True)
def no_retry_sleep(monkeypatch):
    from tsmec import ostrich as mod

    monkeypatch.setattr(mod.time, "sleep", lambda s: None)


DATA = bytes(4096)


def test_a_nak_retry_reselects_the_page_before_resending():
    dev = RecordingOstrich([NAK, None])
    dev._rw_page = 1                    # the caller's page, tracked like the real path
    dev._write_block_once_more(0x8000, DATA, 2, 8)      # must not raise
    assert dev.calls == 2
    assert dev.banks == [1]                             # the resend was preceded by the page re-select


def test_retry_survives_a_failed_page_select():
    dev = RecordingOstrich([NAK, None], fail_banks={1})
    dev._rw_page = 1
    dev._write_block_once_more(0x8000, DATA, 2, 8)      # the best-effort re-select may fail; the resend decides
    assert dev.calls == 2


def test_an_ordinary_retry_gains_no_device_traffic():
    """A timeout or short read does not shift the page: the ordinary retry is
    a pure resend (the hardware-proven nak path is the only one that touches
    the bank command)."""
    dev = RecordingOstrich([PLAIN, None])
    dev._rw_page = 1
    dev._write_block_once_more(0x8000, DATA, 2, 8)
    assert dev.calls == 2
    assert dev.banks == []                              # no bank command on the ordinary path


def test_stale_nak_gets_one_resynced_extra_send():
    dev = RecordingOstrich([PLAIN, NAK, None])
    dev._rw_page = 1
    dev._write_block_once_more(0x8000, DATA, 2, 8)      # the nak triggers a resync; the third send lands
    assert dev.resyncs == 1
    assert dev.calls == 3
    assert dev.banks == [1]                             # re-selected again on the nak path


def test_resync_failure_still_gets_the_final_send_then_raises():
    dev = RecordingOstrich([PLAIN, NAK, NAK], resync_works=False)
    dev._rw_page = 1
    with pytest.raises(RomWriteError):
        dev._write_block_once_more(0x8000, DATA, 2, 8)  # the resync failure is best-effort; the send decides
    assert dev.calls == 3                               # bounded: no fourth send


def test_third_failure_still_raises_and_stays_bounded():
    dev = RecordingOstrich([NAK, NAK, NAK])
    dev._rw_page = 1
    with pytest.raises(RomWriteError):
        dev._write_block_once_more(0x8000, DATA, 2, 8)
    assert dev.calls == 3                               # bounded: no fourth send


def test_non_nak_second_failure_raises_without_an_extra_send():
    dev = RecordingOstrich([PLAIN, PLAIN])
    with pytest.raises(RomWriteError):
        dev._write_block_once_more(0x8000, DATA, 2, 8)
    assert dev.calls == 2
