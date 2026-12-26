"""Opens files inside the app: photos, videos, music, PDFs, documents, text and code."""

from __future__ import annotations

from PySide6.QtCore import QBuffer, QByteArray, QEvent, QIODevice, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QKeySequence,
    QPainter,
    QPixmap,
    QShortcut,
    QSyntaxHighlighter,
    QTextCharFormat,
    QTextCursor,
)  # fmt: skip
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QSizePolicy,
    QSlider,
    QStackedLayout,
    QStyle,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)  # fmt: skip

from strontium import ot
from strontium.client.api import CloudClient
from strontium.server.files import is_text_name

from . import theme
from .live import LiveText
from .mediaproxy import MediaProxy
from .tasks import message_of, run
from .widgets import Elided, button, can, clear, icon_button, label, row, type_of, type_pixmap

OFFICE = set("docx doc odt rtf xlsx xls ods pptx ppt odp".split())
HIGHLIGHT_LIMIT = 200_000


class Picture(QWidget):
    """Shows a photo as large as fits. The wheel zooms, dragging moves."""

    def __init__(self, image: QPixmap):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.image, self.zoom, self.shift, self.grab_at = image, 1.0, None, None

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        fit = min(self.width() / self.image.width(), self.height() / self.image.height(), 1.0) * self.zoom
        w, h = self.image.width() * fit, self.image.height() * fit
        x, y = (self.width() - w) / 2, (self.height() - h) / 2
        if self.shift:
            x, y = x + self.shift.x(), y + self.shift.y()
        painter.drawPixmap(int(x), int(y), int(w), int(h), self.image)

    def wheelEvent(self, event) -> None:
        self.zoom = min(12.0, max(1.0, self.zoom * (1.2 if event.angleDelta().y() > 0 else 1 / 1.2)))
        if self.zoom == 1.0:
            self.shift = None
        self.update()

    def mousePressEvent(self, event) -> None:
        self.grab_at = event.position()

    def mouseMoveEvent(self, event) -> None:
        if self.grab_at and self.zoom > 1:
            move = event.position() - self.grab_at
            self.shift = self.shift + move if self.shift else move
            self.grab_at = event.position()
            self.update()


class Player(QWidget):
    def __init__(self, url: str, video: bool, failed):
        super().__init__()
        from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
        from PySide6.QtMultimediaWidgets import QVideoWidget

        self.player = QMediaPlayer(self)
        self.sound = QAudioOutput(self)
        self.player.setAudioOutput(self.sound)
        self.toggle = icon_button("pause", "Play or pause", self._toggle, "#ffffff")
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setAccessibleName("Position")
        self.time = QLabel("0:00")
        self.time.setStyleSheet("color: #c4cddc")
        volume = QSlider(Qt.Orientation.Horizontal)
        volume.setAccessibleName("Volume")
        volume.setToolTip("Volume")
        volume.setRange(0, 100)
        volume.setValue(80)
        volume.setFixedWidth(100)
        volume.valueChanged.connect(lambda v: self.sound.setVolume(v / 100))
        self.sound.setVolume(0.8)
        layout = QVBoxLayout(self)
        if video:
            screen = QVideoWidget()
            self.player.setVideoOutput(screen)
            layout.addWidget(screen, 1)
        else:
            picture = QLabel()
            picture.setPixmap(theme.pixmap("audio", "#58c0cf", 120))
            picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(picture, 1)
        layout.addLayout(row(self.toggle, (self.slider, 1), self.time, volume))
        self.player.durationChanged.connect(lambda d: self.slider.setRange(0, d))
        self.player.positionChanged.connect(self._moved)
        self.slider.sliderMoved.connect(self.player.setPosition)
        self.player.errorOccurred.connect(lambda *_: failed("This file can't be played on this computer."))
        self.player.playbackStateChanged.connect(self._state)
        self.player.setSource(QUrl(url))
        self.player.play()

    def _toggle(self) -> None:
        playing = self.player.playbackState() == self.player.PlaybackState.PlayingState
        self.player.pause() if playing else self.player.play()

    def _state(self, state) -> None:
        if state == self.player.PlaybackState.PlayingState:
            self.toggle.setIcon(theme.icon("pause", "#ffffff"))
        else:
            self.toggle.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaPlay))

    def _moved(self, ms: int) -> None:
        if not self.slider.isSliderDown():
            self.slider.setValue(ms)
        clock = [f"{n // 60000}:{n // 1000 % 60:02}" for n in (ms, self.player.duration())]
        self.time.setText(" / ".join(clock))

    def close_media(self) -> None:
        self.player.stop()
        self.player.setSource(QUrl())


