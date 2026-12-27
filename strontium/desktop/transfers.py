"""Uploads and downloads, with progress, pause and cancel."""

from __future__ import annotations

import logging
import os
import shutil
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QProgressBar,
    QVBoxLayout,
    QWidget,
)

from strontium.client.api import ApiError, Cancelled, CloudClient, put_in_place

from . import theme
from .config import config_dir
from .tasks import message_of, run
from .widgets import Elided, button, icon_button, icon_label, label, row, scrolling, size_text

CLOSE_AFTER = 3000  # milliseconds that a finished transfer stays
AT_ONCE = 3
ROOM_LEFT = 1_000_000_000  # bytes that the cache leaves free on the disk of this computer
log = logging.getLogger("strontium")


def cache_dir() -> Path:
    """Where downloads wait until they are finished."""
    path = config_dir() / "unfinished"
    path.mkdir(exist_ok=True)
    return path


def unused(path: Path, taken: set[Path] = frozenset()) -> Path:
    """The path, or one with (1) and so on in its name."""
    found, n = path, 0
    while found in taken or found.exists():
        n += 1
        found = path.with_name(f"{path.stem} ({n}){path.suffix}")
    return found


class Transfer(QObject):
    """target is a path on this computer for a download, and the id of a folder in the cloud for an upload."""

    changed = Signal()

    def __init__(self, name: str, work, uploading: bool, target: Path | str):
        super().__init__()
        self.name, self.work, self.uploading, self.target = name, work, uploading, target
        self.running = threading.Event()  # cleared while paused
        self.lock = threading.Lock()
        self.ready: tuple[Path, str] | None = None  # a finished download that couldn't be moved to its place, and its SHA-256
        self.reset()

    def reset(self) -> None:
        self.state, self.done, self.total, self.message, self.step = "waiting", 0, 0, "", ""
        self.settled = False  # from the last step on, the target stays as it is
        self.cancel = threading.Event()
        self.running.set()
        self.last, self.active, self.resumed = 0.0, 0.0, 0.0
        self.samples: deque[tuple[float, int]] = deque()  # the last seconds, for the speed

    @property
    def busy(self) -> bool:
        return self.state in ("busy", "waiting")

    @property
    def stopped(self) -> bool:
        return self.state == "error" and self.message == "Stopped"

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

    def settle(self) -> Path | str:
        """The work calls this when only the last step is left."""
        with self.lock:
            self.settled = True
            return self.target

    def change_target(self, target: Path | str) -> bool:
        """False when it's too late."""
        with self.lock:
            if self.state == "done" or (self.busy and self.settled):
                return False
            self.target = target
            return True

    def say(self, step: str) -> None:
        if step != self.step:
            self.step = step
            self.changed.emit()

    def forget(self) -> None:
        """Remove what was kept for another try."""
        if self.ready:
            self.ready[0].unlink(missing_ok=True)
            self.ready = None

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
        before = self.done
        self.running.wait()
        if self.cancel.is_set():
            raise Cancelled
        with self.lock:  # an upload also reports from the thread that asks what has arrived
            if self.done != before and self.done > done:
                return  # it went on while this one waited
            self.done, self.total = done, total
            now = time.monotonic()
            if now - self.last < 0.1 and done < total:
                return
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
            self.forget()
            self.state, self.message = "error", "Stopped"
        except Exception as e:
            if not isinstance(e, (ApiError, OSError)):
                log.exception("a transfer failed")
            self.state, self.message = "error", message_of(e)
        self._clock(False)
        what, how = "Upload" if self.uploading else "Download", self.message or f"done, {size_text(self.done)}"
        log.info("%s of %s: %s, after %s", what, self.name, how, duration(self.seconds))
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
    change = Signal()

    def __init__(self, transfer: Transfer, is_open: bool):
        super().__init__()
        self.setObjectName("transfer")
        self.transfer, self.is_open = transfer, is_open
        self.leaving = False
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
        names = ["Status", "Uploaded" if transfer.uploading else "Downloaded", "Speed", "Time left", "Running for", "Goes to" if transfer.uploading else "Saves to"]
        for n, name in enumerate(names):
            value = self.values[name] = Elided()
            value.setAccessibleName(name)
            grid.addWidget(label(name, "muted"), n, 0)
            grid.addWidget(value, n, 1)
        self.where = ""  # the cloud folder of an upload, in words
        self.move_to = button("Change", self.change.emit, "link")
        self.move_to.setToolTip("Choose another folder. What is already transferred isn't lost.")
        grid.addWidget(self.move_to, len(names) - 1, 2)
        self.big_pause = button("Pause", self._pause, icon="pause")
        self.big_stop = button("Stop", self._stop, "danger", "stop")
        self.retry = button("Try again", self.again.emit, icon="restore")
        self.show_file = button("Open its folder", self._show, icon="folder")
        grid.addLayout(row(self.big_pause, self.big_stop, self.retry, self.show_file, "stretch"), len(names), 0, 1, 3)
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
        if t.step:
            return t.step
        if t.total and t.done >= t.total:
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
        self.show_file.setVisible(t.state == "done" and not t.uploading)
        self.move_to.setVisible(t.state != "done" and not (t.busy and t.settled))
        self.fold.setIcon(theme.icon("up" if self.is_open else "down", "muted"))
        self.fold.setToolTip("Hide details" if self.is_open else "Details")
        self.facts.setVisible(self.is_open)
        failed = t.state == "error" and not t.stopped
        self.text.setWordWrap(failed)  # what went wrong can take a few lines, so the details don't repeat it
        self.text.setVisible(not self.is_open or failed)
        self.text.setText(", ".join(p for p in (amount, status if t.step not in ("", "Uploading") else speed or status) if p) if t.state == "busy" and t.done else status)
        look = "error" if t.state == "error" else "muted"
        if self.text.property("look") != look:
            self.text.setProperty("look", look)
            self.text.style().unpolish(self.text)
            self.text.style().polish(self.text)
        if self.is_open:
            shown = ["Not finished" if failed else status, f"{amount} ({int(100 * part)}%)" if t.total else amount, speed or "–", left or "–", duration(t.seconds)]
            for value, text in zip(self.values.values(), [*shown, self.where if t.uploading else str(t.target)], strict=True):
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
        self.places: dict[str, str] = {}  # cloud folders in words, by id
        self.pick_folder: Callable[[Callable[[str], None]], None] = lambda done: None  # the window sets it
        self.toast: Callable[[str], None] = lambda text: None
        for old in cache_dir().glob("*.part"):  # left by an app that was stopped halfway
            if time.time() - old.stat().st_mtime > 86400:
                old.unlink(missing_ok=True)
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
        self.hide()

    @property
    def busy(self) -> bool:
        return any(t.busy for t in self.items)

    def _close(self) -> None:
        for r in self.rows:
            r.transfer.forget()
            r.deleteLater()
        self.items.clear()
        self.places.clear()
        self.rows.clear()
        self.tick.stop()
        self.hide()
        self.moved.emit()

    def _remove(self, line: TransferRow) -> None:
        if line not in self.rows:
            return
        line.transfer.forget()
        self.items.remove(line.transfer)
        self.rows.remove(line)
        self.column.removeWidget(line)
        line.hide()
        line.deleteLater()
        self._draw()

    def _shrink(self) -> None:
        self.scroll.setVisible(self.scroll.isHidden())
        self._fit()

    def add(self, name: str, work, uploading: bool, target: Path | str) -> None:
        """A download opens with its details. They replace those of the one before."""
        transfer = Transfer(name, work, uploading, target)
        if not uploading:
            for r in self.rows:
                r.open_details(False)
            self.scroll.show()
        shown = TransferRow(transfer, not uploading)
        shown.resized.connect(self._fit)
        shown.again.connect(lambda: (transfer.reset(), self._pump()))
        shown.change.connect(lambda: self._change(shown))
        self.items.append(transfer)
        self.rows.append(shown)
        self.column.insertWidget(self.column.count() - 1, shown)
        transfer.changed.connect(self._changed)
        if uploading:
            self._find_place(shown)
        self._pump()

    def _find_place(self, line: TransferRow) -> None:
        """Puts the path of a cloud folder in words."""
        folder = line.transfer.target
        line.where = self.places.get(folder, "")
        if folder in self.places:
            return
        self.places[folder] = ""  # so that a hundred files for one folder ask once

        def show(path: str) -> None:
            self.places[folder] = path
            for r in self.rows:
                if r.transfer.target == folder:
                    r.where = path
                    r.draw()

        run(self, lambda: " / ".join(p["name"] for p in self.client.get(f"/nodes/{folder}")["path"]), show)

    def _change(self, line: TransferRow) -> None:
        t = line.transfer

        def use(target: Path | str) -> None:
            if line not in self.rows or not t.change_target(target):
                self.toast("It was already finished, so it stayed in the first folder.")
                return
            if t.uploading:
                self._find_place(line)
            elif t.ready and not t.busy:  # it only has to be moved
                t.reset()
                self._pump()
            self._draw()

        if t.uploading:
            self.pick_folder(use)
            return
        path, _ = QFileDialog.getSaveFileName(self.window(), "Save as", str(t.target))
        if path:
            use(Path(path))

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
        """What was stopped goes away at once, and what is done a moment later. What failed stays until someone has seen it."""
        for r in self.rows:
            if r.transfer.stopped:
                self._remove(r)  # draws the others
                return
        if not self.rows:
            self._close()
            return
        for r in self.rows:
            r.draw()
            if r.transfer.state == "done" and not r.leaving:
                r.leaving = True
                QTimer.singleShot(CLOSE_AFTER, r, lambda r=r: self._remove(r))
        left = sum(t.busy for t in self.items)
        failed = any(t.state == "error" for t in self.items)
        self.title.setText(f"{left} left" if left else "Not everything worked" if failed else "Transfers finished")
        self.shut.setVisible(not left)
        self.tick.start() if left else self.tick.stop()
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
            if not t.busy:
                t.forget()

    # ---- what can be transferred ----------------------------------------------

    def upload(self, path: Path, parent_id: str) -> None:
        def work(t: Transfer) -> None:
            common = {"parent_id": t.target, "progress": t.progress, "cancel": t.cancel, "place": t.settle}
            if path.is_dir():
                self.client.upload_folder(path, say=t.say, **common)
            else:
                self.client.upload(path, **common)

        self.add(path.name, work, True, parent_id)

    def download(self, nodes: list[dict], target: Path, keep: bool = False) -> None:
        """keep: nobody was asked about the name, so a file that has it already stays, and this one gets a number."""
        if len(nodes) == 1 and nodes[0]["kind"] == "file":
            self.fetch(f"/nodes/{nodes[0]['id']}/content", target, keep, sha256=nodes[0]["sha256"])
        else:
            self.fetch("/zip", target, keep, ids=",".join(n["id"] for n in nodes))

    def fetch(self, url: str, target: Path, keep: bool = False, **params) -> None:
        """Download to the cache, and move it to its place when it's complete."""
        if keep:
            target = unused(target, {t.target for t in self.items if not t.uploading and t.state != "done"})

        def work(t: Transfer) -> None:
            def choose(size: int) -> Path:
                cache, name = cache_dir(), f"{uuid.uuid4().hex}.part"
                if shutil.disk_usage(cache).free > size + ROOM_LEFT:
                    return cache / name
                return t.target.with_name(f".strontium-{os.getpid()}-{name}")  # it may only fit on the other disk

            if not (t.ready and t.ready[0].exists()):
                t.ready = self.client.fetch(url, choose, progress=t.progress, cancel=t.cancel, **params)
            t.say("Moving it to its folder")
            place = t.settle()
            if keep and place == target:
                place = t.target = unused(place)  # another program may have taken the name in the meantime
            put_in_place(t.ready[0], place, t.ready[1], t.progress, t.cancel)
            t.ready = None

        self.add(target.name, work, False, target)
