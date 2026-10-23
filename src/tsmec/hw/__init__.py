"""Hardware access for the GUI: one service, one command vocabulary, one place that owns the device.

S7 slice 1 (docs/design/s7-hardware-worker.md): commands run inline on the calling thread by default, and the
service, the command vocabulary and the session start no thread. The threaded carrier (`queue.py`, `worker.py`,
`threaded.py`, slices 2 and 3) is selected by the window only behind `TSMEC_HW_THREADED=1` (slice 4a, experimental).
"""
