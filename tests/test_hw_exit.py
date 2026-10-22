"""The interpreter exits cleanly after a worker has been shut down (S7 slice 2, design D2).

Only the guaranteed paths are asserted: shut down (idle or released) then exit. What happens when the process
exits with the worker still running is a measurement, recorded by `tests/hw_exit_experiment.py all` and in
docs/design/s7-hardware-worker.md, not a promise: it differs by Qt version and operating system.
"""
import pytest

pytest.importorskip("PySide6")

import hw_exit_experiment as X  # noqa: E402


@pytest.mark.parametrize("scenario", ["clean", "blocked_then_released"])
def test_exit_after_a_join_is_clean(scenario):
    p = X.run(scenario)
    assert "ready" in p.stdout, p.stderr
    assert p.returncode == 0, (p.returncode, p.stderr[-500:])
