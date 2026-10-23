"""Child process of tests/test_hw_threaded_exit.py: the real window, threaded (TSMEC_HW_THREADED=1), connected to the
simulator, then one way of leaving. The parent records the exit code: a worker QThread still running when the
interpreter exits aborts the process (SIGABRT, 134 on Linux). Opens no real port and touches no hardware.

    python tests/hw_gui_exit_case.py CASE

CASE: close         the window is closed (closeEvent), then the script ends
      close-raises  closeEvent fails early (injected), then the script ends
      quit          QApplication.quit() through the event loop, the window never closed
      delete        deleteLater() on the window, never closed
      end           the script just ends after the connect
      panic         PANIC through the worker (S7 slice 4b), then the window is closed
      panic-end     PANIC through the worker, then the script just ends (the window is never closed)
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def main(case: str) -> None:
    for key in ("TSMEC_SETTINGS", "TSMEC_REPORTS"):            # the parent points these at a temp dir
        assert os.environ.get(key), f"{key} must be set so no real settings are touched"
    os.environ.update(TSMEC_HW_THREADED="1", TSMEC_KEEPAWAKE="0", TSMEC_PORTWATCH="0", QT_QPA_PLATFORM="offscreen")
    sys.path.insert(0, HERE)
    from hwqt import wait_for
    from PySide6.QtCore import QCoreApplication, QEvent, QTimer
    from PySide6.QtWidgets import QApplication

    app = QApplication([])
    from tsmec.app.main import MainWindow
    w = MainWindow()
    assert w._threaded and w._ostrich_open("")
    wait_for((w.hw.result, w.hw.failed), lambda: w._hw_connected())
    print("connected", flush=True)
    if case in ("panic", "panic-end"):
        w.ostrich_panic("exit case")
        wait_for((w.hw.result, w.hw.failed), lambda: w.panicked)
        print("panicked", flush=True)
        if case == "panic":
            w.close()
    elif case == "close":
        w.close()
    elif case == "close-raises":
        def boom():
            raise RuntimeError("injected: _save_window failed")
        w._save_window = boom
        try:
            w.close()
        except RuntimeError as e:
            print("closeEvent raised:", e, flush=True)
    elif case == "quit":
        QTimer.singleShot(0, app.quit)
        app.exec()
    elif case == "delete":
        w.deleteLater()
        app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
    elif case not in ("end", "panic-end"):
        raise SystemExit(f"unknown case {case!r}")
    print("script end", flush=True)


if __name__ == "__main__":
    main(sys.argv[1])
