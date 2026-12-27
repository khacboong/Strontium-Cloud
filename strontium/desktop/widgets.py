"""Small building blocks shared by the windows and dialogs."""

from __future__ import annotations

import time
from collections.abc import Callable

from PySide6.QtCore import QEvent, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)  # fmt: skip

from strontium.client.api import CloudClient

from . import theme
from .tasks import message_of, run

ROLES = [("viewer", "Can view"), ("commenter", "Can comment"), ("editor", "Can edit")]
ROLE_TEXT = dict([*ROLES, ("manager", "Full access")])
DAYS = [(None, "Never expires"), (1, "1 day"), (7, "1 week"), (30, "30 days"), (365, "1 year")]
RANK = {"viewer": 1, "commenter": 2, "editor": 3, "manager": 4}


def can(node: dict | None, role: str) -> bool:
    return bool(node) and RANK.get(node.get("role", ""), 0) >= RANK[role]


# ---- words ------------------------------------------------------------------


def size_text(n: float | None) -> str:
    if n is None:
        return ""
    units = ["B", "KB", "MB", "GB", "TB"]
    i = 0
    while n >= 1000 and i < 4:
        n /= 1000
        i += 1
    return f"{n:.0f} {units[i]}" if i == 0 or n >= 100 else f"{n:.1f} {units[i]}"


def when(seconds: float | None) -> str:
    if not seconds:
        return ""
    t, now = time.localtime(seconds), time.localtime()
    if t[:3] == now[:3]:
        return time.strftime("%H:%M", t)
    return f"{t.tm_mday} {time.strftime('%b' if t.tm_year == now.tm_year else '%b %Y', t)}"


def full_date(seconds: float | None) -> str:
    if not seconds:
        return ""
    t = time.localtime(seconds)
    return f"{t.tm_mday} {time.strftime('%b %Y, %H:%M', t)}"


TYPES = [
    ("doc", "docx doc odt rtf txt md markdown tex"), ("sheet", "xlsx xls ods csv tsv"), ("slides", "pptx ppt odp"), ("pdf", "pdf"),
    ("archive", "zip 7z rar gz tar xz bz2"),
    ("code", "py js mjs ts tsx jsx html htm css scss json xml yaml yml toml ini sh bat ps1 c h cc cpp hpp cs java kt go rs rb "
             "php swift lua luau sql r dart vue svelte ipynb"),
]  # fmt: skip
BY_EXT = {ext: kind for kind, exts in TYPES for ext in exts.split()}


def type_of(node: dict) -> str:
    if node["kind"] == "folder":
        return "folder"
    main = (node.get("mime") or "").split("/")[0]
    if main in ("image", "video", "audio"):
        return "photo" if main == "image" else main
    return BY_EXT.get(node["name"].rsplit(".", 1)[-1].lower(), "file")


def type_pixmap(node: dict, size: int = 20) -> QPixmap:
    kind = type_of(node)
    name = {"folder": "folder-shared" if node.get("shared") else "folder-on", "pdf": "doc"}.get(kind, kind)
    return theme.pixmap(name, kind, size)


# ---- widgets ------------------------------------------------------------------


def label(text: str = "", look: str = "", wrap: bool = False, select: bool = False) -> QLabel:
    made = QLabel(text)
    made.setTextFormat(Qt.TextFormat.PlainText)  # names and comments come from other people
    if look:
        made.setProperty("look", look)
    made.setWordWrap(wrap)
    if select:
        made.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return made


class Elided(QLabel):
    """One line that ends in … when there isn't enough room."""

    def __init__(self, text: str = "", look: str = ""):
        super().__init__()
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setProperty("look", look)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setText(text)

    def setText(self, text: str) -> None:
        self.full = text
        self.setToolTip(text)
        super().setText(text)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setPen(self.palette().color(self.foregroundRole()))
        text = self.fontMetrics().elidedText(self.full, Qt.TextElideMode.ElideMiddle, self.width())
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)