class Highlighter(QSyntaxHighlighter):
    """Colors code with Pygments. The whole text is read at once, so multi-line strings come out right."""

    def __init__(self, document, name: str):
        super().__init__(document)
        self.lines: list[list[tuple[int, int, str]]] = []
        self.lexer = None
        try:
            from pygments.lexers import get_lexer_for_filename

            self.lexer = get_lexer_for_filename(name, stripnl=False, ensurenl=False)
        except Exception:  # Pygments missing, or it doesn't know this kind of file
            pass
        self.formats = {}
        for key, color in (("Keyword", "code"), ("Name.Function", "doc"), ("Name.Class", "doc"), ("Literal.String", "sheet"),
                           ("Literal.Number", "slides"), ("Comment", "muted"), ("Name.Tag", "video"), ("Generic.Heading", "doc")):  # fmt: skip
            made = QTextCharFormat()
            made.setForeground(QColor(theme.C[color]))
            made.setFontItalic(key == "Comment")
            self.formats[key] = made

    def read(self, text: str) -> None:
        if self.lexer is None or len(text) > HIGHLIGHT_LIMIT:
            return
        lines: list[list[tuple[int, int, str]]] = [[]]
        at = 0
        for kind, value in self.lexer.get_tokens(text):
            name = str(kind)[6:]
            key = next((k for k in self.formats if name.startswith(k)), "")
            for i, part in enumerate(value.split("\n")):
                if i:
                    lines.append([])
                    at = 0
                width = len(part.encode("utf-16-le")) // 2
                if key and part:
                    lines[-1].append((at, width, key))
                at += width
        if lines != self.lines:
            self.lines = lines
            self.rehighlight()

    def highlightBlock(self, text: str) -> None:
        number = self.currentBlock().blockNumber()
        if number < len(self.lines):
            for start, length, key in self.lines[number]:
                self.setFormat(start, length, self.formats[key])


class SafeBrowser(QTextBrowser):
    """Shows formatted text without loading anything it refers to."""

    def __init__(self):
        super().__init__()
        self.setOpenLinks(False)

    def loadResource(self, kind, url):
        return super().loadResource(kind, url) if url.scheme() == "data" else None


def utf16(text: str) -> int:
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


