"""Exit-behaviour experiment for the hardware worker carrier (S7 slice 2, design D2 / open question 9).

Each scenario ends by letting the interpreter exit, with the worker thread in the state the scenario names, and
the parent records the process exit code. Run it by hand to see the table:

    python tests/hw_exit_experiment.py all

`tests/test_hw_exit.py` runs only the `clean` scenario and asserts exit code 0; the others are measurements, not
promises (they differ by Qt/PySide version and operating system, and were measured on Linux only).

Scenarios:
  clean                    connect, one command, disconnect, `service.shutdown()`, exit
  idle_no_shutdown         connected, worker idle in `take()`, exit with NO shutdown
  blocked_no_shutdown      worker blocked inside a held fake read, exit with NO shutdown
  blocked_orphaned         as above, `shutdown(0)` first (join times out, worker parked in `_ORPHANS`), exit
  blocked_orphan_terminated  as blocked_orphaned, plus an atexit hook that terminate()s and joins parked workers
  blocked_then_released    worker blocked, released from another thread while `shutdown()` joins, exit
  blocked_daemon           the same loop under a daemon `threading.Thread` instead of QThread, exit blocked
"""
import os
import subprocess
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
SCENARIOS = ("clean", "idle_no_shutdown", "blocked_no_shutdown", "blocked_orphaned", "blocked_orphan_terminated",
             "blocked_then_released", "blocked_daemon")


def _scenario(name: str) -> None:
    sys.path.insert(0, HERE)
    from hwfakes import FakePort
    from PySide6.QtCore import QCoreApplication

    from tsmec import ostrich as ost
    from tsmec.hw import commands as C
    from tsmec.hw.service import HardwareService, Ticket
    from tsmec.hw.threaded import ThreadedExecutor
    from tsmec.hw.worker import HardwareWorker, run_loop

    app = QCoreApplication([])      # noqa: F841  (kept alive until exit, like the GUI's)
    if name in ("clean", "idle_no_shutdown"):
        svc = HardwareService(executor=ThreadedExecutor())
        assert isinstance(svc.run_blocking(C.Connect()), C.Connected)
        assert svc.run_blocking(C.GetBanks()) == C.BankState(0, 0)
        if name == "clean":
            svc.run_blocking(C.Disconnect())
            assert svc.shutdown(30_000)
        print("ready", flush=True)
        return

    port = FakePort()
    worker = HardwareWorker()
    worker.device_session.device = ost.Ostrich(port)
    if name == "blocked_daemon":
        threading.Thread(target=run_loop, args=(worker,), daemon=True).start()
    else:
        worker.start()
    port.hold()
    worker.submit(Ticket(1, C.GetBanks(rw=False)), C.GetBanks(rw=False), 0)
    assert port.reached.wait(60), "the worker never reached the held read"
    if name == "blocked_orphaned":
        assert worker.shutdown(0) is False
    elif name == "blocked_orphan_terminated":
        import atexit

        from tsmec.hw import worker as W
        assert worker.shutdown(0) is False
        atexit.register(lambda: [(w.terminate(), w.wait(5000)) for w in list(W._ORPHANS)])
    elif name == "blocked_then_released":
        threading.Thread(target=port.release, daemon=True).start()
        assert worker.shutdown(30_000) is True
    print("ready", flush=True)


def run(name: str, timeout: float = 120.0) -> subprocess.CompletedProcess:
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    return subprocess.run([sys.executable, os.path.abspath(__file__), name], env=env, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=timeout)


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in SCENARIOS + ("all",):
        sys.exit(f"usage: hw_exit_experiment.py {{{'|'.join(SCENARIOS)}|all}}")
    if sys.argv[1] == "all":
        for n in SCENARIOS:
            p = run(n)
            tail = (p.stderr.strip().splitlines() or [""])[-1][:100]
            print(f"{n:24} exit code {p.returncode:4}  {'ready' if 'ready' in p.stdout else 'NOT READY'}  {tail}")
    else:
        _scenario(sys.argv[1])
