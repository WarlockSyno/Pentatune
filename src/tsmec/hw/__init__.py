"""Hardware access for the GUI: one service, one command vocabulary, one place that owns the device.

S7 slice 1 (docs/design/s7-hardware-worker.md): the service and command vocabulary still support inline
execution, but the GUI selects the threaded carrier (`queue.py`, `worker.py`, `threaded.py`) by default (S7 slice 7).
Set `TSMEC_HW_THREADED=0`/`false`/`no`/`off` to keep the synchronous GUI path; the accepted true spellings are
`1`/`true`/`yes`/`on`.
"""
