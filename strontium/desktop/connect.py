"""The first screens: set up a cloud here, or connect to one with its link."""

from __future__ import annotations

import socket
import threading
from collections.abc import Callable
from urllib.parse import unquote

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from strontium.client.api import ApiError, CloudClient, probe

from . import theme
from .dialogs import this_device
from .tasks import message_of, run
from .widgets import button, card, clear, field, icon_label, label, row, text_input


def split_link(text: str) -> tuple[str, str, str]:
    """An address, and what the part after # asks for: https://home/#join=CODE → (https://home/, join, CODE)"""
    address, _, rest = text.strip().partition("#")
    what, _, code = rest.partition("=")
    return address, what if what in ("join", "pair") else "", unquote(code)


class Finder:
    """Looks for clouds on the home network."""

    def __init__(self, found: Callable[[str, str], None]):
        self.found, self.zeroconf, self.stopped = found, None, False
        self.lock = threading.Lock()  # start and stop run in the background, so they can overlap

    def start(self) -> None:
        with self.lock:
            if self.stopped:
                return
            try:
                from zeroconf import ServiceBrowser, Zeroconf

                self.zeroconf = Zeroconf()
                self.browser = ServiceBrowser(self.zeroconf, "_strontium._tcp.local.", self)
            except Exception:  # no network, or a firewall. Typing the address still works.
                pass

    def add_service(self, zeroconf, kind: str, name: str) -> None:
        info = zeroconf.get_service_info(kind, name)
        if info and info.addresses:
            scheme = "http" if (info.properties or {}).get(b"scheme") == b"http" else "https"
            address = next((a for a in info.addresses if len(a) == 4), None)
            if address and not self.stopped:
                self.found(name.removesuffix(f".{kind}"), f"{scheme}://{socket.inet_ntoa(address)}:{info.port}")

    def update_service(self, *_) -> None:
        pass

    def remove_service(self, *_) -> None:
        pass

    def stop(self) -> None:
        self.stopped = True
        with self.lock:
            if self.zeroconf:
                self.zeroconf.close()


