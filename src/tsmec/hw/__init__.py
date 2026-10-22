"""Hardware access for the GUI: one service, one command vocabulary, one place that owns the device.

S7 slice 1 (docs/design/s7-hardware-worker.md): commands run inline on the calling thread. Nothing here
starts a thread; the interface is shaped so a worker can take over later.
"""
