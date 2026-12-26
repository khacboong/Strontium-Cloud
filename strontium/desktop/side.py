"""The dark rail with the pages, and the folder tree next to it."""

from __future__ import annotations

import json
from collections.abc import Callable

from PySide6.QtCore import QMimeData, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter
from PySide6.QtWidgets import QAbstractItemView, QToolButton, QTreeWidget, QTreeWidgetItem

from . import theme
from .files import MIME, dragged_ids, dragged_paths
from .widgets import can

PAGES = {
    "recent": ("clock", "Recent", "Recent"), "starred": ("star", "Starred", "Starred"), "shared": ("people", "Shared", "Shared with me"),
    "photos": ("photo", "Photos", "Photos"), "trash": ("trash", "Trash", "Trash"),
}  # fmt: skip
NODE = Qt.ItemDataRole.UserRole


class RailButton(QToolButton):
    dropped = Signal(list)  # only the trash takes files

    def __init__(self, icon: str, text: str, tip: str, action: Callable):
        super().__init__()
        made = theme.icon(icon, "rail_text", 22)
        made.addPixmap(theme.pixmap(icon, "rail_accent", 22), QIcon.Mode.Normal, QIcon.State.On)
        self.setIcon(made)
        self.setIconSize(QSize(22, 22))
        self.setText(text)
        self.setToolTip(tip)
        self.setAccessibleName(tip)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        self.setCheckable(True)
        self.setFixedSize(68, 54)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.clicked.connect(lambda: action())
        self.count = 0  # people waiting for the owner

    def show_count(self, count: int) -> None:
        self.count = count
        self.setToolTip(f"{count} waiting for approval" if count else self.accessibleName())
        self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self.count:
            text = str(self.count)
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            font = painter.font()
            font.setPixelSize(11)
            painter.setFont(font)
            box = QRectF(self.width() / 2 + 6, 3, max(17, painter.fontMetrics().horizontalAdvance(text) + 9), 17)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#d63a2f"))
            painter.drawRoundedRect(box, 8.5, 8.5)
            painter.setPen(QColor("white"))
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, text)

    def _mark(self, on: bool) -> None:
        self.setProperty("drop", on)
        self.style().unpolish(self)
        self.style().polish(self)

    def dragEnterEvent(self, event) -> None:
        if dragged_ids(event.mimeData()):
            event.acceptProposedAction()
            self._mark(True)

    def dragLeaveEvent(self, event) -> None:
        self._mark(False)

    def dropEvent(self, event) -> None:
        self._mark(False)
        event.setDropAction(Qt.DropAction.CopyAction)
        event.accept()
        self.dropped.emit(dragged_ids(event.mimeData()))


class Side(QTreeWidget):
    folder_chosen = Signal(str)
    branch_opened = Signal(str)
    dropped = Signal(list, list, dict)  # ids, paths, folder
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
        """here is the id of the open folder."""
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
        self.blockSignals(False)
        self.verticalScrollBar().setValue(place)

    def _choose(self, item: QTreeWidgetItem) -> None:
        self.folder_chosen.emit(item.data(0, NODE)["id"])

    def _expanded(self, item: QTreeWidgetItem) -> None:
        node_id = item.data(0, NODE)["id"]
        self.opened.add(node_id)
        self.branch_opened.emit(node_id)

    def _menu(self, at) -> None:
        item = self.itemAt(at)
        if item and item.data(0, NODE)["parent_id"]:
            self.menu_wanted.emit(item.data(0, NODE), self.viewport().mapToGlobal(at))

    def drawBranches(self, painter, area, index) -> None:
        item = self.itemFromIndex(index)
        never = item.childIndicatorPolicy() == QTreeWidgetItem.ChildIndicatorPolicy.DontShowIndicatorWhenChildless and not item.childCount()
        chosen = self.selectionModel().isSelected(index)
        if chosen:
            painter.fillRect(area, QColor(theme.C["select"]))
        if not never:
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
        return item if can(node, "editor") and node["id"] not in ids else None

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
        self.dropped.emit(dragged_ids(event.mimeData()), dragged_paths(event.mimeData()), item.data(0, NODE))