class Editor(QFrame):
    failed = Signal(str)

    def __init__(self, client: CloudClient, node: dict):
        super().__init__()
        self.setObjectName("editor")
        self.applying = False
        self.status = label("Opening…", "muted")
        self.people = QHBoxLayout()
        self.area = QPlainTextEdit()
        self.area.setReadOnly(True)
        self.area.setAccessibleName(node["name"])
        font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        font.setStyleHint(QFont.StyleHint.Monospace)
        self.area.setStyleSheet(f"font-family: '{font.family()}'; font-size: 14px;")
        self.area.setTabStopDistance(self.area.fontMetrics().horizontalAdvance("    "))
        self.reader = SafeBrowser()
        self.stack = QStackedLayout()
        self.stack.addWidget(self.area)
        self.stack.addWidget(self.reader)
        bar = row(self.status, "stretch", self.people)
        bar.setContentsMargins(14, 8, 10, 8)
        if node["name"].lower().endswith((".md", ".markdown")):
            self.flip = button("Show formatted", self._flip)
            bar.addWidget(self.flip)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addLayout(bar)
        layout.addLayout(self.stack, 1)
        self.colors = Highlighter(self.area.document(), node["name"])
        self.color_timer = QTimer(self, singleShot=True, interval=250)
        self.color_timer.timeout.connect(lambda: self.colors.read(self.live.text or ""))
        self.live = LiveText(client, node["id"], self)
        self.live.text_changed.connect(self._apply)
        self.live.status_changed.connect(self.status.setText)
        self.live.people_changed.connect(self._show_people)
        self.live.closed.connect(self.failed)
        self.area.textChanged.connect(self._typed)

    def _flip(self) -> None:
        formatted = self.stack.currentIndex() == 0
        if formatted:
            self.reader.setMarkdown(self.live.text or "")
        self.stack.setCurrentIndex(int(formatted))
        self.flip.setText("Edit" if formatted else "Show formatted")

    def _typed(self) -> None:
        if self.applying or self.live.text is None:
            return
        # toPlainText() would turn non-breaking spaces into normal ones.
        text = self.area.document().toRawText().replace("\u2029", "\n")
        if text != self.live.text:
            self.live.edit(text)
            self.color_timer.start()

    def _apply(self, op: ot.Op | None, can_edit: bool) -> None:
        self.applying = True
        if op is None:
            self.area.setPlainText(self.live.text)
        elif not ot.is_noop(op):
            before = self.area.document().toRawText().replace("\u2029", "\n")
            cursor = QTextCursor(self.area.document())  # separate, so the person's own cursor stays put
            cursor.beginEditBlock()
            at = seen = 0
            for part in op:
                if isinstance(part, str):
                    cursor.setPosition(at)
                    cursor.insertText(part)
                    at += utf16(part)
                    continue
                width = utf16(before[seen : seen + abs(part)])
                seen += abs(part)
                if part > 0:
                    at += width
                else:
                    cursor.setPosition(at)
                    cursor.setPosition(at + width, QTextCursor.MoveMode.KeepAnchor)
                    cursor.removeSelectedText()
            cursor.endEditBlock()
        self.applying = False
        self.area.setReadOnly(not can_edit)
        if self.stack.currentIndex():
            self.reader.setMarkdown(self.live.text or "")
        self.color_timer.start()

    def _show_people(self, names: list[str]) -> None:
        clear(self.people)
        for name in names:
            self.people.addWidget(label(name, "pill-ok"))

    def close_media(self) -> None:
        self.live.close()