def button(text: str, action: Callable | None = None, look: str = "", icon: str = "") -> QPushButton:
    made = QPushButton(text)
    made.setCursor(Qt.CursorShape.PointingHandCursor)
    made.setAutoDefault(False)
    if look:
        made.setProperty("look", look)
    if icon:
        made.setIcon(theme.icon(icon, "#ffffff" if look == "dock" else "on_accent" if look == "primary" else "danger" if look == "danger" else "text"))
        made.setIconSize(QSize(18, 18))
    if action:
        made.clicked.connect(lambda: action())
    return made


def icon_button(icon: str, tip: str, action: Callable | None = None, color: str = "muted", checkable: bool = False) -> QToolButton:
    made = QToolButton()
    made.setIcon(theme.icon(icon, color))
    made.setIconSize(QSize(20, 20))
    made.setToolTip(tip)
    made.setAccessibleName(tip)
    made.setCheckable(checkable)
    made.setCursor(Qt.CursorShape.PointingHandCursor)
    if action:
        made.clicked.connect(lambda: action())
    return made


def icon_label(name: str, color: str = "muted", size: int = 20) -> QLabel:
    made = QLabel()
    made.setPixmap(theme.pixmap(name, color, size))
    made.setFixedWidth(size + 2)
    return made


def _fill(layout: QLayout, items) -> None:
    for item in items:
        if item is None or item is False:
            continue
        if item == "stretch":
            layout.addStretch(1)
        elif isinstance(item, tuple):  # (widget, stretch)
            layout.addWidget(item[0], item[1])
        elif isinstance(item, QLayout):
            layout.addLayout(item)
        else:
            layout.addWidget(item)


def row(*items, gap: int = 10) -> QHBoxLayout:
    made = QHBoxLayout()
    made.setSpacing(gap)
    _fill(made, items)
    return made


def col(*items, gap: int = 12) -> QVBoxLayout:
    made = QVBoxLayout()
    made.setSpacing(gap)
    _fill(made, items)
    return made


def field(text: str, widget: QWidget, hint: str = "") -> QVBoxLayout:
    title = label(text, "strong")
    title.setBuddy(widget)
    widget.setAccessibleName(text)
    return col(title, widget, label(hint, "muted", wrap=True) if hint else None, gap=5)


def text_input(value: str = "", hint: str = "", password: bool = False) -> QLineEdit:
    made = QLineEdit(value)
    made.setPlaceholderText(hint)
    if password:
        made.setEchoMode(QLineEdit.EchoMode.Password)
    return made


def chooser(options: list[tuple], value=None) -> QComboBox:
    made = QComboBox()
    for data, text in options:
        made.addItem(text, data)
    made.setCurrentIndex(max(0, made.findData(value)))
    return made


def card(*items, on: bool = False) -> QFrame:
    made = QFrame()
    made.setObjectName("card")
    made.setProperty("on", on)
    layout = col(*items, gap=10)
    layout.setContentsMargins(14, 12, 14, 12)
    made.setLayout(layout)
    return made


def copy_text(text: str) -> None:
    QGuiApplication.clipboard().setText(text)


def copy_row(text: str, title: str = "Copy") -> QHBoxLayout:
    code = label(text, "code", wrap=len(text) < 60 and "\n" in text, select=True)
    if len(text) > 34 and "\n" not in text:
        code = text_input(text)
        code.setReadOnly(True)
        code.setCursorPosition(0)
    copy = button(title, icon="copy")

    def done() -> None:
        copy_text(text)
        copy.setText("Copied")
        QTimer.singleShot(1500, copy, lambda: copy.setText(title))

    copy.clicked.connect(done)
    return row((code, 1), copy)


