"""Live document editing: several people type in the same text file at once."""

from __future__ import annotations

import asyncio
import json
import time
from collections import deque
from typing import TYPE_CHECKING

from starlette.concurrency import run_in_threadpool
from starlette.websockets import WebSocket, WebSocketDisconnect

from strontium import ot
from strontium.common import is_text_name

from .db import new_id
from .files import ROLES, CloudError

if TYPE_CHECKING:
    from .context import Cloud, User

MAX_TEXT = 2_000_000
HISTORY = 2000
SAVE_AFTER = 2.0


def decode_text(data: bytes) -> tuple[str, str]:
    """Return (text with plain newlines, the newline the file uses)."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as e:
        raise CloudError(415, "Only UTF-8 text can be edited here.", "not_text") from e
    if "\0" in text:
        raise CloudError(415, "This isn't a text file.", "not_text")
    newline = "\r\n" if "\r\n" in text else "\n"
    return text.replace("\r\n", "\n").replace("\r", "\n"), newline


class Client:
    def __init__(self, ws: WebSocket, user: User):
        self.ws, self.user = ws, user
        self.id = new_id()
        self.pos: int | None = None
        self.outbox: asyncio.Queue = asyncio.Queue(maxsize=5000)

    def send(self, message: dict) -> None:
        try:
            self.outbox.put_nowait(json.dumps(message))
        except asyncio.QueueFull:
            pass  # far behind: the revision gap makes this client ask for the document again


class Document:
    def __init__(self, node_id: str, text: str, newline: str, version: int):
        self.node_id, self.text, self.newline, self.version = node_id, text, newline, version
        self.rev = 0
        self.history: deque[tuple[int, ot.Op]] = deque(maxlen=HISTORY)
        self.seen_ids: deque[str] = deque(maxlen=500)
        self.clients: dict[str, Client] = {}
        self.lock = asyncio.Lock()
        self.saved_rev = 0
        self.last_editor: str | None = None
        self.save_task: asyncio.Task | None = None
        self.session = new_id()

    def people(self) -> list[dict]:
        return [{"id": c.id, "name": c.user.name, "pos": c.pos} for c in self.clients.values()]

    def broadcast(self, message: dict, skip: str | None = None) -> None:
        for client in self.clients.values():
            if client.id != skip:
                client.send(message)


class LiveDocs:
    def __init__(self, cloud: Cloud):
        self.cloud = cloud
        self.docs: dict[str, Document] = {}
        self.lock = asyncio.Lock()
        self.loop: asyncio.AbstractEventLoop | None = None

    def _load(self, node_id: str) -> Document:
        node = self.cloud.db.one("SELECT * FROM nodes WHERE id=?", node_id)
        if node["kind"] != "file" or not is_text_name(node["name"]):
            raise CloudError(415, "Only text files can be edited here.", "not_text")
        if node["size"] > MAX_TEXT:
            raise CloudError(415, "This file is too large to edit here.", "too_large")
        text, newline = decode_text(self.cloud.files.blob(node["sha256"]).read_bytes())
        return Document(node_id, text, newline, node["version"])

    async def run(self, ws: WebSocket, user: User, node_id: str) -> None:
        """Serve one open editor until it closes."""
        self.loop = asyncio.get_running_loop()
        files = self.cloud.files
        await run_in_threadpool(files.need, user.id, node_id)
        client = Client(ws, user)
        async with self.lock:
            doc = self.docs.get(node_id)
            if doc is None:
                doc = self.docs[node_id] = await run_in_threadpool(self._load, node_id)
            doc.clients[client.id] = client
        sender = asyncio.create_task(self._sender(client))
        try:
            await self._greet(doc, client)
            doc.broadcast({"t": "people", "people": doc.people()})
            while True:
                message = json.loads(await ws.receive_text())
                await self._handle(doc, client, message)
        except (WebSocketDisconnect, json.JSONDecodeError, KeyError, TypeError, RuntimeError):
            pass
        finally:
            doc.clients.pop(client.id, None)
            doc.broadcast({"t": "people", "people": doc.people()})
            sender.cancel()
            async with self.lock:
                if not doc.clients and self.docs.get(node_id) is doc:
                    await self._save(doc)
                    if not doc.clients:
                        self.docs.pop(node_id, None)

    async def _sender(self, client: Client) -> None:
        try:
            while True:
                await client.ws.send_text(await client.outbox.get())
        except (RuntimeError, WebSocketDisconnect):
            pass

    async def _role(self, doc: Document, client: Client) -> int:
        role, trashed = await run_in_threadpool(self.cloud.files.access, client.user.id, doc.node_id)
        signed_in = await run_in_threadpool(
            self.cloud.db.one,
            "SELECT 1 FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.id=? AND u.disabled=0",
            client.user.session_id,
        )
        return 0 if trashed or not signed_in else role

    async def _greet(self, doc: Document, client: Client) -> None:
        role = await self._role(doc, client)
        async with doc.lock:
            client.send({
                "t": "init", "rev": doc.rev, "text": doc.text, "you": client.id, "people": doc.people(),
                "can_edit": role >= ROLES["editor"], "ids": list(doc.seen_ids),
            })  # fmt: skip

    async def _handle(self, doc: Document, client: Client, message: dict) -> None:
        kind = message.get("t")
        role = await self._role(doc, client)  # access can be removed while the editor is open
        if role == 0:
            await client.ws.close(4403)
            raise WebSocketDisconnect(4403)
        if kind == "cursor":
            client.pos = int(message["pos"])
            doc.broadcast({"t": "cursor", "id": client.id, "pos": client.pos}, skip=client.id)
        elif kind == "resync":
            await self._greet(doc, client)
        elif kind == "op":
            if role < ROLES["editor"]:
                client.send({"t": "error", "message": "You can only view this document."})
                await self._greet(doc, client)
                return
            async with doc.lock:
                try:
                    op, rev = ot.check(message["op"]), int(message["rev"])
                    missed = [o for r, o in doc.history if r > rev]
                    if rev > doc.rev or len(missed) != doc.rev - rev:
                        raise ot.OpError("too far behind")
                    for other in missed:
                        other2, op = ot.transform(other, op)
                    text = ot.apply(doc.text, op)
                    if len(text) > MAX_TEXT:
                        raise ot.OpError("the document is too long")
                except ot.OpError as e:
                    client.send({"t": "error", "message": str(e)})
                    bad = True
                else:
                    bad = False
                    self._commit(doc, op, text, client.user.id)
                    doc.seen_ids.append(str(message.get("id", ""))[:40])
                    client.send({"t": "ack", "rev": doc.rev})
                    doc.broadcast({"t": "op", "rev": doc.rev, "op": op, "by": client.id}, skip=client.id)
            if bad:
                await self._greet(doc, client)

    def _commit(self, doc: Document, op: ot.Op, text: str, user_id: str | None) -> None:
        doc.rev += 1
        doc.text = text
        doc.history.append((doc.rev, op))
        doc.last_editor = user_id
        if doc.save_task is None or doc.save_task.done():
            doc.save_task = asyncio.create_task(self._save_soon(doc))

    async def _save_soon(self, doc: Document) -> None:
        while doc.saved_rev != doc.rev:
            await asyncio.sleep(SAVE_AFTER)
            if not await self._save(doc):
                return

    async def _save(self, doc: Document) -> bool:
        async with doc.lock:
            if doc.saved_rev == doc.rev:
                return True
            rev, editor = doc.rev, doc.last_editor
            data = doc.text.replace("\n", doc.newline).encode("utf-8")
            try:
                await run_in_threadpool(self._store, doc, data, editor)
            except CloudError as e:
                doc.broadcast({"t": "error", "message": f"Not saved: {e.message}"})
                return False
            doc.saved_rev = rev
            doc.broadcast({"t": "saved", "at": time.time()})
            return True

    def _store(self, doc: Document, data: bytes, editor: str | None) -> None:
        self.cloud.files.add_bytes(
            editor, data, node_id=doc.node_id, note=f"Live edit {doc.session}", merge_note=True,
        )  # fmt: skip
        doc.version = self.cloud.db.one("SELECT version FROM nodes WHERE id=?", doc.node_id)["version"]

    def file_changed(self, node_id: str) -> None:
        """Called from a worker thread after an upload or restore replaced the file."""
        if self.loop and node_id in self.docs:
            asyncio.run_coroutine_threadsafe(self._reload(node_id), self.loop)

    def access_changed(self) -> None:
        """Called from a worker thread. Someone who only watches sends nothing, so nothing else would notice."""
        if self.loop and self.docs:
            asyncio.run_coroutine_threadsafe(self._recheck(), self.loop)

    async def _recheck(self) -> None:
        for doc in list(self.docs.values()):
            for client in list(doc.clients.values()):
                if not await self._role(doc, client):
                    doc.clients.pop(client.id, None)
                    try:
                        await client.ws.close(4403)
                    except RuntimeError:
                        pass  # it just left

    async def _reload(self, node_id: str) -> None:
        doc = self.docs.get(node_id)
        if doc is None:
            return
        try:
            fresh = await run_in_threadpool(self._load, node_id)
        except CloudError as e:
            doc.broadcast({"t": "error", "message": e.message})
            return
        async with doc.lock:
            op = ot.diff(doc.text, fresh.text)
            doc.newline, doc.version = fresh.newline, fresh.version
            if ot.is_noop(op):
                return
            if doc.saved_rev != doc.rev:
                # Keep the unsaved typing in the version history. The new text is then saved on top.
                data = doc.text.replace("\n", doc.newline).encode("utf-8")
                await run_in_threadpool(self._store, doc, data, doc.last_editor)
                self._commit(doc, op, fresh.text, doc.last_editor)
            else:
                self._commit(doc, op, fresh.text, doc.last_editor)
                doc.saved_rev = doc.rev
            doc.session = new_id()
            doc.broadcast({"t": "op", "rev": doc.rev, "op": op, "by": ""})

    async def save_all(self) -> None:
        for doc in list(self.docs.values()):
            await self._save(doc)
