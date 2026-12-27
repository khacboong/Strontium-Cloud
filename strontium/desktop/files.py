"""The list and the grid of files. Both show the same model and share one selection."""

from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import (
    QAbstractTableModel,
    QItemSelection,
    QItemSelectionModel,
    QMimeData,
    QModelIndex,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QCursor, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFrame,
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


def subline(node: dict, page: str) -> str:
    date = when(node.get("trashed_at") if page == "trash" else node["modified_at"])
    by = f"Shared by {node['shared_by']}" if node.get("shared_by") else node["modified_by"]
    return ", ".join(part for part in (f"Deleted {date}" if page == "trash" else date, by) if part)


def draw_tile(painter: QPainter, area: QRectF, node: dict, model: FileModel, icon: int, radius: float = 9) -> None:
    """The picture of a photo, or an icon on a light tint of its color."""
    shape = QPainterPath()
    shape.addRoundedRect(area, radius, radius)
    picture = model.thumb(node) if type_of(node) == "photo" else None
    if picture:
        painter.save()
        painter.setClipPath(shape)
        scale = max(area.width() / picture.width(), area.height() / picture.height())
        w, h = area.width() / scale, area.height() / scale
        painter.drawPixmap(area, picture, QRectF((picture.width() - w) / 2, (picture.height() - h) / 2, w, h))
        painter.restore()
        return
    painter.fillPath(shape, QColor(theme.mixed(type_of(node), 0.13)))
    middle = area.center()
    painter.drawPixmap(QPointF(middle.x() - icon / 2, middle.y() - icon / 2), type_pixmap(node, icon))


def marks_of(node: dict) -> list[str]:
    return [name for name, on in (("people", node.get("shared") and node["kind"] == "file"), ("star-on", node.get("starred"))) if on]


class Delegate(QStyledItemDelegate):
    size = QSize(200, 58)
    side = 0  # free space on the left and right

    def sizeHint(self, option, index) -> QSize:
        return self.size

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        node, model = index.data(NODE), index.model()
        area = QRectF(option.rect).adjusted(self.side, 0, -self.side, 0)
        painter.save()
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        drop = model.drop_id == node["id"]
        chosen, over = option.state & QStyle.StateFlag.State_Selected, option.state & QStyle.StateFlag.State_MouseOver
        if chosen or over or drop:
            painter.setPen(QPen(QColor(theme.C["accent"]), 2) if drop else Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.C["select" if chosen or drop else "hover"]))
            painter.drawRoundedRect(area.adjusted(1, 1, -1, -1), 10, 10)
        self.draw(painter, area, node, model, option)
        painter.restore()

    def holds(self, area: QRect, index: QModelIndex, at: QPoint) -> bool:
        """Whether dragging from here moves the item. Dragging from anywhere else draws a box."""
        return True

    def words(self, painter: QPainter, option, area: QRectF, node: dict, page: str) -> None:
        """The name, and under it when it changed and by whom."""
        marks = marks_of(node)
        font = QFont(option.font)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(QColor(theme.C["text"]))
        middle, room = area.center().y(), area.width() - 21 * len(marks)
        name = QFontMetrics(font).elidedText(node["name"], Qt.TextElideMode.ElideMiddle, int(room))
        painter.drawText(QRectF(area.left(), middle - 19, room, 19), Qt.AlignmentFlag.AlignVCenter, name)
        x = area.left() + QFontMetrics(font).horizontalAdvance(name) + 7
        for mark in marks:
            painter.drawPixmap(QPointF(x, middle - 17), theme.pixmap(mark, "muted", 15))
            x += 21
        painter.setFont(option.font)
        painter.setPen(QColor(theme.C["muted"]))
        text = option.fontMetrics.elidedText(subline(node, page), Qt.TextElideMode.ElideRight, int(area.width()))
        painter.drawText(QRectF(area.left(), middle + 1, area.width(), 18), Qt.AlignmentFlag.AlignVCenter, text)


