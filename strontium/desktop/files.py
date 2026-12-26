"""The list and the grid of files. Both show the same model and share one selection."""

from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, QMimeData, QModelIndex, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QListView,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTreeView,
)  # fmt: skip

from strontium.client.api import CloudClient

from . import theme
from .tasks import run
from .widgets import can, full_date, size_text, type_of, type_pixmap, when

MIME = "application/x-strontium-nodes"
NODE = Qt.ItemDataRole.UserRole
CARD = QSize(196, 178)


def dragged_ids(data: QMimeData) -> list[str]:
    return json.loads(bytes(data.data(MIME).data())) if data.hasFormat(MIME) else []


def dragged_paths(data: QMimeData) -> list[Path]:
    return [Path(u.toLocalFile()) for u in data.urls() if u.isLocalFile()] if data.hasUrls() else []


def natural(text: str) -> list:
    """file2 comes before file10."""
    parts, number = [], ""
    for ch in text.casefold() + "\0":
        if ch.isdecimal():
            number += ch
            continue
        if number:
            parts.append((0, int(number), ""))
            number = ""
        parts.append((1, 0, ch))
    return parts


class FileModel(QAbstractTableModel):
    def __init__(self, client: CloudClient):
        super().__init__()
        self.client = client
        self.nodes: list[dict] = []
        self.page = "folder"
        self.key, self.down = 0, False
        self.drop_id = ""
        self.thumbs: dict[str, QPixmap | None] = {}  # by contents, so a new version gets a new picture

    def show(self, nodes: list[dict], page: str) -> None:
        self.beginResetModel()
        self.page = page
        self.nodes = self._sorted(nodes)
        self.endResetModel()

    def _sorted(self, nodes: list[dict]) -> list[dict]:
        if self.page in ("recent", "trash", "photos"):
            return nodes  # the server already put the newest first
        value = [
            lambda n: natural(n["name"]), lambda n: natural(n.get("shared_by") or n["modified_by"] or ""),
            lambda n: n["modified_at"], lambda n: n["size"] or 0,
        ][self.key]  # fmt: skip
        nodes = sorted(sorted(nodes, key=lambda n: natural(n["name"])), key=value, reverse=self.down)
        return sorted(nodes, key=lambda n: n["kind"] != "folder")

    def sort(self, column: int, order=Qt.SortOrder.AscendingOrder) -> None:
        self.key, self.down = max(0, column), order == Qt.SortOrder.DescendingOrder
        self.layoutAboutToBeChanged.emit()
        before = self.persistentIndexList()
        ids = [self.nodes[i.row()]["id"] for i in before]
        self.nodes = self._sorted(self.nodes)
        rows = {n["id"]: i for i, n in enumerate(self.nodes)}
        self.changePersistentIndexList(before, [self.index(rows[k], i.column()) for k, i in zip(ids, before, strict=True)])
        self.layoutChanged.emit()

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self.nodes)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: B008
        return 4

    def headerData(self, section: int, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return ["Name", "Shared by" if self.page == "shared" else "Changed by", "Deleted" if self.page == "trash" else "Changed", "Size"][section]
        return None

    def data(self, index: QModelIndex, role=Qt.ItemDataRole.DisplayRole):
        node, column = self.nodes[index.row()], index.column()
        changed = node.get("trashed_at") if self.page == "trash" else node["modified_at"]
        if role == NODE:
            return node
        if role == Qt.ItemDataRole.DisplayRole:
            size = size_text(node["size"]) if node["kind"] == "file" else ""
            return [node["name"], node.get("shared_by") or node["modified_by"] or "", when(changed), size][column]
        if role == Qt.ItemDataRole.ToolTipRole:
            return full_date(changed) if column == 2 else node["name"]
        if role == Qt.ItemDataRole.ForegroundRole and column:
            return QColor(theme.C["muted"])
        return None

    def flags(self, index: QModelIndex):
        base = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if index.isValid() and self.page != "trash" and can(self.nodes[index.row()], "editor"):
            base |= Qt.ItemFlag.ItemIsDragEnabled
        return base

    def mimeTypes(self) -> list[str]:
        return [MIME]

    def mimeData(self, indexes) -> QMimeData:
        data = QMimeData()
        ids = [self.nodes[r]["id"] for r in sorted({i.row() for i in indexes})]
        data.setData(MIME, json.dumps(ids).encode())
        return data

    def supportedDragActions(self):
        return Qt.DropAction.MoveAction

    def thumb(self, node: dict) -> QPixmap | None:
        key = node["sha256"]
        if key not in self.thumbs:
            self.thumbs[key] = None

            def show(data: bytes) -> None:
                image = QPixmap()
                if image.loadFromData(data):
                    self.thumbs[key] = image
                    for row, other in enumerate(self.nodes):
                        if other.get("sha256") == key:
                            self.dataChanged.emit(self.index(row, 0), self.index(row, 0))

            run(self, lambda: self.client.bytes(f"/nodes/{node['id']}/thumb"), show)
        return self.thumbs[key]


class RowDelegate(QStyledItemDelegate):
    """Draws the name with its icon and marks. The style sheet does the rest."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        option.state &= ~QStyle.StateFlag.State_HasFocus
        if index.column():
            super().paint(painter, option, index)
            return
        node = index.data(NODE)
        self.initStyleOption(option, index)
        option.text = ""
        option.widget.style().drawControl(QStyle.ControlElement.CE_ItemViewItem, option, painter, option.widget)
        area = option.rect.adjusted(12, 0, -8, 0)
        middle = area.center().y()
        painter.drawPixmap(area.left(), middle - 10, type_pixmap(node))
        marks = [name for name, on in (("people", node.get("shared") and node["kind"] == "file"), ("star-on", node.get("starred"))) if on]
        room = area.width() - 32 - 22 * len(marks)
        text = option.fontMetrics.elidedText(node["name"], Qt.TextElideMode.ElideMiddle, room)
        painter.setPen(QColor(theme.C["text"]))
        painter.drawText(QRect(area.left() + 32, area.top(), room, area.height()), Qt.AlignmentFlag.AlignVCenter, text)
        x = area.left() + 32 + option.fontMetrics.horizontalAdvance(text) + 8
        for name in marks:
            painter.drawPixmap(x, middle - 8, theme.pixmap(name, "muted", 16))
            x += 22
        if index.model().drop_id == node["id"]:
            painter.setPen(QPen(QColor(theme.C["accent"]), 2))
            painter.drawRect(option.rect.adjusted(1, 1, -1, -2))


class CardDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index) -> QSize:
        return CARD

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        node, model = index.data(NODE), index.model()
        chosen, over = option.state & QStyle.StateFlag.State_Selected, option.state & QStyle.StateFlag.State_MouseOver
        area = QRectF(option.rect).adjusted(6, 6, -6, -6)
        painter.save()
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        drop = model.drop_id == node["id"]
        painter.setPen(QPen(QColor(theme.C["accent"]), 2) if drop else Qt.PenStyle.NoPen)
        painter.setBrush(QColor(theme.C["select" if chosen else "hover" if over else "sunken"]))
        painter.drawRoundedRect(area, 12, 12)
        painter.drawPixmap(int(area.left()) + 10, int(area.top()) + 9, type_pixmap(node))
        marks = 22 if node.get("starred") else 0
        room = int(area.width()) - 48 - marks
        painter.setPen(QColor(theme.C["text"]))
        text = option.fontMetrics.elidedText(node["name"], Qt.TextElideMode.ElideMiddle, room)
        painter.drawText(QRectF(area.left() + 38, area.top(), room, 38), Qt.AlignmentFlag.AlignVCenter, text)
        if marks:
            painter.drawPixmap(int(area.right()) - 26, int(area.top()) + 11, theme.pixmap("star-on", "muted", 16))
        cover = area.adjusted(8, 38, -8, -8)
        shape = QPainterPath()
        shape.addRoundedRect(cover, 7, 7)
        painter.setClipPath(shape)
        painter.fillRect(cover, QColor(theme.C["surface"]))
        picture = model.thumb(node) if type_of(node) == "photo" else None
        if picture:
            scale = max(cover.width() / picture.width(), cover.height() / picture.height())
            w, h = cover.width() / scale, cover.height() / scale
            painter.drawPixmap(cover, picture, QRectF((picture.width() - w) / 2, (picture.height() - h) / 2, w, h))
        else:
            painter.drawPixmap(int(cover.center().x()) - 22, int(cover.center().y()) - 22, type_pixmap(node, 44))
        painter.restore()


class Drops:
    """Shared by both views: things can be dropped on a folder, or on the open folder."""

    def prepare(self) -> None:
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setMouseTracking(True)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.setAccessibleName("Files")

    def _target(self, event) -> dict | None:
        """The folder under the pointer, or {} for the open folder."""
        index = self.indexAt(event.position().toPoint())
        node = index.data(NODE) if index.isValid() else None
        ids, paths = dragged_ids(event.mimeData()), dragged_paths(event.mimeData())
        if node and node["kind"] == "folder" and can(node, "editor") and node["id"] not in ids:
            return node
        return {} if paths and not ids else None

    def dragEnterEvent(self, event) -> None:
        if dragged_ids(event.mimeData()) or dragged_paths(event.mimeData()):
            event.acceptProposedAction()

    def dragMoveEvent(self, event) -> None:
        target = self._target(event)
        self._mark(target.get("id", "") if target else "")
        event.ignore() if target is None else event.acceptProposedAction()

    def dragLeaveEvent(self, event) -> None:
        self._mark("")

    def dropEvent(self, event) -> None:
        target = self._target(event)
        self._mark("")
        if target is not None:
            event.setDropAction(Qt.DropAction.CopyAction)  # the view must not remove rows by itself
            event.accept()
            self.dropped.emit(dragged_ids(event.mimeData()), dragged_paths(event.mimeData()), target)

    def _mark(self, node_id: str) -> None:
        if self.model().drop_id != node_id:
            self.model().drop_id = node_id
            self.viewport().update()


class ListView(Drops, QTreeView):
    dropped = Signal(list, list, dict)

    def __init__(self, model: FileModel):
        super().__init__()
        self.setObjectName("files")
        self.setRootIsDecorated(False)
        self.setUniformRowHeights(True)
        self.setAllColumnsShowFocus(True)
        self.setItemDelegate(RowDelegate(self))
        self.setModel(model)
        self.prepare()
        header = self.header()
        header.setStretchLastSection(False)
        header.setSectionsMovable(False)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column, width in ((1, 150), (2, 110), (3, 90)):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
            self.setColumnWidth(column, width)
        self.setSortingEnabled(True)
        header.setSortIndicator(0, Qt.SortOrder.AscendingOrder)


class GridView(Drops, QListView):
    dropped = Signal(list, list, dict)

    def __init__(self, model: FileModel):
        super().__init__()
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setMovement(QListView.Movement.Static)
        self.setUniformItemSizes(True)
        self.setItemDelegate(CardDelegate(self))
        self.setModel(model)
        self.prepare()
