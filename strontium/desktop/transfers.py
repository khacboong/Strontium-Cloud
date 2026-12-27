"""Uploads and downloads, with progress, pause and cancel."""

from __future__ import annotations

import threading
import time
from collections import deque
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QProgressBar,
    QVBoxLayout,
    QWidget,
)

from strontium.client.api import Cancelled, CloudClient

from . import theme
from .tasks import message_of
from .widgets import Elided, button, icon_button, icon_label, label, row, scrolling, size_text

CLOSE_AFTER = 3000  # milliseconds
AT_ONCE = 3


class Transfer(QObject):
    changed = Signal()

    def __init__(self, name: str, work, uploading: bool, target: Path | None = None):
        super().__init__()
        self.name, self.work, self.uploading, self.target = name, work, uploading, target
        self.running = threading.Event()  # cleared while paused
        self.reset()

    def reset(self) -> None:
        self.state, self.done, self.total, self.message = "waiting", 0, 0, ""
        self.cancel = threading.Event()
        self.running.set()
        self.last, self.active, self.resumed = 0.0, 0.0, 0.0
        self.samples: deque[tuple[float, int]] = deque()  # the last seconds, for the speed

    @property
    def busy(self) -> bool:
        return self.state in ("busy", "waiting")

    @property
    def paused(self) -> bool:
        return self.busy and not self.running.is_set()

    @property
    def speed(self) -> float:
        samples = list(self.samples)
        if len(samples) < 2 or time.monotonic() - samples[-1][0] > 5:
            return 0
        return (samples[-1][1] - samples[0][1]) / max(samples[-1][0] - samples[0][0], 0.001)

    @property
    def seconds(self) -> float:
        """How long it has been running, without the pauses."""
        return self.active + (time.monotonic() - self.resumed if self.resumed else 0)

    def _clock(self, on: bool) -> None:
        self.active, self.resumed = self.seconds, time.monotonic() if on else 0.0

    def pause(self, on: bool) -> None:
        if self.paused != on and self.busy:
            self.running.clear() if on else self.running.set()
            if self.state == "busy":
                self._clock(not on)
            self.samples.clear()

    def stop(self) -> None:
        self.cancel.set()
        self.running.set()

    def progress(self, done: int, total: int) -> None:
        self.done, self.total = done, total
        self.running.wait()
        if self.cancel.is_set():
            raise Cancelled
        now = time.monotonic()
        if now - self.last > 0.1 or done >= total:
            self.last = now
            self.samples.append((now, done))
            while now - self.samples[0][0] > 4:
                self.samples.popleft()
            self.changed.emit()

    def run(self) -> None:
        self._clock(True)
        try:
            self.work(self)
            self.state = "done"
        except Cancelled:
            self.state, self.message = "error", "Stopped"
        except Exception as e:
            self.state, self.message = "error", message_of(e)
        self._clock(False)
        self.changed.emit()


def duration(seconds: float) -> str:
    seconds = round(seconds)
    if seconds < 60:
        return f"{seconds} s"
    if seconds < 3600:
        return f"{seconds // 60} min {seconds % 60} s"
    return f"{seconds // 3600} h {seconds % 3600 // 60} min"