class RowDelegate(Delegate):
    side = 16

    def holds(self, area: QRect, index: QModelIndex, at: QPoint) -> bool:
        node, font = index.data(NODE), QFont(self.parent().font())
        small = QFontMetrics(font).horizontalAdvance(subline(node, index.model().page))
        font.setWeight(QFont.Weight.DemiBold)
        words = max(small, QFontMetrics(font).horizontalAdvance(node["name"]))
        return area.left() + self.side <= at.x() <= area.left() + self.side + 66 + words

    def draw(self, painter: QPainter, area: QRectF, node: dict, model: FileModel, option) -> None:
        draw_tile(painter, QRectF(area.left() + 10, area.center().y() - 18, 37, 37), node, model, 20)
        size = 84 if area.width() > 420 else 0
        self.words(painter, option, area.adjusted(60, 0, -size - 14, 0), node, model.page)
        if size and node["kind"] == "file":
            painter.drawText(area.adjusted(0, 0, -16, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, size_text(node["size"]))


class CardDelegate(Delegate):
    size = CARD

    def draw(self, painter: QPainter, area: QRectF, node: dict, model: FileModel, option) -> None:
        draw_tile(painter, area.adjusted(8, 8, -8, -54), node, model, 46)
        self.words(painter, option, QRectF(area.left() + 12, area.bottom() - 50, area.width() - 22, 44), node, model.page)


class Behavior:
    """Shared by both views: selecting with a box, and dropping things on a folder or on the open folder."""

    def prepare(self) -> None:
        self.press: QPoint | None = None  # where a box could start, in the scrolled contents
        self.before: set[int] = set()  # rows that stay selected next to the box
        self.box = QFrame(self.viewport())
        self.box.setObjectName("box")
        self.box.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.box.hide()
        self.edge = QTimer(self, interval=25)
        self.edge.timeout.connect(self._scroll_on)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setMouseTracking(True)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.setAccessibleName("Files")

    def _shift(self) -> QPoint:
        return QPoint(self.horizontalOffset(), self.verticalOffset())

    def _rows(self) -> set[int]:
        return {i.row() for i in self.selectionModel().selectedRows(0)}

    def mousePressEvent(self, event) -> None:
        at = event.position().toPoint()
        index = self.indexAt(at)
        self.press = None
        if event.button() == Qt.MouseButton.LeftButton:
            chosen = index.isValid() and index.row() in self._rows()
            if not chosen and not (index.isValid() and self.itemDelegate().holds(self.visualRect(index), index, at)):
                self.press = at + self._shift()
                adds = event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
                self.before = self._rows() if adds else set()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self.press is None or not event.buttons() & Qt.MouseButton.LeftButton:
            super().mouseMoveEvent(event)
            return
        at = event.position().toPoint()
        if self.box.isVisible() or (at + self._shift() - self.press).manhattanLength() >= QApplication.startDragDistance():
            self._stretch(at)
            view = self.viewport().rect()
            self.edge.start() if at.y() < view.top() + 24 or at.y() > view.bottom() - 24 else self.edge.stop()

    def mouseReleaseEvent(self, event) -> None:
        self.press = None
        self.edge.stop()
        self.box.hide()
        super().mouseReleaseEvent(event)

    def _stretch(self, at: QPoint) -> None:
        """Select what the box touches."""
        area = QRect(self.press - self._shift(), at).normalized()
        self.box.setGeometry(area)
        self.box.show()
        chosen, model = QItemSelection(), self.model()
        rows = {r for r in range(model.rowCount()) if self.visualRect(model.index(r, 0)).intersects(area)} | self.before
        if rows == self._rows():
            return
        for row in rows:
            chosen.select(model.index(row, 0), model.index(row, 0))
        flags = QItemSelectionModel.SelectionFlag
        self.selectionModel().select(chosen, flags.ClearAndSelect | flags.Rows)

    def _scroll_on(self) -> None:
        at, bar = self.viewport().mapFromGlobal(QCursor.pos()), self.verticalScrollBar()
        view = self.viewport().rect()
        over = at.y() - (view.bottom() - 24) if at.y() > view.center().y() else at.y() - (view.top() + 24)
        bar.setValue(bar.value() + max(-30, min(30, over)))
        self._stretch(at)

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


class ListView(Behavior, QTreeView):
    dropped = Signal(list, list, dict)

    def __init__(self, model: FileModel):
        super().__init__()
        self.setObjectName("files")
        self.setRootIsDecorated(False)
        self.setUniformRowHeights(True)
        self.setHeaderHidden(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setAllColumnsShowFocus(False)
        self.setItemDelegate(RowDelegate(self))
        self.setModel(model)
        self.prepare()
        self.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in range(1, model.columnCount()):
            self.setColumnHidden(column, True)  # the delegate draws the whole row


class GridView(Behavior, QListView):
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