def avatar(name: str, size: int = 32, picture: bytes | None = None) -> QPixmap:
    ratio = QGuiApplication.instance().devicePixelRatio()
    out = QPixmap(round(size * ratio), round(size * ratio))
    out.setDevicePixelRatio(ratio)
    out.fill(Qt.GlobalColor.transparent)
    painter = QPainter(out)
    painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
    path = QPainterPath()
    path.addEllipse(0, 0, size, size)
    painter.setClipPath(path)
    photo = QPixmap()
    if picture and photo.loadFromData(picture):
        painter.drawPixmap(0, 0, size, size, photo)
    else:
        painter.fillRect(0, 0, size, size, QColor(theme.C["accent"]))
        painter.setPen(QColor(theme.C["on_accent"]))
        font = painter.font()
        font.setPixelSize(round(size * 0.45))
        font.setWeight(font.Weight.DemiBold)
        painter.setFont(font)
        painter.drawText(0, 0, size, size, Qt.AlignmentFlag.AlignCenter, (name or "?")[0].upper())
    painter.end()
    return out


def avatar_label(name: str, size: int = 32) -> QLabel:
    made = QLabel()
    made.setPixmap(avatar(name, size))
    made.setFixedSize(size, size)
    return made


def clear(layout: QLayout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        if item.widget():
            item.widget().hide()
            item.widget().deleteLater()
        elif item.layout():
            clear(item.layout())
            item.layout().deleteLater()


class Pane(QScrollArea):
    """A scrolling column that shows what a background request brings back."""

    def __init__(self, load: Callable | None = None, draw: Callable | None = None):
        super().__init__()
        self.load, self.draw = load, draw
        self.heading = ""
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        self.column = QVBoxLayout(body)
        self.column.setContentsMargins(6, 14, 12, 14)
        self.column.setSpacing(12)
        self.setWidget(body)
        body.setAutoFillBackground(False)  # setWidget() turns it on, which would hide the panel's color
        self.viewport().setAutoFillBackground(False)
        self.request = 0

    def show_items(self, *items) -> None:
        clear(self.column)
        if self.heading:
            self.column.addWidget(label(self.heading, "title"))
        _fill(self.column, items)
        self.column.addStretch(1)

    def reload(self) -> None:
        self.request += 1
        current = self.request
        if self.load is None:
            self.show_items(*self.draw(None))
            return

        def ok(data) -> None:
            if current == self.request:
                place = self.verticalScrollBar().value()
                self.show_items(*self.draw(data))
                QTimer.singleShot(0, self, lambda: self.verticalScrollBar().setValue(place))

        def failed(error) -> None:
            if current == self.request:
                self.show_items(label(message_of(error), "error", wrap=True), button("Try again", self.reload))

        run(self, self.load, ok, failed)


def scrolling(widget: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setWidget(widget)
    widget.setAutoFillBackground(False)
    area.viewport().setAutoFillBackground(False)
    return area


class Attempts:
    """For pages and dialogs with an error line at the bottom."""

    def say(self, text: str) -> None:
        self.error.setText(text)
        self.error.setVisible(bool(text))

    def attempt(self, work: Callable, ok: Callable | None = None, sender: QPushButton | None = None) -> None:
        """Run a server call. Errors are shown in the dialog, which stays open."""
        self.say("")
        if sender:
            sender.setEnabled(False)

        def finish(result=None, error=None) -> None:
            if sender:
                sender.setEnabled(True)
            if getattr(error, "code", "") == "verify":  # the account has two-factor login
                ask_code(self, error.client, lambda: self.attempt(work, ok, sender))
            elif error:
                self.say(message_of(error))
            elif ok:
                ok(result)

        run(self, work, finish, lambda e: finish(error=e))


class Dialog(Attempts, QDialog):
    grows = False

    def __init__(self, parent: QWidget | None, title: str, width: int = 520, height: int = 0):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(title)
        self.setMinimumWidth(width)
        self.column = QVBoxLayout(self)
        self.column.setContentsMargins(22, 18, 22, 18)
        self.column.setSpacing(12)
        if height:
            self.resize(width, height)
        self.grows = not height
        self.error = label("", "error", wrap=True)
        self.error.hide()

    def event(self, event) -> bool:
        """Qt doesn't make a window taller when wrapped text or new rows need more room."""
        done = super().event(event)
        if self.grows and event.type() in (QEvent.Type.LayoutRequest, QEvent.Type.Show):
            wanted = self.column.totalHeightForWidth(self.width()) if self.column.hasHeightForWidth() else self.column.totalSizeHint().height()
            if wanted > self.height():
                self.resize(self.width(), wanted)
        return done

    def fill(self, *items) -> Dialog:
        _fill(self.column, items)
        return self


def ask_code(parent: QWidget, client: CloudClient, done: Callable[[], None]) -> None:
    """Ask for the two-factor code that a change to the account needs, then go on with done."""
    box = Dialog(parent, "Two-factor code", 420)
    code, hint = text_input(), label("One moment…", "muted", wrap=True)

    def where() -> None:
        """The server says where the code is, and sends it if it goes by email."""

        def told(e: Exception) -> None:
            if getattr(e, "code", "") == "need_code":
                hint.setText(e.message if e.by == "email" else "From your authenticator app, or a backup code.")
                again.setVisible(e.by == "email")
            else:
                hint.setText("")
                box.say(message_of(e))

        box.say("")
        run(box, lambda: client.post("/me/verify"), lambda _: accepted(), told)

    def accepted(_=None) -> None:
        box.accept()
        done()

    def send() -> None:
        if code.text().strip():
            box.attempt(lambda: client.post("/me/verify", code=code.text()), accepted, go)

    again, go = button("Send a new code", where, "link"), button("Continue", send, "primary")
    again.hide()
    code.returnPressed.connect(go.click)
    box.fill(label("Changes to your account need your two-factor code.", wrap=True), field("Two-factor code", code), hint, row(again, "stretch"),
             box.error, row("stretch", button("Cancel", box.reject), go))  # fmt: skip
    box.open()
    code.setFocus()
    where()


class TabbedDialog(Dialog):
    def __init__(self, parent: QWidget | None, title: str, tabs: list[tuple[str, Pane]], first: int = 0, width: int = 640, height: int = 560):
        super().__init__(parent, title, width, height)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        for name, pane in tabs:
            self.tabs.addTab(pane, name)
        self.tabs.currentChanged.connect(lambda i: self.tabs.widget(i).reload())
        self.fill(self.tabs, self.error)
        self.tabs.setCurrentIndex(first)
        if first == 0:
            tabs[0][1].reload()


def ask(parent: QWidget, title: str, text: str, done: Callable[[str], None], value: str = "", ok: str = "Save", password: bool = False) -> None:
    box = Dialog(parent, title, 400)
    entry = text_input(value, password=password)

    def accept() -> None:
        answer = entry.text() if password else entry.text().strip()
        if answer:
            box.accept()
            done(answer)

    entry.returnPressed.connect(accept)
    box.fill(field(text, entry), row("stretch", button("Cancel", box.reject), button(ok, accept, "primary")))
    dot = value.rfind(".")
    box.open()
    entry.setFocus()
    entry.setSelection(0, dot if dot > 0 else len(value))


def confirm(parent: QWidget, title: str, text: str, ok: str, done: Callable[[], None]) -> None:
    box = QMessageBox(parent)
    box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setWindowTitle(title)
    box.setText(title)
    box.setInformativeText(text)
    yes = box.addButton(ok, QMessageBox.ButtonRole.DestructiveRole)
    box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
    box.buttonClicked.connect(lambda clicked: done() if clicked is yes else None)
    box.open()


def check(text: str, on: bool = False) -> QCheckBox:
    made = QCheckBox(text)
    made.setChecked(on)
    return made


