"""Runs slow work in the background and hands the result back to the window."""

from __future__ import annotations

import logging
from collections.abc import Callable

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal, Slot
from shiboken6 import isValid

from strontium.apps import BadPackage
from strontium.client.api import ApiError, Cancelled

log = logging.getLogger("strontium")


class _Delivery(QObject):
    done = Signal(object, object)
    pending: set[_Delivery] = set()

    def __init__(self, owner: QObject, ok: Callable | None, failed: Callable | None):
        super().__init__()
        self.owner, self.ok, self.failed = owner, ok, failed
        # A bound slot of an object in the main thread, so callbacks may touch widgets.
        self.done.connect(self.deliver, Qt.ConnectionType.QueuedConnection)
        self.pending.add(self)

    @Slot(object, object)
    def deliver(self, result, error) -> None:
        self.pending.discard(self)
        if not isValid(self.owner):
            return  # its window was closed in the meantime
        if error is None:
            if self.ok:
                self.ok(result)
        elif self.failed:
            self.failed(error)


class _Work(QRunnable):
    def __init__(self, work: Callable, delivery: _Delivery):
        super().__init__()
        self.work, self.delivery = work, delivery

    def run(self) -> None:
        try:
            result, error = self.work(), None
        except Exception as e:
            if isinstance(e, (ApiError, BadPackage, Cancelled, OSError)):
                log.info("%s", message_of(e))
            else:
                log.exception("background work failed")
            result, error = None, e
        try:
            self.delivery.done.emit(result, error)
        except RuntimeError:
            pass  # the app is closing


def run(owner: QObject, work: Callable, ok: Callable | None = None, failed: Callable | None = None) -> None:
    QThreadPool.globalInstance().start(_Work(work, _Delivery(owner, ok, failed)))


def message_of(error: Exception) -> str:
    if isinstance(error, ApiError):
        return error.message
    if isinstance(error, OSError):
        return error.strerror or str(error)
    return str(error) or "Something went wrong."
