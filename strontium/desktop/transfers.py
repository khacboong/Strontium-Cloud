"""Uploads and downloads, with progress, pause and cancel."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QProgressBar, QScrollArea, QVBoxLayout, QWidget

from strontium.client.api import Cancelled, CloudClient

from .tasks import message_of
from .widgets import Elided, icon_button, label, size_text

AT_ONCE = 3


class Transfer(QObject):
    changed = Signal()

    def __init__(self, name: str, work, uploading: bool):
        super().__init__()
        self.name, self.work, self.uploading = name, work, uploading
        self.state, self.done, self.total, self.message = "waiting", 0, 0, ""
        self.cancel = threading.Event()
        self.running = threading.Event()  # cleared while paused
        self.running.set()
        self.last = 0.0

    def progress(self, done: int, total: int) -> None:
        while not self.running.wait(0.3):
            if self.cancel.is_set():
                break
        if self.cancel.is_set():
            raise Cancelled
        self.done, self.total = done, total
        if time.monotonic() - self.last > 0.1:
            self.last = time.monotonic()
            self.changed.emit()

    def run(self) -> None:
        try:
            self.work(self)
            self.state = "done"
        except Cancelled:
            self.state, self.message = "error", "Cancelled"
        except Exception as e:
            self.state, self.message = "error", message_of(e)
        self.changed.emit()


class TransferRow(QWidget):
    def __init__(self, transfer: Transfer):
        super().__init__()
        self.transfer = transfer
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setRange(0, 1000)
        self.text = label("", "muted")
        self.pause = icon_button("pause", "Pause", self._pause)
        self.cancel = icon_button("close", "Cancel", self._cancel)
        top = QHBoxLayout()
        top.setSpacing(2)
        top.addWidget(Elided(transfer.name), 1)
        top.addWidget(self.pause)
        top.addWidget(self.cancel)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 2, 4, 6)
        layout.setSpacing(3)
        layout.addLayout(top)
        layout.addWidget(self.bar)
        layout.addWidget(self.text)
        self.draw()

    def _pause(self) -> None:
        t = self.transfer
        t.running.clear() if t.running.is_set() else t.running.set()
        self.draw()

    def _cancel(self) -> None:
        self.transfer.cancel.set()
        self.transfer.running.set()
        self.text.setText("Stopping…")

    def draw(self) -> None:
        t = self.transfer
        busy = t.state in ("busy", "waiting")
        paused = not t.running.is_set()
        self.bar.setVisible(busy)
        self.bar.setValue(int(1000 * t.done / t.total) if t.total else 0)
        self.pause.setVisible(busy)
        self.cancel.setVisible(busy)
        self.pause.setToolTip("Continue" if paused else "Pause")
        if t.state == "waiting":
            text = "Waiting"
        elif t.state == "done":
            text = "Done and checked"
        elif t.state == "error":
            text = t.message
        elif paused:
            text = "Paused"
        elif t.uploading and t.total and t.done >= t.total * 0.95:
            text = "Checking on the server"
        else:
            text = f"{size_text(t.done)} of {size_text(t.total)}" if t.total else "Starting"
        self.text.setText(text)
        self.text.setProperty("look", "error" if t.state == "error" else "muted")
        self.text.style().unpolish(self.text)
        self.text.style().polish(self.text)


class Transfers(QFrame):
    """The panel in the corner of the window."""

    finished = Signal()  # everything is done, so the list of files may have changed

    def __init__(self, parent: QWidget, client: CloudClient):
        super().__init__(parent)
        self.setObjectName("transfers")
        self.client = client
        self.items: list[Transfer] = []
        self.rows: list[TransferRow] = []
        self.title = label("", "strong")
        self.shut = icon_button("close", "Close", self._close)
        head = QHBoxLayout()
        head.setContentsMargins(14, 6, 6, 0)
        head.addWidget(self.title, 1)
        head.addWidget(self.shut)
        body = QWidget()
        self.column = QVBoxLayout(body)
        self.column.setContentsMargins(10, 0, 10, 8)
        self.column.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(body)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.addLayout(head)
        layout.addWidget(scroll)
        self.setFixedWidth(360)
        self.hide()

    @property
    def busy(self) -> bool:
        return any(t.state in ("busy", "waiting") for t in self.items)

    def _close(self) -> None:
        for r in self.rows:
            r.deleteLater()
        self.items.clear()
        self.rows.clear()
        self.hide()

    def add(self, name: str, work, uploading: bool) -> None:
        transfer = Transfer(name, work, uploading)
        shown = TransferRow(transfer)
        self.items.append(transfer)
        self.rows.append(shown)
        self.column.insertWidget(self.column.count() - 1, shown)
        transfer.changed.connect(self._changed)
        self._pump()

    def _pump(self) -> None:
        for t in self.items:
            if sum(x.state == "busy" for x in self.items) >= AT_ONCE:
                break
            if t.state == "waiting":
                t.state = "busy"
                threading.Thread(target=t.run, daemon=True, name="transfer").start()
        self._draw()

    def _changed(self) -> None:
        was_busy = any(t.state == "waiting" for t in self.items)
        self._pump()
        if not self.busy and not was_busy:
            self.finished.emit()

    def _draw(self) -> None:
        for r in self.rows:
            r.draw()
        left = sum(t.state in ("busy", "waiting") for t in self.items)
        self.title.setText(f"{left} of {len(self.items)} left" if left else "Transfers finished")
        self.shut.setVisible(not left)
        self.setFixedHeight(min(320, 50 + 76 * len(self.items)))
        self.place()
        self.show()
        self.raise_()

    def place(self) -> None:
        area = self.parentWidget().rect()
        self.move(area.right() - self.width() - 18, area.bottom() - self.height() - 14)

    def stop_all(self) -> None:
        for t in self.items:
            t.cancel.set()
            t.running.set()

    # ---- what can be transferred ----------------------------------------------

    def upload(self, path: Path, parent_id: str) -> None:
        if path.is_dir():
            self.add(path.name, lambda t: self.client.upload_folder(path, parent_id, progress=t.progress, cancel=t.cancel), True)
        else:
            self.add(path.name, lambda t: self.client.upload(path, parent_id=parent_id, progress=t.progress, cancel=t.cancel), True)

    def download(self, nodes: list[dict], target: Path) -> None:
        if len(nodes) == 1 and nodes[0]["kind"] == "file":
            node = nodes[0]
            work = lambda t: self.client.download(f"/nodes/{node['id']}/content", target, sha256=node["sha256"], progress=t.progress, cancel=t.cancel)  # noqa: E731
        else:
            ids = ",".join(n["id"] for n in nodes)
            work = lambda t: self.client.download("/zip", target, ids=ids, progress=t.progress, cancel=t.cancel)  # noqa: E731
        self.add(target.name, work, False)
