"""Busy status widget for the optional threaded hardware worker."""
from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QProgressBar, QPushButton, QWidget


class HardwareBusyWidget(QWidget):
    """A compact, explicit status-bar view of one hardware operation.

    The worker owns cancellation.  The widget only emits a request, and the
    window decides whether the current command can safely be abandoned.
    """

    abandon_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.status_label = QLabel()
        self.status_label.setObjectName("hardware_busy_status")
        self.progress = QProgressBar()
        self.progress.setObjectName("hardware_busy_progress")
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.setFixedWidth(120)
        self.abandon = QPushButton("Abandon")
        self.abandon.setObjectName("hardware_busy_abandon")
        self.abandon.setToolTip("Abandon the running hardware operation and disconnect")
        self.abandon.clicked.connect(self.abandon_requested)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 0, 6, 0)
        layout.setSpacing(6)
        layout.addWidget(self.status_label)
        layout.addWidget(self.progress)
        layout.addWidget(self.abandon)
        self.clear()

    @property
    def label(self) -> QLabel:
        return self.status_label

    @property
    def cancel_button(self) -> QPushButton:
        """Compatibility name for tests and callers that call the action Cancel."""
        return self.abandon

    def set_busy(self, text: str, cancellable: bool) -> None:
        self.status_label.setText(text)
        self.progress.setValue(0)
        self.progress.setRange(0, 0)
        self.abandon.setVisible(bool(cancellable))
        self.setVisible(True)

    def set_progress(self, done: int, total: int, text: str) -> None:
        if text:
            self.status_label.setText(text)
        if total > 0:
            self.progress.setRange(0, total)
            self.progress.setValue(max(0, min(done, total)))
            self.progress.setTextVisible(False)
        else:
            self.progress.setRange(0, 0)

    def clear(self) -> None:
        self.status_label.clear()
        self.progress.setRange(0, 0)
        self.progress.setValue(0)
        self.abandon.setVisible(False)
        self.setVisible(False)


BusyWidget = HardwareBusyWidget