class TransferRow(QFrame):
    """One line for a transfer. A click opens its details."""

    resized = Signal()
    again = Signal()

    def __init__(self, transfer: Transfer, is_open: bool):
        super().__init__()
        self.setObjectName("transfer")
        self.transfer, self.is_open = transfer, is_open
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setRange(0, 1000)
        self.text = label("", "muted")
        self.percent = label("", "strong")
        self.pause = icon_button("pause", "Pause", self._pause)
        self.stop = icon_button("stop", "Stop", self._stop)
        self.fold = icon_button("down", "Details", self._fold)
        top = row(icon_label("upload" if transfer.uploading else "download"), (Elided(transfer.name), 1), self.percent, self.pause, self.stop, self.fold, gap=4)
        self.facts = QWidget()
        grid = QGridLayout(self.facts)
        grid.setContentsMargins(0, 4, 0, 2)
        grid.setVerticalSpacing(6)
        grid.setHorizontalSpacing(14)
        grid.setColumnStretch(1, 1)
        self.values = {}
        names = ["Status", "Uploaded" if transfer.uploading else "Downloaded", "Speed", "Time left", "Running for"] + (["Saved in"] if transfer.target else [])
        for n, name in enumerate(names):
            value = self.values[name] = Elided()
            value.setAccessibleName(name)
            grid.addWidget(label(name, "muted"), n, 0)
            grid.addWidget(value, n, 1)
        self.big_pause = button("Pause", self._pause, icon="pause")
        self.big_stop = button("Stop", self._stop, "danger", "stop")
        self.retry = button("Try again", self.again.emit, icon="restore")
        self.show_file = button("Open its folder", self._show, icon="folder")
        grid.addLayout(row(self.big_pause, self.big_stop, self.retry, self.show_file, "stretch"), len(names), 0, 1, 2)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 6, 4, 8)
        layout.setSpacing(4)
        layout.addLayout(top)
        layout.addWidget(self.bar)
        layout.addWidget(self.text)
        layout.addWidget(self.facts)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.draw()

    def mouseReleaseEvent(self, event) -> None:
        if self.rect().contains(event.position().toPoint()):
            self._fold()

    def _fold(self) -> None:
        self.open_details(not self.is_open)

    def open_details(self, on: bool) -> None:
        self.is_open = on
        self.draw()
        self.resized.emit()

    def _pause(self) -> None:
        self.transfer.pause(not self.transfer.paused)
        self.draw()

    def _stop(self) -> None:
        if self.transfer.state == "waiting":
            self.transfer.state, self.transfer.message = "error", "Stopped"
            self.transfer.changed.emit()
        else:
            self.transfer.stop()

    def _show(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.transfer.target.parent)))

    def status(self) -> str:
        t = self.transfer
        if t.state in ("done", "error"):
            return "Done and checked" if t.state == "done" else t.message
        if t.cancel.is_set():
            return "Stopping"
        if t.paused:
            return "Paused"
        if t.state == "waiting":
            return "Waiting for the others"
        if t.total and t.done >= t.total * (0.95 if t.uploading else 1):
            return "Checking on the server" if t.uploading else "Checking the file"
        return ("Uploading" if t.uploading else "Downloading") if t.total or t.done else "Starting"

    def draw(self) -> None:
        t, status = self.transfer, self.status()
        moving = t.state == "busy" and not t.paused
        part = min(1.0, t.done / t.total) if t.total else 1.0 if t.state == "done" else 0.0
        amount = f"{size_text(t.done)} of {size_text(t.total)}" if t.total else size_text(t.done)
        speed = f"{size_text(t.speed)}/s" if moving and t.speed else ""
        left = duration((t.total - t.done) / t.speed) if moving and t.speed and t.total > t.done else ""
        self.bar.setVisible(t.busy or self.is_open)
        self.bar.setValue(int(1000 * part))
        self.percent.setText(f"{int(100 * part)}%" if t.total or t.state == "done" else "")
        for one in (self.pause, self.big_pause):
            one.setIcon(theme.icon("play" if t.paused else "pause", "muted" if one is self.pause else "text"))
            one.setToolTip("Resume" if t.paused else "Pause")
            one.setAccessibleName(one.toolTip())
        self.big_pause.setText("Resume" if t.paused else "Pause")
        for one in (self.pause, self.stop):
            one.setVisible(t.busy and not self.is_open)
        for one in (self.big_pause, self.big_stop):
            one.setVisible(t.busy)
        self.retry.setVisible(t.state == "error")
        self.show_file.setVisible(t.state == "done" and t.target is not None)
        self.fold.setIcon(theme.icon("up" if self.is_open else "down", "muted"))
        self.fold.setToolTip("Hide details" if self.is_open else "Details")
        self.facts.setVisible(self.is_open)
        self.text.setVisible(not self.is_open)
        self.text.setText(", ".join(p for p in (amount, speed or status) if p) if t.state == "busy" and t.done else status)
        look = "error" if t.state == "error" else "muted"
        if self.text.property("look") != look:
            self.text.setProperty("look", look)
            self.text.style().unpolish(self.text)
            self.text.style().polish(self.text)
        if self.is_open:
            shown = [status, f"{amount} ({int(100 * part)}%)" if t.total else amount, speed or "–", left or "–", duration(t.seconds)]
            for value, text in zip(self.values.values(), shown + ([str(t.target.parent)] if t.target else []), strict=True):
                value.setText(text)


