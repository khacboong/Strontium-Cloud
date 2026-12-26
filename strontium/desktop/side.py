"""The folder tree and the pages under it."""

from __future__ import annotations

import json

from PySide6.QtCore import QMimeData, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QAbstractItemView, QTreeWidget, QTreeWidgetItem

from . import theme
from .files import MIME, dragged_ids, dragged_paths
from .widgets import can

PAGES = {
    "shared": ("people", "Shared with me"), "recent": ("clock", "Recent"), "starred": ("star", "Starred"),
    "photos": ("photo", "Photos"), "trash": ("trash", "Trash"),
}  # fmt: skip
NODE = Qt.ItemDataRole.UserRole
PAGE = Qt.ItemDataRole.UserRole + 1


class Side(QTreeWidget):
    folder_chosen = Signal(str)
    page_chosen = Signal(str)
    branch_opened = Signal(str)
    dropped = Signal(list, list, dict)  # ids, paths, folder
    trashed = Signal(list)
    menu_wanted = Signal(dict, object)

    def __init__(self):
        super().__init__()
        self.setObjectName("side")
        self.setHeaderHidden(True)
        self.setIndentation(18)
        self.setAccessibleName("Folders")
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setExpandsOnDoubleClick(False)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.opened: set[str] = set()  # ids of the folders that are open
        self.itemClicked.connect(self._choose)
        self.itemActivated.connect(self._choose)
        self.itemExpanded.connect(self._expanded)
        self.itemCollapsed.connect(lambda item: self.opened.discard(item.data(0, NODE)["id"]))
        self.customContextMenuRequested.connect(self._menu)

    def show_tree(self, drives: list[dict], branches: dict[str, list[dict]], here: str) -> None:
        """here is the id of the open folder, or the name of a page."""
        place = self.verticalScrollBar().value()
        self.blockSignals(True)
        self.clear()

        def add(above, node: dict, icon: str) -> None:
            item = QTreeWidgetItem(above, [node["name"]])
            item.setData(0, NODE, node)
            item.setIcon(0, theme.icon(icon, "folder" if icon.startswith("folder") else "muted"))
            item.setToolTip(0, node["name"])
            inside = branches.get(node["id"])
            policy = QTreeWidgetItem.ChildIndicatorPolicy
            item.setChildIndicatorPolicy(policy.DontShowIndicatorWhenChildless if inside == [] else policy.ShowIndicator)
            if node["id"] in self.opened and inside:
                for child in inside:
                    add(item, child, "folder-shared" if child.get("shared") else "folder")
                item.setExpanded(True)
            if node["id"] == here:
                self.setCurrentItem(item)

        for d in sorted(drives, key=lambda d: d["kind"] != "personal"):
            add(self, {"id": d["root_id"], "name": d["name"], "kind": "folder", "role": d["role"], "parent_id": None},
                "drive" if d["kind"] == "personal" else "shared-drive")  # fmt: skip
        gap = QTreeWidgetItem(self)
        gap.setFlags(Qt.ItemFlag.NoItemFlags)
        for name, (icon, text) in PAGES.items():
            item = QTreeWidgetItem(self, [text])
            item.setData(0, PAGE, name)
            item.setIcon(0, theme.icon(icon, "muted"))
            if name == here:
                self.setCurrentItem(item)
        self.blockSignals(False)
        self.verticalScrollBar().setValue(place)

    def _choose(self, item: QTreeWidgetItem) -> None:
        if item.data(0, NODE):
            self.folder_chosen.emit(item.data(0, NODE)["id"])
        elif item.data(0, PAGE):
            self.page_chosen.emit(item.data(0, PAGE))

    def _expanded(self, item: QTreeWidgetItem) -> None:
        node_id = item.data(0, NODE)["id"]
        self.opened.add(node_id)
        self.branch_opened.emit(node_id)

    def _menu(self, at) -> None:
        item = self.itemAt(at)
        if item and item.data(0, NODE) and item.data(0, NODE)["parent_id"]:
            self.menu_wanted.emit(item.data(0, NODE), self.viewport().mapToGlobal(at))

    def drawBranches(self, painter, area, index) -> None:
        item = self.itemFromIndex(index)
        never = item.childIndicatorPolicy() == QTreeWidgetItem.ChildIndicatorPolicy.DontShowIndicatorWhenChildless and not item.childCount()
        chosen = self.selectionModel().isSelected(index)
        if chosen:
            painter.fillRect(area, QColor(theme.C["select"]))
        if item.data(0, NODE) and not never:
            arrow = theme.pixmap("down" if item.isExpanded() else "chevron", "muted", 16)
            painter.drawPixmap(area.right() - 16, area.center().y() - 7, arrow)

    # ---- dragging ------------------------------------------------------------

    def mimeTypes(self) -> list[str]:
        return [MIME]

    def mimeData(self, items) -> QMimeData:
        data = QMimeData()
        nodes = [n for i in items if (n := i.data(0, NODE)) and n["parent_id"] and can(n, "editor")]
        if nodes:
            data.setData(MIME, json.dumps([n["id"] for n in nodes]).encode())
        return data

    def _target(self, event) -> QTreeWidgetItem | None:
        item = self.itemAt(event.position().toPoint())
        ids, paths = dragged_ids(event.mimeData()), dragged_paths(event.mimeData())
        if item is None or not (ids or paths):
            return None
        node = item.data(0, NODE)
        if node:
            return item if can(node, "editor") and node["id"] not in ids else None
        return item if ids and item.data(0, PAGE) == "trash" else None

    def dragEnterEvent(self, event) -> None:
        if dragged_ids(event.mimeData()) or dragged_paths(event.mimeData()):
            event.acceptProposedAction()

    def dragMoveEvent(self, event) -> None:
        item = self._target(event)
        if item is None:
            event.ignore()
        else:
            self.setCurrentItem(item)  # shows where it will land
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        item = self._target(event)
        if item is None:
            return
        event.setDropAction(Qt.DropAction.CopyAction)  # the tree must not move rows by itself
        event.accept()
        ids = dragged_ids(event.mimeData())
        if item.data(0, NODE):
            self.dropped.emit(ids, dragged_paths(event.mimeData()), item.data(0, NODE))
        else:
            self.trashed.emit(ids)