class Gate(QWidget):
    """Shows one small form at a time in the middle of the window."""

    host_wanted = Signal()
    signed_in = Signal(dict, str)  # what probe() found, and the token
    _found = Signal(str, str)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Strontium Cloud")
        self.resize(900, 720)
        self.box = QFrame()
        self.box.setObjectName("gate")
        self.box.setFixedWidth(450)
        self.column = QVBoxLayout(self.box)
        self.column.setContentsMargins(34, 28, 34, 28)
        self.column.setSpacing(14)
        inner = QWidget()
        middle = QVBoxLayout(inner)
        middle.addStretch(1)
        middle.addLayout(row("stretch", self.box, "stretch"))  # an alignment here would cut off wrapped text
        middle.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(inner)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(scroll)
        self.finder: Finder | None = None
        self._found.connect(self._add_found)
        self.submit: QPushButton | None = None

    def _page(self, title: str, *items) -> None:
        self.stop()
        clear(self.column)
        logo = QLabel()
        logo.setPixmap(theme.app_icon().pixmap(52, 52))
        self.column.addWidget(logo)
        self.column.addWidget(label(title, "title", wrap=True))
        for item in items:
            if item is not None:
                self.column.addLayout(item) if hasattr(item, "addLayout") else self.column.addWidget(item)

    def _error(self) -> QLabel:
        self.error = label("", "error", wrap=True)
        self.error.hide()
        return self.error

    def stop(self) -> None:
        if self.finder:
            self.finder.stopped = True
            run(self, self.finder.stop)
            self.finder = None

    def _try(self, work: Callable, ok: Callable) -> None:
        self.error.hide()
        pressed = self.submit
        if pressed:
            pressed.setEnabled(False)

        def failed(e: Exception) -> None:
            if pressed is self.submit and pressed:
                pressed.setEnabled(True)
            self.say(message_of(e))

        run(self.box, work, ok, failed)

    def say(self, text: str) -> None:
        self.error.setText(text)
        self.error.show()

    def _submit(self, text: str, action: Callable, *entries) -> QPushButton:
        self.submit = button(text, action, "primary")
        for entry in entries:
            entry.returnPressed.connect(self.submit.click)
        return self.submit

    # ---- pages ---------------------------------------------------------------

    def welcome(self) -> None:
        link = text_input(hint="https://… or 192.168.1.20")
        go = self._submit("Connect", lambda: self.connect_to(link.text()), link)
        self._page(
            "Welcome to Strontium Cloud",
            card(label("Connect to a cloud", "strong"), label("Paste the link you use in the browser, an invite link, or the home computer's address.", "muted", wrap=True),
                 row((link, 1), go)),
        )  # fmt: skip
        self.found_box = QVBoxLayout()
        self.found_urls: set[str] = set()
        self.column.addLayout(self.found_box)
        self.column.addWidget(self._error())
        self.column.addWidget(
            card(label("Set up a new cloud on this computer", "strong"),
                 label("Your files are stored here. The cloud works while this app is running and the computer is on.", "muted", wrap=True),
                 row(button("Set up here", self.host_wanted.emit, icon="home"), "stretch"))
        )  # fmt: skip
        link.setFocus()
        self.finder = Finder(self._found.emit)
        run(self, self.finder.start)

    def _add_found(self, name: str, url: str) -> None:
        if self.finder is None or url in self.found_urls:
            return
        if not self.found_urls:
            self.found_box.addWidget(label("Found on your home network", "strong"))
        self.found_urls.add(url)
        self.found_box.addWidget(card(row(icon_label("home"), (label(name, wrap=True), 1), button("Connect", lambda: self.connect_to(url)))))

    def waiting(self, text: str) -> None:
        self.submit = None
        self._page(text, label("One moment…", "muted"))

    def problem(self, title: str, text: str, again: Callable) -> None:
        self.submit = None
        self._page(title, label(text, wrap=True), row(button("Try again", again, "primary"), button("Use another cloud", self.welcome), "stretch"))

    def connect_to(self, text: str) -> None:
        address, what, code = split_link(text)
        self._try(lambda: probe(address), lambda found: self.arrived(found, what, code))

    def arrived(self, found: dict, what: str = "", code: str = "", hosting: bool = False) -> None:
        if found["info"]["needs_setup"]:
            self.setup(found, hosting)
        elif what == "pair":
            self.waiting("Signing in")
            self._send(found, "/pair", {"code": code}, lambda e: self.login(found, message_of(e)))
        elif what == "join":
            self.join(found, code)
        else:
            self.login(found)

    def _send(self, found: dict, path: str, body: dict, failed: Callable) -> None:
        def work() -> str:
            client = CloudClient(found["url"], found["cert"])
            try:
                return client.post(path, device=this_device(), **body)["token"]
            finally:
                client.close()

        run(self.box, work, lambda token: self.signed_in.emit(found, token), failed)

    def _form(self, found: dict, title: str, path: str, submit: str, entries: dict, extra: list,
              late: QWidget | None = None, more: Callable | None = None) -> None:  # fmt: skip
        """entries is {name in the request: (text, input, hint)}. late is a field that more() shows when it's needed."""

        late_inputs = late.findChildren(QLineEdit) if late else []

        def send() -> None:
            self.error.hide()
            self.submit.setEnabled(False)

            def failed(e: Exception) -> None:
                self.submit.setEnabled(True)
                if more:
                    more(e)
                self.say(message_of(e))

            self._send(found, path, {**{k: v[1].text() for k, v in entries.items()}, **{w.objectName(): w.text() for w in late_inputs}}, failed)

        go = self._submit(submit, send, *(v[1] for v in entries.values()), *late_inputs)
        self._page(title, *(field(*v) for v in entries.values()), late, self._error(), go, *extra, self._certificate(found))
        next(iter(entries.values()))[1].setFocus()

    def _certificate(self, found: dict) -> QLabel | None:
        if not found["cert"] or "//localhost" in found["url"]:
            return None
        text = "This cloud made its own certificate, and the app will only accept this one from now on. To be sure it's really yours, compare it with the fingerprint under Manage this cloud, General:\n"
        return label(text + found["fingerprint"], "muted", wrap=True, select=True)

    def login(self, found: dict, note: str = "") -> None:
        code = text_input()
        code.setObjectName("code")
        code_box = QWidget()
        code_box.setLayout(field("Two-factor code", code, "From your authenticator app, or a recovery code."))
        code_box.layout().setContentsMargins(0, 0, 0, 0)
        code_box.hide()
        entries = {"username": ("Username", text_input()), "password": ("Password", text_input(password=True))}

        def failed(e: ApiError) -> None:
            if e.code == "need_code":
                code_box.show()
                code.setFocus()

        links = row(button("I have an invite code", lambda: self.join(found), "link"), "stretch", button("Use another cloud", self.welcome, "link"))
        self._form(found, f"Sign in to {found['info']['name']}", "/login", "Sign in", entries, [links], code_box, failed)
        if note:
            self.say(note)

    def join(self, found: dict, invite: str = "") -> None:
        entries = {
            "invite": ("Invite code", text_input(invite)), "display_name": ("Your name", text_input()), "username": ("Username", text_input()),
            "password": ("Password", text_input(password=True), "At least 10 characters"),
        }  # fmt: skip
        links = row(button("I already have an account", lambda: self.login(found), "link"), "stretch")
        self._form(found, f"Join {found['info']['name']}", "/join", "Create account", entries, [links])

    def setup(self, found: dict, hosting: bool) -> None:
        entries = {
            "cloud_name": ("Name of your cloud", text_input("Strontium Cloud")), "display_name": ("Your name", text_input()),
            "username": ("Username", text_input()),
            "password": ("Password", text_input(password=True), "At least 10 characters. You are the owner, so choose a strong one."),
        }  # fmt: skip
        if not hosting:
            entries["setup_code"] = ("Setup code", text_input(), "Shown in the server window on the home computer.")
        self._form(found, "Set up your cloud", "/setup", "Create owner account", entries, [])
