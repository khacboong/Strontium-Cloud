"""The desktop half of live editing. Follows the same steps as LiveText in web/ot.js."""

from __future__ import annotations

import json
import secrets

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtNetwork import QNetworkRequest, QSslCertificate
from PySide6.QtWebSockets import QWebSocket

from strontium import ot
from strontium.client.api import AGENT, CloudClient


class LiveText(QObject):
    text_changed = Signal(object, bool)  # the operation to apply (None = everything), can edit
    people_changed = Signal(list)
    status_changed = Signal(str)
    closed = Signal(str)

    def __init__(self, client: CloudClient, node_id: str, parent: QObject | None = None):
        super().__init__(parent)
        self.client, self.node_id = client, node_id
        self.text: str | None = None
        self.synced = ""
        self.rev = 0
        self.flight: dict | None = None
        self.buffer: ot.Op | None = None
        self.you = ""
        self.done = False
        self.delay = 500
        self.socket = QWebSocket(parent=self)
        self.socket.textMessageReceived.connect(self._receive)
        self.socket.disconnected.connect(self._lost)
        self.socket.sslErrors.connect(self._check_certificate)
        self._open()

    @property
    def pending(self) -> bool:
        return bool(self.flight or self.buffer)

    def _open(self) -> None:
        if self.done:
            return
        url = self.client.base.replace("http", "ws", 1) + f"/api/live/{self.node_id}"
        request = QNetworkRequest(QUrl(url))
        request.setRawHeader(b"Authorization", f"Bearer {self.client.token}".encode())
        request.setRawHeader(b"User-Agent", AGENT.encode())
        request.setRawHeader(b"ngrok-skip-browser-warning", b"1")
        self.socket.open(request)

    def _check_certificate(self, errors) -> None:
        """Accept the certificate remembered for the home computer, and nothing else."""
        if self.client.cert and self.client.is_home:
            known = QSslCertificate.fromData(self.client.cert.encode())
            theirs = self.socket.sslConfiguration().peerCertificate()
            if known and theirs == known[0]:
                self.socket.ignoreSslErrors()

    def _lost(self) -> None:
        if self.done:
            return
        code = int(getattr(self.socket.closeCode(), "value", self.socket.closeCode()))
        if code in (4401, 4403):
            self.done = True
            self.closed.emit("You no longer have access to this document.")
            return
        self.status_changed.emit("Offline. Your changes are kept here and sent when the connection is back.")
        QTimer.singleShot(self.delay, self, self._open)
        self.delay = min(self.delay * 2, 15000)

    def close(self) -> None:
        self.done = True
        self.socket.close()

    def send(self, message: dict) -> None:
        if self.socket.isValid():
            self.socket.sendTextMessage(json.dumps(message))

    def edit(self, text: str) -> None:
        if self.text is None:
            return
        op = ot.diff(self.text, text)
        if ot.is_noop(op):
            return
        self.text = text
        self.status_changed.emit("Saving…")
        if self.flight:
            self.buffer = ot.compose(self.buffer, op) if self.buffer else op
        else:
            self._launch(op)

    def _launch(self, op: ot.Op) -> None:
        self.flight = {"op": op, "id": secrets.token_hex(8)}
        self.send({"t": "op", "rev": self.rev, "op": op, "id": self.flight["id"]})

    def _receive(self, raw: str) -> None:
        m = json.loads(raw)
        kind = m["t"]
        if kind == "init":
            self._init(m)
        elif kind in ("ack", "op"):
            if m["rev"] != self.rev + 1:
                self.send({"t": "resync"})
                return
            self.rev = m["rev"]
            if kind == "ack":
                if self.flight:
                    self.synced = ot.apply(self.synced, self.flight["op"])
                self.flight = None
                if self.buffer:
                    op, self.buffer = self.buffer, None
                    self._launch(op)
                return
            op = m["op"]
            self.synced = ot.apply(self.synced, op)
            if self.flight:
                op, self.flight["op"] = ot.transform(op, self.flight["op"])
            if self.buffer:
                op, self.buffer = ot.transform(op, self.buffer)
            self.text = ot.apply(self.text, op)
            self.text_changed.emit(op, True)
        elif kind == "people":
            self._people(m["people"])
        elif kind == "saved":
            if not self.pending:
                self.status_changed.emit("All changes saved")
        elif kind == "error":
            self.status_changed.emit(m["message"])
        elif kind == "fatal":
            self.done = True
            self.closed.emit(m["message"])

    def _init(self, m: dict) -> None:
        self.delay = 500
        self.you = m["you"]
        text, mine = m["text"], None
        old = self.text
        if old is not None:
            # Reconnected: put the changes the server hasn't seen on top of what it has now.
            if self.flight and self.flight["id"] in m["ids"]:
                self.synced = ot.apply(self.synced, self.flight["op"])
            _, mine = ot.transform(ot.diff(self.synced, m["text"]), ot.diff(self.synced, old))
            text = ot.apply(m["text"], mine)
        self.text, self.synced, self.rev = text, m["text"], m["rev"]
        self.flight = self.buffer = None
        self.text_changed.emit(None if old is None else ot.diff(old, text), m["can_edit"])
        self.status_changed.emit("All changes saved" if m["can_edit"] else "View only")
        self._people(m["people"])
        if mine and not ot.is_noop(mine) and m["can_edit"]:
            self._launch(mine)

    def _people(self, people: list[dict]) -> None:
        self.people_changed.emit([p["name"] for p in people if p["id"] != self.you])
