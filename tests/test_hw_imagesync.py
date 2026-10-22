"""The LiveSync split (S7 slice 1): pure functions of (image, cal bytes) plus an I/O half that never sees a CalFile."""
import random

import pytest

from tsmec import ostrich as ost
from tsmec.build import checksum
from tsmec.cal.binimage import cal_bytes
from tsmec.cal.parser import CalFile
from tsmec.hw import imagesync as isync


def _oracle_wanted(image, cal):
    """The pre-split `LiveSync._wanted`, kept here as the reference: one datum at a time from `cal_layout`."""
    img = bytearray(image)
    for addr, d in ost.cal_layout(cal):
        off = addr - checksum.ROM_BASE
        img[off:off + d.size] = d.value.to_bytes(d.size, "big")
    return checksum.fix(bytes(img), checksum.MP_TUNER_FIX)


def _oracle_mismatches(image, cal):
    at = {id(d): addr - checksum.ROM_BASE for addr, d in ost.cal_layout(cal)}
    bad = []
    for t in cal.tables:
        if t.kind.value == "curve" and t.data:
            d = t.data[0]
        elif t.kind.value == "wcurve" and t.data:
            d = t.data[-1]
        else:
            continue
        off = at[id(d)]
        if int.from_bytes(image[off:off + d.size], "big") != d.value:
            bad.append(t.cname)
    return bad


def _random_edits(cal, rng, n, layout_too=False):
    data = [(t, i) for t in cal.tables for i in range(len(t.data))]
    with cal.edit("random"):
        for _ in range(n):
            t, i = rng.choice(data)
            if not layout_too and t.kind.value in ("curve", "wcurve") and i in (0, len(t.data) - 1):
                continue
            cal.set_raw(t, i, rng.randrange(1 << (8 * t.data[i].size)))


@pytest.fixture
def cal(synth_lf):
    return CalFile.load(synth_lf)


def _pair(cal):
    img = ost.demo_image(cal)
    sims = [ost.SimulatedOstrich(img), ost.SimulatedOstrich(img)]
    return sims, [ost.Ostrich(s) for s in sims]


@pytest.mark.parametrize("seed", range(8))
def test_pure_functions_equal_the_old_algorithm_after_random_edits(cal, seed):
    rng = random.Random(seed)
    image = ost.demo_image(cal)
    probes = isync.layout_probes(cal)
    for step in range(6):
        _random_edits(cal, rng, rng.randrange(1, 40), layout_too=step % 2 == 1)
        cb = cal_bytes(cal)
        want = _oracle_wanted(image, cal)
        assert isync.wanted_image(image, cb) == want
        assert isync.pending_runs(image, cb) == ost._runs(image, want)
        assert isync.in_sync(image, cb) == (image == want)
        assert isync.layout_mismatches(image, cb, probes) == _oracle_mismatches(image, cal)


@pytest.mark.parametrize("seed", range(6))
def test_imagesync_pushes_exactly_what_livesync_pushes(cal, seed):
    rng = random.Random(100 + seed)
    (sim_a, sim_b), (dev_a, dev_b) = _pair(cal)
    live = ost.LiveSync(dev_a, cal)
    split = isync.ImageSync(dev_b)
    probes = isync.layout_probes(cal)
    assert bytes(live.image) == bytes(split.image) and live.firmware_ok() == split.firmware_ok() is True
    for _ in range(5):
        _random_edits(cal, rng, rng.randrange(1, 60))
        n_live = live.push()
        n_split = split.push(cal_bytes(cal), probes)
        assert n_live == n_split
        assert bytes(live.image) == bytes(split.image) == bytes(sim_a.mem[0x8000:]) == bytes(sim_b.mem[0x8000:])
        assert live.bytes_sent == split.bytes_sent
        assert live.in_sync() and isync.in_sync(split.image, cal_bytes(cal))
    assert sim_a.writes == sim_b.writes


def test_imagesync_refuses_a_tune_with_another_layout_and_sends_nothing(cal):
    (sim_a, sim_b), (dev_a, dev_b) = _pair(cal)
    live, split = ost.LiveSync(dev_a, cal), isync.ImageSync(dev_b)
    t = cal.by_name["WSGRPM"]
    with cal.edit("points"):
        cal.set_raw(t, 0, t.data[0].value + 1)
    with pytest.raises(ost.OstrichError) as a:
        live.push()
    with pytest.raises(ost.OstrichError) as b:
        split.push(cal_bytes(cal), isync.layout_probes(cal))
    assert str(a.value) == str(b.value) and "WSGRPM" in str(a.value) and sim_b.writes == sim_a.writes


def test_imagesync_partway_failure_is_a_push_error_with_the_same_text(cal, monkeypatch):
    monkeypatch.setattr(ost, "SMALL_MAX", 4)

    class Flaky(ost.SimulatedOstrich):
        budget = None                       # writes left once armed

        def write(self, data):
            if self.budget is not None:
                self.budget -= 1
                if self.budget < 0:
                    raise OSError("cable pulled")
            super().write(data)
    img = ost.demo_image(cal)
    _random_edits(cal, random.Random(1), 80)
    texts = []
    for kind in ("live", "split"):
        sim = Flaky(img)
        dev = ost.Ostrich(sim)
        obj = ost.LiveSync(dev, cal) if kind == "live" else isync.ImageSync(dev)
        sim.budget = 2                      # one 'W' and its read-back, then the cable goes
        with pytest.raises(ost.PushError) as e:
            obj.push() if kind == "live" else obj.push(cal_bytes(cal), isync.layout_probes(cal))
        texts.append(str(e.value))
        assert obj.bytes_sent == 4
    assert texts[0] == texts[1] and "code 53" in texts[0]


def test_image_view_answers_the_sync_questions_without_a_device(cal):
    img = ost.demo_image(cal)
    view = isync.ImageView(cal, img)
    assert view.firmware_ok() and view.in_sync() and view.layout_mismatches() == [] and view.pending() == []
    _random_edits(cal, random.Random(5), 10)
    assert not view.in_sync() and view.pending() == ost._runs(img, _oracle_wanted(img, cal))
    view.image[:] = _oracle_wanted(img, cal)
    assert view.in_sync()
    blank = isync.ImageView(cal, b"\xFF" * ost.ROM_SIZE)
    assert not blank.firmware_ok()


def test_cal_bytes_is_the_contiguous_cal_region(cal):
    cb = cal_bytes(cal)
    img = _oracle_wanted(bytes(ost.ROM_SIZE), cal)
    assert img[:len(cb)] == cb and len(cb) == sum(d.size for _, d in ost.cal_layout(cal))


def test_a_stale_chunk_acked_flag_does_not_turn_a_first_chunk_failure_into_a_partway_error():
    """Review of S7 slice 1: push_runs must reset dev.chunk_acked before every chunk, so a failure before any
    ACK keeps the plain error instead of the 'stopped partway, checksum probably bad' message."""
    class Dev:
        chunk_acked = True                     # left over from an earlier push

        def write(self, addr, data):
            raise ost.OstrichError("no reply")

    sent = []
    with pytest.raises(ost.OstrichError) as ei:
        isync.push_runs(Dev(), bytearray(64), bytes([1]) + bytes(63), sent.append)
    assert not isinstance(ei.value, ost.PushError)
    assert str(ei.value) == "no reply"
    assert sent == [0]
