"""The main window: folders on the left, files in the middle, details on the right."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QByteArray, QItemSelectionModel, QPoint, QSize, QStandardPaths, Qt, QTimer, Signal
from PySide6.QtGui import QDesktopServices, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)  # fmt: skip

from strontium.client.api import ApiError, CloudClient
from strontium.client.photos import PhotoBackup
from strontium.client.sync import SyncFolder, SyncRunner

from . import dialogs, theme
from .config import Config, config_dir
from .connect import bare_code
from .details import Details
from .files import NODE, FileModel, GridView, ListView
from .mediaproxy import MediaProxy
from .preview import Preview
from .settings import SettingsPage
from .side import PAGES, RailButton, Side
from .tasks import message_of, run
from .transfers import Transfers
from .widgets import (
    Elided,
    ask,
    avatar,
    button,
    can,
    clear,
    confirm,
    copy_text,
    icon_button,
    label,
    row,
    scrolling,
    size_text,
    text_input,
)

SORTS = ["Name", "Changed by", "Last changed", "Size"]  # the columns of FileModel
EMPTY = {
    "folder": ("folder", "This folder is empty", "Drop files here, or press Add to add something."),
    "shared": ("people", "Nothing is shared with you yet", "When someone shares a file or gives you a key, it shows up here."),
    "recent": ("clock", "No recent files", ""),
    "starred": ("star", "Nothing starred", "Star the files and folders you use most."),
    "photos": ("photo", "No photos yet", "Turn on photo backup to copy photos from this computer."),
    "trash": ("trash", "The trash is empty", "Deleted items stay here for 30 days."),
    "search": ("search", "Nothing found", "Search looks at names and at the words inside text and Office files."),
}


def drop_menu(parent: QWidget, items: list, at: QPoint) -> None:
    """items are (icon, text, action), "-" for a line, or None."""
    menu = QMenu(parent)
    menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    for item in items:
        if item == "-":
            menu.addSeparator()
        elif item:
            action = menu.addAction(theme.icon(item[0], "muted") if item[0] else QIcon(), item[1])
            action.triggered.connect(lambda _=False, do=item[2]: do())
    menu.popup(at)


def downloads_folder() -> Path:
    folder = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation))
    return folder if folder.is_dir() else Path.home()


class Window(QMainWindow):
    signed_out = Signal()
    look_chosen = Signal(str, str)  # light or dark, and the color
    change_wanted = Signal()  # another server
    quit_wanted = Signal()
    sync_changed = Signal()
    _sync_news = Signal(object, str, str, list)
    _photo_news = Signal(object, str, str)

    def __init__(self, config: Config, client: CloudClient, me: dict):
        super().__init__()
        self.config, self.client, self.me = config, client, me
        self.view, self.query = me["root_id"], ""  # a folder id or the name of a page
        self.page = "folder"
        self.folder: dict | None = None
        self.nodes: list[dict] = []
        self.drives: list[dict] = []
        self.history: list[tuple[str, str]] = []
        self.revision = None
        self.request = 0
        self.preview: Preview | None = None
        self.media = MediaProxy(client)
        self.picture: bytes | None = None
        self.syncer: SyncRunner | None = None
        self.backup: PhotoBackup | None = None
        self.sync_state: tuple[str, str, list[str]] = ("off", "", [])
        self.photo_state = ("off", "")
        self._sync_news.connect(self._sync_told)
        self._photo_news.connect(self._photos_told)
        self.setWindowTitle(me["cloud_name"])
        self.resize(1180, 760)
        if config["geometry"]:
            self.restoreGeometry(QByteArray.fromBase64(config["geometry"].encode()))
        self._build()
        self.poll = QTimer(self, interval=5000)
        self.poll.timeout.connect(self._poll)
        self.poll.start()
        self.reload_me()
        self.go(me["root_id"])
        self.start_sync()
        self.start_photos()

    # ---- layout --------------------------------------------------------------

    def _build(self) -> None:
        self.rail = QFrame()
        self.rail.setObjectName("rail")
        rail = QVBoxLayout(self.rail)
        rail.setContentsMargins(8, 12, 8, 12)
        rail.setSpacing(4)
        logo = QLabel()
        logo.setPixmap(theme.app_icon().pixmap(38, 38))
        rail.addWidget(logo, 0, Qt.AlignmentFlag.AlignHCenter)
        rail.addSpacing(10)
        self.pages = {"folder": RailButton("folder", "Files", "Files", lambda: self.go(self.me["root_id"]))}
        for name, (icon, text, tip) in PAGES.items():
            self.pages[name] = RailButton(icon, text, tip, lambda name=name: self.go(name))
        self.pages["trash"].setAcceptDrops(True)
        self.pages["trash"].dropped.connect(self.trash)
        self.pages["settings"] = RailButton("gear", "Settings", "Settings", self.open_settings)
        for name, entry in self.pages.items():
            if name == "settings":
                rail.addStretch(1)
                self.sync_button = RailButton("sync", "Sync", "Sync and photo backup", lambda: self.open_settings("sync"))
                self.sync_button.setCheckable(False)
                rail.addWidget(self.sync_button, 0, Qt.AlignmentFlag.AlignHCenter)
            rail.addWidget(entry, 0, Qt.AlignmentFlag.AlignHCenter)
        self.face = QToolButton()
        self.face.setToolTip("Your account")
        self.face.setAccessibleName("Your account")
        self.face.setIconSize(QSize(36, 36))
        self.face.setCursor(Qt.CursorShape.PointingHandCursor)
        self.face.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.face.clicked.connect(self._account_menu)
        rail.addWidget(self.face, 0, Qt.AlignmentFlag.AlignHCenter)

        self.name = Elided(self.me["cloud_name"], "heading")
        self.name.setContentsMargins(8, 0, 0, 6)
        self.side = Side()
        self.side.opened.add(self.me["root_id"])
        self.side.folder_chosen.connect(self.go)
        self.side.branch_opened.connect(lambda _: self.refresh())
        self.side.dropped.connect(self.dropped)
        self.side.menu_wanted.connect(lambda n, at: drop_menu(self, self._actions([n]), at))
        self.meter = QProgressBar()
        self.meter.setTextVisible(False)
        self.used = label("", "muted")
        folders = QWidget()
        folders_column = QVBoxLayout(folders)
        folders_column.setContentsMargins(0, 0, 0, 0)
        folders_column.setSpacing(10)
        folders_column.addWidget(self.side, 1)
        folders_column.addWidget(self.meter)
        folders_column.addWidget(self.used)
        self.settings = SettingsPage(self)
        self.section_buttons: dict[str, QPushButton] = {}
        sections = QWidget()
        sections_column = QVBoxLayout(sections)
        sections_column.setContentsMargins(0, 0, 0, 0)
        sections_column.setSpacing(1)
        group = ""
        for part, name, icon, text in self.settings.sections:
            if part != group:
                title = label(part, "muted")
                title.setContentsMargins(8, 12 if group else 0, 0, 4)
                sections_column.addWidget(title)
                group = part
            pick = self.section_buttons[name] = button(text, lambda name=name: self.open_settings(name), "page", icon)
            pick.setCheckable(True)
            sections_column.addWidget(pick)
        sections_column.addStretch(1)
        self.left = QStackedWidget()
        self.left.addWidget(folders)
        self.left.addWidget(scrolling(sections))
        left_box = QWidget()
        left_box.setFixedWidth(246)
        left = QVBoxLayout(left_box)
        left.setContentsMargins(12, 20, 10, 16)
        left.setSpacing(10)
        left.addWidget(self.name)
        left.addWidget(self.left, 1)

        self.crumbs = row(gap=0)
        self.title = Elided("", "title")
        self.members = icon_button("people", "Members", self._members)
        self.search = text_input(hint="Search")
        self.search.setObjectName("search")
        self.search.setAccessibleName("Search")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(theme.icon("search", "muted"), self.search.ActionPosition.LeadingPosition)
        self.search.setFixedWidth(230)
        self.search_timer = QTimer(self, singleShot=True, interval=300)
        self.search_timer.timeout.connect(self._search)
        self.search.textEdited.connect(lambda _: self.search_timer.start())
        self.search.returnPressed.connect(self._search)
        self.new = button("Add", self._new_menu, "primary", "plus")
        where = QVBoxLayout()
        where.setSpacing(0)
        where.addStretch(1)
        where.addLayout(self.crumbs)
        where.addLayout(row((self.title, 1), self.members))
        self.top = QWidget()
        self.top.setFixedHeight(78)
        top = QHBoxLayout(self.top)
        top.setContentsMargins(26, 12, 22, 6)
        top.setSpacing(10)
        top.addLayout(where, 1)
        top.addWidget(self.search, 0, Qt.AlignmentFlag.AlignBottom)
        top.addWidget(self.new, 0, Qt.AlignmentFlag.AlignBottom)

        self.count = label("", "muted")
        self.extra = row(gap=6)
        self.sorter = button("Name", self._sort_menu, "tool", "sort")
        self.as_list = icon_button("list", "List", lambda: self._look(False), checkable=True)
        self.as_grid = icon_button("grid", "Cards", lambda: self._look(True), checkable=True)
        self.switch = QFrame()
        self.switch.setObjectName("switch")
        switch = QHBoxLayout(self.switch)
        switch.setContentsMargins(2, 2, 2, 2)
        switch.setSpacing(0)
        switch.addWidget(self.as_list)
        switch.addWidget(self.as_grid)
        self.info = icon_button("info", "Details", self.toggle_details, checkable=True)
        self.tools = QFrame()
        self.tools.setObjectName("tools")
        self.tools.setFixedHeight(48)
        tools = QHBoxLayout(self.tools)
        tools.setContentsMargins(26, 2, 22, 8)
        tools.addWidget(self.count, 1)
        tools.addLayout(self.extra)
        tools.addWidget(self.sorter)
        tools.addWidget(self.switch)
        tools.addWidget(self.info)

        self.model = FileModel(self.client)
        self.list, self.grid = ListView(self.model), GridView(self.model)
        self.grid.setSelectionModel(self.list.selectionModel())
        self.list.selectionModel().selectionChanged.connect(lambda *_: self._selected())
        for view in (self.list, self.grid):
            view.doubleClicked.connect(lambda index: self.open(index.data(NODE)))
            view.customContextMenuRequested.connect(lambda at, v=view: self._context(v, at))
            view.dropped.connect(self.dropped)
        self.note = QWidget()
        self.note_column = QVBoxLayout(self.note)
        self.stack = QStackedWidget()
        for view in (self.list, self.grid, self.note):
            self.stack.addWidget(view)
        self.list.setFocus()
        self.grid.setViewportMargins(14, 8, 14, 0)
        self.files = QWidget()
        files = QVBoxLayout(self.files)
        files.setContentsMargins(0, 0, 0, 0)
        files.setSpacing(0)
        files.addWidget(self.top)
        files.addWidget(self.tools)
        files.addWidget(self.stack, 1)
        self.dock = QFrame(self.files)  # floats over the files, so the list never moves under the pointer
        self.dock.setObjectName("dock")
        self.dock_row = QHBoxLayout(self.dock)
        self.dock_row.setContentsMargins(16, 5, 6, 5)
        self.dock_row.setSpacing(2)
        self.dock.hide()
        self.details = Details(self)
        self.details.setVisible(self.config["details"])
        self.info.setChecked(self.config["details"])
        browse = QWidget()
        browse_row = QHBoxLayout(browse)
        browse_row.setContentsMargins(0, 0, 0, 0)
        browse_row.setSpacing(0)
        browse_row.addWidget(self.files, 1)
        browse_row.addWidget(self.details)
        self.main = QStackedWidget()
        self.main.addWidget(browse)
        self.main.addWidget(self.settings)
        panel = QFrame()
        panel.setObjectName("panel")
        panel_row = QHBoxLayout(panel)
        panel_row.setContentsMargins(1, 0, 0, 0)
        panel_row.addWidget(self.main)

        self.root = QWidget()
        whole = QHBoxLayout(self.root)
        whole.setContentsMargins(0, 0, 0, 0)
        whole.setSpacing(0)
        whole.addWidget(self.rail)
        whole.addWidget(left_box)
        whole.addWidget(panel, 1)
        self.setCentralWidget(self.root)
        self.setAcceptDrops(True)
        self.transfers = Transfers(self.root, self.client)
        self.transfers.finished.connect(self.refresh)
        self.transfers.toast = self.toast
        self.transfers.pick_folder = lambda done: dialogs.folder_dialog(self, self.client, "Upload to another folder", "Use this folder", self.drives, lambda i, _: done(i))
        self.transfers.moved.connect(self._place_dock)
        self.toast_box: QFrame | None = None

        for key, do in (
            (QKeySequence.StandardKey.Find, self.search.setFocus), (QKeySequence.StandardKey.Refresh, self.refresh),
            (QKeySequence.StandardKey.Back, self.back),
        ):  # fmt: skip
            QShortcut(QKeySequence(key), self, do)
        for view in (self.list, self.grid):
            for key, do in (
                (Qt.Key.Key_Return, self._open_first), (Qt.Key.Key_Enter, self._open_first), (Qt.Key.Key_Space, self._open_first),
                (Qt.Key.Key_Delete, self._delete_key), (Qt.Key.Key_F2, self._rename_key), (Qt.Key.Key_Backspace, self._up),
            ):  # fmt: skip
                QShortcut(QKeySequence(key), view, do, context=Qt.ShortcutContext.WidgetShortcut)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.transfers.place()
        self._place_dock()

    def _place_dock(self) -> None:
        for i in range(self.dock_row.count()):
            self.dock_row.itemAt(i).widget().show()  # hidden widgets have no size yet
        self.dock_row.activate()
        self.dock.adjustSize()
        room = self.files.width()
        if self.transfers.isVisible():  # stay next to the panel, not under it
            room = min(room, self.files.mapFromGlobal(self.transfers.mapToGlobal(QPoint(0, 0))).x())
        self.dock.move(max(6, (room - self.dock.width()) // 2), self.files.height() - self.dock.height() - 20)

    def dragEnterEvent(self, event) -> None:
        """An empty folder shows a note instead of a list, so the window takes the drop."""
        if event.mimeData().hasUrls() and self.folder and can(self.folder, "editor"):
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        self.dropped([], [Path(u.toLocalFile()) for u in event.mimeData().urls() if u.isLocalFile()], {})

    # ---- loading ---------------------------------------------------------------

    def go(self, view: str, query: str = "") -> None:
        if view != "search":
            self.search.clear()
        if not self.history or self.history[-1] != (view, query):
            if self.history and view == "search" == self.history[-1][0]:
                self.history.pop()
            self.history.append((view, query))
        self.view, self.query = view, query
        self.page = "settings" if view.startswith("settings:") else view if view in PAGES or view == "search" else "folder"
        for name, entry in self.pages.items():
            entry.setChecked(name == ("folder" if self.page == "search" else self.page))
        settings = self.page == "settings"
        self.left.setCurrentIndex(int(settings))
        self.main.setCurrentIndex(int(settings))
        self.list.clearSelection()
        if settings:
            section = view.split(":")[1]
            for name, pick in self.section_buttons.items():
                pick.setChecked(name == section)
                if name == section:
                    pick.setFocus()
            self.request += 1  # an answer for the page before this one comes too late
            self.settings.open(section)
        else:
            self.stack.currentWidget().setFocus()
            self.refresh()

    def open_settings(self, section: str = "profile") -> None:
        self.go(f"settings:{section}")

    def back(self) -> None:
        if len(self.history) > 1:
            self.history.pop()
            self.go(*self.history[-1])

    def _up(self) -> None:
        if self.folder and self.folder["parent_id"]:
            self.go(self.folder["parent_id"])

    def _search(self) -> None:
        words = self.search.text().strip()
        if words:
            self.go("search", words)
        elif self.page == "search":
            self.go(self.me["root_id"])

    def refresh(self, then: Callable | None = None) -> None:
        if self.page == "settings":
            return
        self.request += 1
        current, view, page, query = self.request, self.view, self.page, self.query
        opened = set(self.side.opened)
        client, root = self.client, self.me["root_id"]

        def work() -> dict:
            out = {"revision": client.get("/revision")["revision"], "folder": None}
            if page == "folder":
                out["folder"] = client.get(f"/nodes/{view}")
                out["nodes"] = client.get(f"/nodes/{view}/children")
                opened.update(p["id"] for p in out["folder"]["path"][:-1])
            else:
                out["nodes"] = client.get("/search", q=query) if page == "search" else client.get(f"/{page}")
            out["me"], out["drives"] = client.get("/me"), client.get("/drives")
            out["branches"] = {}
            for node_id in opened | {root}:
                if node_id == view and page == "folder":
                    inside = out["nodes"]
                else:
                    try:
                        inside = client.get(f"/nodes/{node_id}/children")
                    except ApiError as e:
                        if e.status not in (403, 404):
                            raise
                        inside = []  # deleted, or no longer shared
                out["branches"][node_id] = [n for n in inside if n["kind"] == "folder"]
            return out

        def ok(got: dict) -> None:
            if current != self.request:
                return  # something newer is on its way
            self.revision, self.me, self.drives = got["revision"], got["me"], got["drives"]
            self.folder, self.nodes = got["folder"], got["nodes"]
            self.side.opened |= opened
            if self.config.mode == "client":
                self._learn_address()
            self.side.show_tree(self.drives, got["branches"], view)
            self._draw()
            if callable(then):
                then()

        def failed(error: Exception) -> None:
            if current != self.request:
                return
            code = getattr(error, "code", "")
            if code == "signed_out":
                self.signed_out.emit()
            elif code == "not_found" and view != self.me["root_id"]:
                self.toast(message_of(error))
                self.go(self.me["root_id"])
            else:
                self.revision = None
                self._note("drive", "Can't open this right now", message_of(error), button("Try again", self.refresh, "primary"))

        run(self, work, ok, failed)

    def _learn_address(self) -> None:
        """Remember Funnel's address, so the app keeps working away from home."""
        outside = self.me["funnel_url"] if self.me["funnel_access"] != "home" else ""
        if outside and outside not in (self.config["outside_url"], self.client.home_url):
            self.config.set(outside_url=outside)
            self.client.outside_url = outside

    def _poll(self) -> None:
        if not self.isVisible() or self.isMinimized() or self.preview or self.page == "settings":
            return

        def ok(got: dict) -> None:
            if got["revision"] != self.revision:
                self.refresh()

        def failed(error: Exception) -> None:
            if getattr(error, "code", "") == "signed_out":
                self.signed_out.emit()

        run(self, lambda: self.client.get("/revision"), ok, failed)

    def reload_me(self) -> None:
        def ok(got) -> None:
            self.me, self.picture = got
            self.name.setText(self.me["cloud_name"])
            self.setWindowTitle(self.me["cloud_name"])
            self.pages["settings"].show_count(self.me.get("waiting", 0))
            self.face.setIcon(QIcon(avatar(self.me["display_name"], 36, self.picture)))

        def work():
            me = self.client.get("/me")
            return me, self.client.bytes(f"/users/{me['id']}/avatar") if me["has_avatar"] else None

        self.face.setIcon(QIcon(avatar(self.me["display_name"], 36)))
        run(self, work, ok)

    # ---- drawing ------------------------------------------------------------------

    def _draw(self) -> None:
        self.pages["settings"].show_count(self.me.get("waiting", 0))
        kept = {n["id"] for n in self.selection()}
        places = [v.verticalScrollBar().value() for v in (self.list, self.grid)]
        self.model.show(self.nodes, self.page)
        for i, n in enumerate(self.model.nodes):
            if n["id"] in kept:
                self.list.selectionModel().select(
                    self.model.index(i, 0), QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows
                )
        self._draw_crumbs()
        if self.nodes:
            self._show_view()
            for v, place in zip((self.list, self.grid), places, strict=True):
                v.verticalScrollBar().setValue(place)
        else:
            icon, title, text = EMPTY[self.page]
            self._note(icon, title, text if self.page != "folder" or can(self.folder, "editor") else "")
        me = self.me
        limited = me["quota"] is not None
        self.meter.setVisible(limited)
        if limited:
            self.meter.setValue(min(100, int(100 * me["used"] / max(me["quota"], 1))))
        self.used.setText(f"{size_text(me['used'])} of {size_text(me['quota'])} used" if limited else f"{size_text(me['used'])} used")
        self._selected()

    def _show_view(self) -> None:
        grid = self.config["grid"] or self.page == "photos"
        self.stack.setCurrentWidget(self.grid if grid else self.list)
        self.as_list.setChecked(not grid)
        self.as_grid.setChecked(grid)

    def _draw_crumbs(self) -> None:
        clear(self.crumbs)
        clear(self.extra)
        path = self.folder["path"] if self.folder else []
        for i, p in enumerate(path[:-1]):
            if i:
                self.crumbs.addWidget(label("›", "muted"))
            name = p["name"] if len(p["name"]) < 26 else p["name"][:24] + "…"
            self.crumbs.addWidget(button(name, lambda p=p: self.go(p["id"]), "crumb"))
        self.crumbs.addStretch(1)
        self.title.setText(self.folder["name"] if self.folder else f"Results for “{self.query}”" if self.page == "search" else PAGES[self.page][2])
        self.members.setVisible(self._shared_drive() is not None)
        self.count.setText("1 item" if len(self.nodes) == 1 else f"{len(self.nodes)} items")
        self.sorter.setText(SORTS[self.model.key])
        self.sorter.setVisible(self.page not in ("recent", "trash", "photos") and len(self.nodes) > 1)
        self.switch.setVisible(self.page != "photos")
        if self.page == "trash" and self.nodes:
            self.extra.addWidget(button("Empty trash", self._empty_trash, "danger"))
        elif self.page == "photos":
            self.extra.addWidget(button("Photo backup", lambda: self.open_settings("sync"), "tool", "upload"))
        elif self.page == "shared":
            self.extra.addWidget(button("Enter a key", self.redeem, "tool", "key"))

    def _shared_drive(self) -> dict | None:
        return next((d for d in self.drives if self.folder and d["root_id"] == self.folder["id"] and d["kind"] == "shared"), None)

    def _members(self) -> None:
        dialogs.drive_dialog(self, self.client, self._shared_drive(), self.refresh)

    def _sort_menu(self) -> None:
        def by(key: int, down: bool) -> None:
            self.model.sort(key, Qt.SortOrder.DescendingOrder if down else Qt.SortOrder.AscendingOrder)
            self.sorter.setText(SORTS[key])

        key, down = self.model.key, self.model.down
        items = [("check" if i == key else "", text, lambda i=i: by(i, i > 1)) for i, text in enumerate(SORTS)]
        drop_menu(self, [*items, "-", ("sort", "Reverse the order", lambda: by(key, not down))], self.sorter.mapToGlobal(QPoint(0, self.sorter.height() + 4)))

    def _note(self, icon: str, title: str, text: str, extra: QWidget | None = None) -> None:
        clear(self.note_column)
        picture = QLabel()
        picture.setPixmap(theme.pixmap(icon, "muted", 56))
        self.note_column.addStretch(2)
        for widget in (picture, label(title, "heading"), label(text, "muted") if text else None, extra):
            if widget:
                self.note_column.addWidget(widget, 0, Qt.AlignmentFlag.AlignCenter)
        self.note_column.addStretch(3)
        self.stack.setCurrentWidget(self.note)

    def selection(self) -> list[dict]:
        rows = sorted({i.row() for i in self.list.selectionModel().selectedIndexes()})
        return [self.model.nodes[r] for r in rows if r < len(self.model.nodes)]

    def _selected(self) -> None:
        some = self.selection()
        clear(self.dock_row)
        self.dock.setVisible(bool(some))
        if some:
            words = label(f"{len(some)} selected")
            words.setContentsMargins(0, 0, 8, 0)
            self.dock_row.addWidget(words)
            for item in self._actions(some):
                if item and item != "-" and item[1] in ("Share", "Download", "Move", "Move to trash", "Restore", "Delete for good"):
                    icon, text, do = item
                    pick = button("Trash" if text == "Move to trash" else text, do, "dock", icon)
                    pick.setToolTip(text)
                    self.dock_row.addWidget(pick)
            shut = button("", self.list.clearSelection, "dock", "close")
            shut.setToolTip("Clear selection")
            shut.setAccessibleName("Clear selection")
            self.dock_row.addWidget(shut)
            self._place_dock()
            self.dock.raise_()
        if self.details.isVisibleTo(self):
            self.details.show_node(some[0] if some else self.folder, self.revision)

    def _look(self, grid: bool) -> None:
        self.config.set(grid=grid)
        self.as_list.setChecked(not grid)
        self.as_grid.setChecked(grid)
        if self.nodes:
            self._show_view()

    def toggle_details(self) -> None:
        on = not self.config["details"]
        self.config.set(details=on)
        self.info.setChecked(on)
        self.details.setVisible(on)
        self._selected()

    def toast(self, text: str, action: str = "", do: Callable | None = None) -> None:
        if self.toast_box:
            self.toast_box.hide()
            self.toast_box.deleteLater()
        box = self.toast_box = QFrame(self.root)
        box.setObjectName("toast")
        line = QHBoxLayout(box)
        line.setContentsMargins(16, 10, 12, 10)
        words = label(text if len(text) < 160 else text[:158] + "…")
        line.addWidget(words)

        def close() -> None:
            if self.toast_box is box:
                self.toast_box = None
                box.deleteLater()

        if do:
            line.addWidget(button(action, lambda: (close(), do())))
        box.adjustSize()
        box.move((self.root.width() - box.width()) // 2, 18)
        box.show()
        box.raise_()
        QTimer.singleShot(7000 if do else 4000, box, close)

    def fail(self, error: Exception) -> None:
        self.toast(message_of(error))

    # ---- actions --------------------------------------------------------------------

    def change(self, work: Callable, said: str = "", undo: Callable | None = None, ok: Callable | None = None) -> None:
        def done(result) -> None:
            if said:
                self.toast(said, "Undo" if undo else "", undo)
            if ok:
                ok(result)
            self.refresh()

        def failed(error: Exception) -> None:
            self.fail(error)
            self.refresh()  # part of it may have worked

        run(self, work, done, failed)

    def block(self, n: dict) -> None:
        text = "You two can't share with each other any more, and what you already shared is hidden on both sides. No files are deleted. You can undo this under Settings > Sharing."
        work = lambda: self.client.post("/me/contacts", kind="blocked", node_id=n["id"])  # noqa: E731
        confirm(self, f"Block {n['shared_by']}?", text, "Block", lambda: self.change(work, f"{n['shared_by']} is blocked"))

    def _actions(self, some: list[dict]) -> list:
        n, single, client = some[0], len(some) == 1, self.client
        ids = [x["id"] for x in some]
        if n.get("trashed_at"):
            what = f"“{n['name']}”" if single else f"{len(some)} items"
            restore = lambda: self.change(lambda: [client.post(f"/nodes/{i}/restore") for i in ids], "Restored")  # noqa: E731
            forever = lambda: self.change(lambda: [client.delete(f"/nodes/{i}", forever=True) for i in ids])  # noqa: E731
            return [
                ("restore", "Restore", restore),
                ("trash", "Delete for good", lambda: confirm(self, "Delete for good?", f"{what} can't be brought back after this.", "Delete for good", forever)),
            ]
        edit = all(can(x, "editor") for x in some)
        copy_to = self.folder["id"] if can(self.folder, "editor") else self.me["root_id"]
        star = not n.get("starred")
        return [
            ("folder" if n["kind"] == "folder" else "file", "Open", lambda: self.open(n)) if single else None,
            ("share", "Share", lambda: self.share(n)) if single and can(n, "manager") and n["parent_id"] else None,
            ("download", "Download", lambda: self.download(some)),
            ("folder", "Download as…", lambda: self.download(some, ask=True)),
            "-",
            ("edit", "Rename", lambda: self.rename(n)) if single and edit else None,
            ("move", "Move", lambda: dialogs.move_dialog(self, client, some, self.drives, lambda i, name: self.move(some, i, name))) if edit else None,
            ("copy", "Make a copy", lambda: self.change(lambda: client.post(f"/nodes/{n['id']}/copy", parent_id=copy_to), "Copied")) if single else None,
            ("star", "Add star" if star else "Remove star", lambda: self.change(lambda: [client.put(f"/nodes/{i}/star", on=star) for i in ids])),
            ("info", "Details", lambda: self.show_details(n)) if single else None,
            ("folder", "Show in folder", lambda: self.go(n["parent_id"])) if single and self.page != "folder" and n["parent_id"] else None,
            "-",
            ("trash", "Move to trash", lambda: self.trash(ids)) if edit else None,
            ("lock", f"Block {n['shared_by']}", lambda: self.block(n)) if single and self.page == "shared" and n.get("shared_by") else None,
        ]  # fmt: skip

    def _context(self, view, at: QPoint) -> None:
        index = view.indexAt(at)
        spot = view.viewport().mapToGlobal(at)
        if index.isValid():
            drop_menu(self, self._actions(self.selection() or [index.data(NODE)]), spot)
        elif can(self.folder, "editor"):
            self._new_menu(spot)

    def _new_menu(self, at: QPoint | None = None) -> None:
        client = self.client
        target = self.folder if can(self.folder, "editor") else {"id": self.me["root_id"], "name": "My files"}
        parent = target["id"]

        def folder(name: str) -> None:
            self.change(lambda: client.post("/folders", parent_id=parent, name=name))

        def document(name: str) -> None:
            name = name if "." in name else f"{name}.md"
            self.change(lambda: client.post("/files", parent_id=parent, name=name), ok=self.open)

        def drive(name: str) -> None:
            self.change(lambda: client.post("/drives", name=name), ok=lambda d: self.go(d["root_id"]))

        def files() -> None:
            paths, _ = QFileDialog.getOpenFileNames(self, f"Upload to {target['name']}")
            self.upload([Path(p) for p in paths], parent)

        def whole_folder() -> None:
            path = QFileDialog.getExistingDirectory(self, f"Upload a folder to {target['name']}")
            if path:
                self.upload([Path(path)], parent)

        drop_menu(self, [
            ("folder-plus", "New folder", lambda: ask(self, "New folder", "Name", folder, "Untitled folder", "Create")),
            ("doc", "New text document", lambda: ask(self, "New text document", "Name", document, "Untitled.md", "Create")), "-",
            ("upload", "Upload files", files), ("folder-up", "Upload a folder", whole_folder), "-",
            ("key", "Enter a share key", self.redeem),
            ("shared-drive", "New shared drive", lambda: ask(self, "New shared drive", "Name", drive, ok="Create")) if self.me["role"] == "owner" else None,
        ], at or self.new.mapToGlobal(QPoint(self.new.width() - 220, self.new.height() + 4)))  # fmt: skip

    def _account_menu(self) -> None:
        items = [
            ("user", "Profile", self.open_settings), ("phone", "Connect a phone", lambda: dialogs.pair_dialog(self, self.client)), "-",
            ("home", "Open in the browser", lambda: QDesktopServices.openUrl(self.browser_link())),
            ("link", "Copy link to this cloud", self.copy_link), "-",
            ("logout", "Sign out", self.sign_out), ("close", "Quit", self.quit_wanted.emit),
        ]  # fmt: skip
        drop_menu(self, items, self.face.mapToGlobal(QPoint(self.face.width() + 6, -170)))

    def copy_link(self) -> None:
        """Asks for the address first, because it changes when the owner picks another tunnel."""
        run(self, lambda: self.client.get("/me"), lambda me: (copy_text(me["link"]), self.toast("Link copied")),
            lambda error: self.toast(message_of(error)))  # fmt: skip

    def browser_link(self) -> str:
        """On the server's own computer, plain localhost works without a certificate warning."""
        if "//localhost" in self.client.home_url:
            return self.client.home_url.replace("https://", "http://")
        return self.client.base

    def _me_changed(self) -> None:
        self.reload_me()
        self.refresh()

    def sign_out(self) -> None:
        run(self, lambda: self.client.post("/logout"), lambda _: self.signed_out.emit(), lambda _: self.signed_out.emit())

    def share(self, node: dict) -> None:
        dialogs.share_dialog(self, self.client, node, self.refresh)

    def rename(self, node: dict) -> None:
        def done(name: str) -> None:
            if name != node["name"]:
                self.change(lambda: self.client.patch(f"/nodes/{node['id']}", name=name))

        ask(self, "Rename", "Name", done, node["name"], "Rename")

    def move(self, nodes: list[dict], target: str, name: str) -> None:
        self._move([n["id"] for n in nodes], target, name)

    def _move(self, ids: list[str], target: str, name: str) -> None:
        self.change(lambda: [self.client.patch(f"/nodes/{i}", parent_id=target) for i in ids if i != target], f"Moved to {name}")

    def trash(self, ids: list[str]) -> None:
        def undo() -> None:
            self.change(lambda: [self.client.post(f"/nodes/{i}/restore") for i in ids])

        said = "Moved to the trash" if len(ids) == 1 else f"{len(ids)} items moved to the trash"
        self.change(lambda: [self.client.delete(f"/nodes/{i}") for i in ids], said, undo)

    def _empty_trash(self) -> None:
        text = "Everything in the trash of My files is deleted for good. This can't be undone."
        confirm(self, "Empty the trash?", text, "Delete for good", lambda: self.change(lambda: self.client.post("/trash/empty"), "Trash emptied"))

    def redeem(self, code: str = "") -> None:
        def use(key: str) -> None:
            def ok(node: dict) -> None:
                self.toast(f"You now have access to {node['name']}")
                self.go(node["id"] if node["kind"] == "folder" else "shared")

            run(self, lambda: self.client.post("/keys/redeem", code=bare_code(key)), ok, self.fail)

        use(code) if code else ask(self, "Enter a share key", "Key or link", use, ok="Get access")

    def dropped(self, ids: list[str], paths: list[Path], target: dict) -> None:
        target = target or self.folder
        if not can(target, "editor"):
            self.toast("You can't add files here.")
        elif ids:
            self._move(ids, target["id"], target["name"])
        else:
            self.upload(paths, target["id"])

    def upload(self, paths: list[Path], parent: str) -> None:
        for path in paths:
            self.transfers.upload(path, parent)

    def download(self, nodes: list[dict], ask: bool = False) -> None:
        """To the Downloads folder, or where the person says."""
        single = nodes[0]["name"] if len(nodes) == 1 else "Strontium Cloud"
        name = single if len(nodes) == 1 and nodes[0]["kind"] == "file" else f"{single}.zip"
        path = self._save_as(name) if ask else downloads_folder() / name
        if path:
            self.transfers.download(nodes, path, keep=not ask)

    def download_version(self, node: dict, version: dict) -> None:
        stem, dot, ext = node["name"].rpartition(".")
        path = self._save_as(f"{stem} (version {version['number']}).{ext}" if dot else f"{node['name']} (version {version['number']})")
        if path:
            url = f"/nodes/{node['id']}/content"
            self.transfers.fetch(url, path, version=version["number"])

    def _save_as(self, name: str) -> Path | None:
        path, _ = QFileDialog.getSaveFileName(self, "Save as", str(downloads_folder() / name))
        return Path(path) if path else None

    # ---- opening ------------------------------------------------------------------

    def _open_first(self) -> None:
        for node in self.selection()[:1]:
            self.open(node)

    def _delete_key(self) -> None:
        some = self.selection()
        if some and self.page != "trash" and all(can(n, "editor") for n in some):
            self.trash([n["id"] for n in some])

    def _rename_key(self) -> None:
        some = self.selection()
        if len(some) == 1 and self.page != "trash" and can(some[0], "editor"):
            self.rename(some[0])

    def open(self, node: dict) -> None:
        if node.get("trashed_at"):
            self.toast("Restore it from the trash to open it.")
        elif node["kind"] == "folder":
            self.go(node["id"])
        elif not self.preview:
            files = [n for n in self.model.nodes if n["kind"] == "file"]
            if all(n["id"] != node["id"] for n in files):
                files = [node]
            actions = {"share": self.share, "details": self.show_details, "download": self.download}
            self.preview = Preview(self.root, self.client, self.media, files, node, actions)
            self.preview.closed.connect(self._preview_closed)
            self.transfers.raise_()

    def _preview_closed(self) -> None:
        self.preview = None
        self.refresh()

    def show_details(self, node: dict) -> None:
        for i, n in enumerate(self.model.nodes):
            if n["id"] == node["id"]:
                self.list.setCurrentIndex(self.model.index(i, 0))
        if not self.config["details"]:
            self.toggle_details()

    # ---- sync ------------------------------------------------------------------------

    def _swap(self, old, start: Callable) -> None:
        """Start a background thread after the one before it has really stopped."""
        if old:
            old.stop()
            run(self, lambda: old.join(60), lambda _: start())
        else:
            start()

    def start_sync(self) -> None:
        old, self.syncer = self.syncer, None

        def start() -> None:
            if self.syncer or not (self.config["sync_on"] and self.config["sync_folder"]):
                return
            folder = SyncFolder(self.client, Path(self.config["sync_folder"]), self.me["root_id"], config_dir() / "sync.json")
            runner = SyncRunner(folder, lambda code, text, problems: self._sync_news.emit(runner, code, text, problems))
            self.syncer = runner
            runner.start()

        self.sync_state = ("off", "", [])
        self._draw_sync()
        self._swap(old, start)

    def start_photos(self) -> None:
        old, self.backup = self.backup, None

        def start() -> None:
            if self.backup or not (self.config["photos_on"] and self.config["photo_folders"]):
                return
            folders = [Path(p) for p in self.config["photo_folders"]]
            runner = PhotoBackup(self.client, self.me["root_id"], folders, config_dir() / "photos.json",
                                 lambda code, text: self._photo_news.emit(runner, code, text))  # fmt: skip
            self.backup = runner
            runner.start()

        self.photo_state = ("off", "")
        self._draw_sync()
        self._swap(old, start)

    def confirm_deletes(self) -> None:
        if self.syncer:
            self.syncer.confirm_deletes()

    def _sync_told(self, runner, code: str, text: str, problems: list) -> None:
        if runner is self.syncer:
            self.sync_state = (code, text, problems)
            self._draw_sync()

    def _photos_told(self, runner, code: str, text: str) -> None:
        if runner is self.backup:
            self.photo_state = (code, text)
            self._draw_sync()

    def _draw_sync(self) -> None:
        states = {self.sync_state[0], self.photo_state[0]}
        color = "danger" if states & {"error", "missing", "many_deletes"} else "accent" if "busy" in states else "ok" if "ok" in states else "muted"
        self.sync_button.setIcon(theme.icon("sync", color, 22))
        said = ". ".join(t for t in (self.sync_state[1], self.photo_state[1]) if t)
        self.sync_button.setToolTip(said or "Sync and photo backup")
        self.sync_changed.emit()

    # ---- end ------------------------------------------------------------------------------

    def shut(self) -> None:
        """Stop everything this window started."""
        self.config.set(geometry=bytes(self.saveGeometry().toBase64().data()).decode())
        self.poll.stop()
        if self.preview:
            self.preview.close_preview()
        self.transfers.stop_all()
        for thread in (self.syncer, self.backup):
            if thread:
                thread.stop()
        for thread in (self.syncer, self.backup):
            if thread and thread.is_alive():
                thread.join(5)
        self.syncer = self.backup = None
        self.media.close()