class Preview(QWidget):
    """Covers the window. The arrow keys go to the next and previous file."""

    closed = Signal()

    def __init__(self, parent: QWidget, client: CloudClient, media: MediaProxy, nodes: list[dict], start: dict, actions: dict):
        super().__init__(parent)
        self.client, self.media, self.nodes, self.actions = client, media, nodes, actions
        self.index = next((i for i, n in enumerate(nodes) if n["id"] == start["id"]), 0)
        self.current: QWidget | None = None
        self.setAutoFillBackground(False)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.sign, self.title = QLabel(), Elided()
        self.title.setStyleSheet("color: #eef2f8; font-weight: 600; font-size: 14px")
        light = "#c4cddc"
        self.share = icon_button("share", "Share", lambda: actions["share"](self.node), light)
        head = row(icon_button("back", "Close preview", self.close_preview, light), self.sign, (self.title, 1), self.share,
                   icon_button("info", "Comments and details", self._details, light),
                   icon_button("download", "Download", lambda: actions["download"]([self.node]), light), gap=8)  # fmt: skip
        self.back = icon_button("back", "Previous", lambda: self.step(-1), light)
        self.next = icon_button("chevron", "Next", lambda: self.step(1), light)
        self.stage = QVBoxLayout()
        middle = QHBoxLayout()
        middle.addWidget(self.back)
        middle.addLayout(self.stage, 1)
        middle.addWidget(self.next)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 14)
        layout.addLayout(head)
        layout.addLayout(middle, 1)
        for button_ in self.findChildren(QWidget):
            if button_.metaObject().className() == "QToolButton":
                button_.setStyleSheet("QToolButton:hover, QToolButton:focus { background: #2a3140; }")
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, self.close_preview, context=Qt.ShortcutContext.WidgetWithChildrenShortcut)
        parent.installEventFilter(self)
        self.setGeometry(parent.rect())
        self.show()
        self.raise_()
        self.setFocus()
        self.load()

    @property
    def node(self) -> dict:
        return self.nodes[self.index]

    def eventFilter(self, watched, event) -> bool:
        if event.type() == QEvent.Type.Resize:
            self.setGeometry(watched.rect())
        return False

    def paintEvent(self, event) -> None:
        QPainter(self).fillRect(self.rect(), QColor(20, 24, 32))

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            self.step(1 if event.key() == Qt.Key.Key_Right else -1)

    def step(self, by: int) -> None:
        if 0 <= self.index + by < len(self.nodes):
            self.index += by
            self.load()

    def _details(self) -> None:
        node = self.node
        self.close_preview()
        self.actions["details"](node)

    def close_preview(self) -> None:
        self._put(None)
        self.media.forget()
        self.parent().removeEventFilter(self)
        self.hide()
        self.closed.emit()
        self.deleteLater()

    def _put(self, widget: QWidget | None) -> None:
        if self.current:
            if hasattr(self.current, "close_media"):
                self.current.close_media()
            self.current.hide()
            self.current.deleteLater()
        self.current = widget
        if widget:
            self.stage.addWidget(widget)

    def _say(self, text: str, offer: bool = True) -> None:
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setSpacing(14)
        layout.addStretch(1)
        words = label(text, wrap=True)
        words.setStyleSheet("color: #eef2f8; font-size: 15px")
        words.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(words)
        if offer:
            node = self.node
            layout.addWidget(button("Download", lambda: self.actions["download"]([node]), "primary"), 0, Qt.AlignmentFlag.AlignCenter)
        layout.addStretch(1)
        self._put(box)

    def _fetch(self, work, show) -> None:
        """Load in the background. The answer is dropped if the person moved on."""
        node = self.node
        self._say("Loading…", offer=False)

        def ok(data) -> None:
            if self.node is node:
                show(data)

        def failed(error) -> None:
            if self.node is node:
                self._say(message_of(error))

        run(self, work, ok, failed)

    def load(self) -> None:
        node, kind = self.node, type_of(self.node)
        self.sign.setPixmap(type_pixmap(node))
        self.title.setText(node["name"])
        self.share.setVisible(can(node, "manager"))
        for arrow, there in ((self.back, self.index > 0), (self.next, self.index < len(self.nodes) - 1)):
            arrow.setEnabled(there)
        ext = node["name"].rsplit(".", 1)[-1].lower()
        base = f"/nodes/{node['id']}"
        if kind == "photo":
            self._fetch(lambda: self.client.bytes(f"{base}/thumb", size=1600), self._show_picture)
        elif kind in ("video", "audio"):
            self._put(Player(self.media.url(node), kind == "video", lambda text: QTimer.singleShot(0, self, lambda: self._say(text))))
        elif kind == "pdf":
            self._fetch(lambda: self.client.bytes(f"{base}/content"), self._show_pdf)
        elif is_text_name(node["name"]):
            editor = Editor(self.client, node)
            editor.failed.connect(lambda text: QTimer.singleShot(0, self, lambda: self._say(text)))
            self._put(editor)
            editor.area.setFocus()
        elif ext in OFFICE:
            self._fetch(lambda: self.client.send("GET", f"/api{base}/preview", timeout=120).content, self._show_document)
        else:
            self._say("There is no preview for this kind of file.")

    def _show_picture(self, data: bytes) -> None:
        image = QPixmap()
        if image.loadFromData(data):
            self._put(Picture(image))
        else:
            self._say("This picture can't be shown.")

    def _show_document(self, data: bytes) -> None:
        if data.startswith(b"%PDF"):
            self._show_pdf(data)
            return
        browser = SafeBrowser()
        browser.setStyleSheet("background: white; color: #1c1e21; border-radius: 8px; padding: 20px;")
        browser.setHtml(data.decode("utf-8", "replace"))
        self._put(browser)

    def _show_pdf(self, data: bytes) -> None:
        from PySide6.QtPdf import QPdfDocument
        from PySide6.QtPdfWidgets import QPdfView

        view = QPdfView()
        document, buffer = QPdfDocument(view), QBuffer(view)
        buffer.setData(QByteArray(data))
        buffer.open(QIODevice.OpenModeFlag.ReadOnly)
        document.load(buffer)
        if document.pageCount() < 1:
            self._say("This PDF is damaged or needs a password.")
            return
        view.setDocument(document)
        view.setPageMode(QPdfView.PageMode.MultiPage)
        view.setMinimumSize(QSize(200, 200))
        view.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._put(view)
        # Only once the view has its real size can it work out how large a page should be.
        QTimer.singleShot(0, view, lambda: view.setZoomMode(QPdfView.ZoomMode.FitToWidth))
