"""The panel on the right: facts, comments, versions and activity of one item."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QTabBar, QVBoxLayout

from .tasks import run
from .widgets import (
    ROLE_TEXT,
    Elided,
    Pane,
    avatar_label,
    button,
    can,
    col,
    full_date,
    icon_button,
    label,
    row,
    size_text,
    type_of,
    type_pixmap,
    when,
)  # fmt: skip


class Details(QFrame):
    def __init__(self, window):
        super().__init__()
        self.setObjectName("details")
        self.setFixedWidth(320)
        self.window_, self.client = window, window.client
        self.node: dict | None = None
        self.shown = ()
        self.sign, self.title = QLabel(), Elided("", "strong")
        head = QHBoxLayout()
        head.setContentsMargins(14, 8, 6, 0)
        head.addWidget(self.sign)
        head.addWidget(self.title, 1)
        head.addWidget(icon_button("close", "Close details", window.toggle_details))
        self.tabs = QTabBar()
        self.tabs.setExpanding(False)
        self.tabs.setDrawBase(False)
        self.tabs.currentChanged.connect(lambda _: self._load())
        self.pane = Pane()
        self.pane.column.setContentsMargins(16, 14, 14, 14)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.addLayout(head)
        layout.addWidget(self.tabs)
        layout.addWidget(self.pane, 1)

    def show_node(self, node: dict | None, revision: object = None) -> None:
        key = (node["id"], node["version"], node["name"], node["modified_at"], node.get("starred"), revision) if node else ()
        if key == self.shown and self.pane.column.count():
            return
        if self.node and node and self.node["id"] == node["id"] and self._writing():
            return  # don't throw away a comment that's being written
        self.shown, self.node = key, node
        self.tabs.blockSignals(True)
        old = self.tabs.tabText(self.tabs.currentIndex())
        while self.tabs.count():
            self.tabs.removeTab(0)
        if node:
            names = ["Details", "Comments", *(["Versions"] if node["kind"] == "file" else []), "Activity"]
            for name in names:
                self.tabs.addTab(name)
            self.tabs.setCurrentIndex(names.index(old) if old in names else 0)
        self.tabs.blockSignals(False)
        self.sign.setPixmap(type_pixmap(node) if node else QPixmap())
        self.title.setText(node["name"] if node else "Details")
        self._load()

    def _writing(self) -> bool:
        return any(box.toPlainText().strip() for box in self.pane.findChildren(QPlainTextEdit))

    def _load(self) -> None:
        node = self.node
        if node is None:
            self.pane.show_items(label("Select a file or folder to see its details.", "muted", wrap=True))
            return
        if node.get("trashed_at"):
            self.pane.show_items(label("This item is in the trash.", "muted"))
            return
        path = f"/nodes/{node['id']}"
        tab = self.tabs.tabText(self.tabs.currentIndex())
        if tab == "Details":
            self.pane.load, self.pane.draw = lambda: self.client.get(path), self._facts
        else:
            self.pane.load = lambda: self.client.get(f"{path}/{tab.lower()}")
            self.pane.draw = {"Comments": self._comments, "Versions": self._versions, "Activity": self._activity}[tab]
        self.pane.reload()

    def _facts(self, n: dict):
        if type_of(n) == "photo":
            picture = QLabel()
            picture.setAlignment(Qt.AlignmentFlag.AlignCenter)

            def show(data: bytes) -> None:
                image = QPixmap()
                if image.loadFromData(data):
                    picture.setPixmap(image.scaled(280, 200, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))

            run(picture, lambda: self.client.bytes(f"/nodes/{n['id']}/thumb"), show)
            yield picture
        facts = [
            ("Kind", "Folder" if n["kind"] == "folder" else n["mime"]), ("Size", size_text(n["size"]) if n["kind"] == "file" else ""),
            ("Location", " / ".join(p["name"] for p in n["path"][:-1])),
            ("Changed", full_date(n["modified_at"]) + (f" by {n['modified_by']}" if n["modified_by"] else "")),
            ("Created", full_date(n["created_at"]) + (f" by {n['created_by']}" if n.get("created_by") else "")),
            ("Your access", ROLE_TEXT[n["role"]]),
        ]  # fmt: skip
        for name, value in facts:
            if value:
                yield col(label(name, "muted"), label(value, wrap=True, select=True), gap=2)
        if n["kind"] == "file":
            yield col(label("SHA-256", "muted"), Elided(n["sha256"]), gap=2)
        if can(n, "manager") and n["parent_id"]:
            yield row(button("Share", lambda: self.window_.share(n), icon="share"), "stretch")

    def _comments(self, comments: list[dict]):
        n = self.node
        for c in comments:
            head = row((label(c["by"] or "Deleted account", "strong"), 1), label(when(c["created_at"]), "muted"), gap=6)
            if c["mine"] or can(n, "manager"):
                head.addWidget(icon_button("trash", "Delete comment", lambda i=c["id"]: self._do(lambda: self.client.delete(f"/nodes/{n['id']}/comments/{i}"))))
            line = row()
            line.addWidget(avatar_label(c["by"]), 0, Qt.AlignmentFlag.AlignTop)
            line.addLayout(col(head, label(c["body"], wrap=True, select=True), gap=2), 1)
            yield line
        if not comments:
            yield label("No comments yet.", "muted")
        if can(n, "commenter"):
            text = QPlainTextEdit()
            text.setPlaceholderText("Write a comment")
            text.setAccessibleName("Comment")
            text.setFixedHeight(80)

            def send() -> None:
                words = text.toPlainText().strip()
                if words:
                    self._do(lambda: self.client.post(f"/nodes/{n['id']}/comments", body=words))

            yield text
            yield row("stretch", button("Comment", send, "primary"))

    def _versions(self, versions: list[dict]):
        n = self.node
        for v in versions:
            current = v["number"] == n["version"]
            note = ", ".join(x for x in ("Current version" if current else "", v["by"] or "", size_text(v["size"]), v["note"] or "") if x)
            line = row(gap=2)
            line.addLayout(col(label(full_date(v["created_at"])), label(note, "muted", wrap=True), gap=2), 1)
            line.addWidget(icon_button("download", "Download this version", lambda v=v: self.window_.download_version(n, v)))
            if can(n, "editor") and not current:
                line.addWidget(icon_button("restore", "Restore this version", lambda v=v: self.window_.change(
                    lambda: self.client.post(f"/nodes/{n['id']}/versions/{v['number']}/restore"), "Version restored")))  # fmt: skip
            yield line

    def _activity(self, rows: list[dict]):
        for a in rows:
            yield col(label(f"{a['by'] or 'Someone'} {a['action']} {a['detail']}".strip(), wrap=True), label(full_date(a["at"]), "muted"), gap=2)
        if not rows:
            yield label("Nothing has happened here yet.", "muted")

    def _do(self, work) -> None:
        run(self, work, lambda _: self.pane.reload(), self.window_.fail)