class Transfers(QFrame):
    """The panel in the corner of the window."""

    moved = Signal()  # the panel appeared, moved or went away
    finished = Signal()  # everything is done, so the list of files may have changed

    def __init__(self, parent: QWidget, client: CloudClient):
        super().__init__(parent)
        self.setObjectName("transfers")
        self.client = client
        self.items: list[Transfer] = []
        self.rows: list[TransferRow] = []
        self.title = label("", "strong")
        self.shut = icon_button("close", "Close", self._close)
        self.small = icon_button("down", "Make smaller", self._shrink)
        head = QHBoxLayout()
        head.setContentsMargins(14, 6, 6, 0)
        head.addWidget(self.title, 1)
        head.addWidget(self.small)
        head.addWidget(self.shut)
        self.body = body = QWidget()
        self.column = QVBoxLayout(body)
        self.column.setSpacing(0)
        self.column.setContentsMargins(10, 0, 10, 8)
        self.column.addStretch(1)
        self.scroll = scroll = scrolling(body)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.addLayout(head)
        layout.addWidget(scroll)
        self.setFixedWidth(400)
        self.tick = QTimer(self, interval=1000)  # the time and the speed also change while nothing arrives
        self.tick.timeout.connect(self._draw)
        self.closing = QTimer(self, interval=CLOSE_AFTER, singleShot=True)
        self.closing.timeout.connect(self._close_unless_used)
        self.hide()

    def _close_unless_used(self) -> None:
        self.closing.start() if self.underMouse() else self._close()

    @property
    def busy(self) -> bool:
        return any(t.busy for t in self.items)

    def _close(self) -> None:
        for r in self.rows:
            r.deleteLater()
        self.closing.stop()
        self.items.clear()
        self.rows.clear()
        self.tick.stop()
        self.hide()
        self.moved.emit()

    def _shrink(self) -> None:
        self.scroll.setVisible(self.scroll.isHidden())
        self._fit()

    def add(self, name: str, work, uploading: bool, target: Path | None = None) -> None:
        """A download opens with its details. They replace those of the one before."""
        transfer = Transfer(name, work, uploading, target)
        if not uploading:
            for r in self.rows:
                r.open_details(False)
            self.scroll.show()
        shown = TransferRow(transfer, not uploading)
        shown.resized.connect(self._fit)
        shown.again.connect(lambda: (transfer.reset(), self._pump()))
        self.items.append(transfer)
        self.rows.append(shown)
        self.column.insertWidget(self.column.count() - 1, shown)
        transfer.changed.connect(self._changed)
        self._pump()

    def _pump(self) -> None:
        for t in self.items:
            if sum(x.state == "busy" for x in self.items) >= AT_ONCE:
                break
            if t.state == "waiting" and not t.paused:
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
        left = sum(t.busy for t in self.items)
        self.title.setText(f"{left} of {len(self.items)} left" if left else "Transfers finished")
        self.shut.setVisible(not left)
        self.tick.start() if left else self.tick.stop()
        # When everything is finished, the panel goes away by itself. After an error it stays.
        if left or any(t.state == "error" and t.message != "Stopped" for t in self.items):
            self.closing.stop()
        elif not self.closing.isActive():
            self.closing.start()
        self.show()
        self._fit()
        self.raise_()

    def _fit(self) -> None:
        self.small.setIcon(theme.icon("up" if self.scroll.isHidden() else "down", "muted"))
        self.small.setToolTip("Show transfers" if self.scroll.isHidden() else "Make smaller")
        self.body.layout().activate()
        room = 0 if self.scroll.isHidden() else self.body.sizeHint().height()
        self.setFixedHeight(min(48 + room, max(150, self.parentWidget().height() - 60), 460))
        self.place()

    def place(self) -> None:
        area = self.parentWidget().rect()
        self.move(area.right() - self.width() - 18, area.bottom() - self.height() - 14)
        self.moved.emit()

    def stop_all(self) -> None:
        for t in self.items:
            t.stop()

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
        self.add(target.name, work, False, target)
