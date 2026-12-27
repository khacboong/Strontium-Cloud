"""The first screens: choose the server, sign in, join, or set up the cloud on its own computer."""

from __future__ import annotations

from collections.abc import Callable
from urllib.parse import unquote

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from strontium.client.api import ApiError, Cancelled, CloudClient, probe
from strontium.common import fingerprint

from . import theme
from .browser_login import NAMES, BrowserLogin
from .dialogs import this_device
from .settings import choose_storage
from .tasks import message_of, run
from .widgets import Attempts, button, card, clear, col, field, label, row, size_text, text_input

PATIENCE = 6000  # milliseconds


def known(url: str, cert: str | None) -> dict:
    """Like probe(), for a server that was checked before. Only the certificate from back then is accepted."""
    client = CloudClient(url, cert)
    try:
        return {"url": url, "cert": cert, "fingerprint": fingerprint(cert) if cert else "", "info": client.get("/info")}
    finally:
        client.close()


def bare_code(text: str) -> str:
    """People may paste a whole link where only its code is needed."""
    return split_link(text)[2] or text.strip()


def split_link(text: str) -> tuple[str, str, str]:
    """An address, and what the part after # asks for: https://home/#join=CODE → (https://home/, join, CODE)"""
    address, _, rest = text.strip().partition("#")
    what, _, code = rest.partition("=")
    return address, what if what in ("join", "pair", "key") else "", unquote(code)


class Gate(Attempts, QWidget):
    """Shows one small form at a time in the middle of the window."""

    server_chosen = Signal(dict, str, str)  # what probe() found, and what the pasted link asked for
    change_wanted = Signal()
    wanted = Signal()  # there is something to read or to do, so the window has to be seen
    moved = Signal(object, object)  # how far an update is. Sizes can be larger than what fits in a Qt int.
    signed_in = Signal(dict, str)  # what probe() found, and the token

    def __init__(self, mode: str):
        super().__init__()
        self.mode = mode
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
        self.submit: QPushButton | None = None
        self.patience = QTimer(self, interval=PATIENCE, singleShot=True)
        self.patience.timeout.connect(self.wanted)

    def _page(self, title: str, *items, busy: bool = False) -> None:
        clear(self.column)
        logo = QLabel()
        logo.setPixmap(theme.app_icon().pixmap(52, 52))
        self.column.addWidget(logo)
        self.column.addWidget(label(title, "title", wrap=True))
        for item in items:
            if item is not None:
                self.column.addLayout(item) if hasattr(item, "addLayout") else self.column.addWidget(item)
        if not busy:
            self.patience.stop()
            self.wanted.emit()
        elif not self.patience.isActive():
            self.patience.start()

    def _error(self) -> QLabel:
        self.error = label("", "error", wrap=True)
        self.error.hide()
        return self.error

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

    def ask_server(self, address: str = "", back: Callable | None = None) -> None:
        link = text_input(address, "https://… or 192.168.1.20")
        go = self._submit("Next", lambda: self.check(link.text(), back), link)
        self._page(
            "Which server do you want to use?",
            label("Paste the address or the invite link you got from the owner of the cloud. On the server's own computer it is localhost.", "muted", wrap=True),
            field("Server address", link), self._error(), row(button("Cancel", back) if back else None, "stretch", go),
        )  # fmt: skip
        link.setFocus()
        link.selectAll()

    def check(self, text: str, back: Callable | None = None) -> None:
        """Ask the server for its name, and the person if that's the right one."""
        address, what, code = split_link(text)
        self._try(lambda: probe(address), lambda found: self.confirm_server(found, what, code, back))

    def confirm_server(self, found: dict, what: str = "", code: str = "", back: Callable | None = None) -> None:
        self.submit = button("Yes", lambda: self.server_chosen.emit(found, what, code), "primary")
        name = label(found["info"]["name"], "title", wrap=True)
        name.setObjectName("server-name")
        self._page(
            "Is this the right server?", card(name, label(found["url"], "muted", wrap=True)),
            self._certificate(found),
            row("stretch", button("No, change it", lambda: self.ask_server(found["url"], back)), self.submit),
        )  # fmt: skip
        self.submit.setFocus()

    def _change(self) -> QPushButton | None:
        return button("Change server", self.change_wanted.emit, "link") if self.mode == "client" else None

    def waiting(self, text: str) -> None:
        """A normal start is over soon, so this alone doesn't open the window unless it takes long."""
        self.submit = None
        self._page(text, label("One moment…", "muted"), busy=True)

    def updating(self, version: str, later: Callable) -> Callable[[int, int], None]:
        """Returns what to call with the downloaded size and the whole size, from any thread."""
        self.submit = None
        bar, text = QProgressBar(), label("Downloading", "muted")
        bar.setTextVisible(False)
        bar.setRange(0, 1000)

        def show(done: int, total: int) -> None:
            bar.setValue(int(1000 * done / max(1, total)))
            text.setText(f"{size_text(done)} of {size_text(total)}" if done < total else "Checking the new version. The app restarts by itself.")

        def put_off() -> None:
            wait.setEnabled(False)
            later()

        wait = button("Later", put_off)
        self._page(f"Updating to version {version}", bar, text, row("stretch", wait))
        self.moved.connect(show)
        return self.moved.emit

    def problem(self, title: str, text: str, again: Callable) -> None:
        self.submit = None
        self._page(title, label(text, wrap=True), row(button("Try again", again, "primary"), self._change(), "stretch"))

    def arrived(self, found: dict, what: str = "", code: str = "", again: Callable | None = None) -> None:
        if found["info"]["needs_setup"]:
            if self.mode == "home":
                self.setup(found)
            else:
                self.problem("This server isn't ready yet", "Its owner has to create the first account on the server's computer.", again)
        elif what == "pair":
            self.waiting("Signing in")
            self._send(found, "/pair", {"code": code}, lambda e: self.login(found, message_of(e)))
        elif what == "join":
            self.join(found, code)
        else:
            self.login(found)

    def _providers(self, found: dict, invite: Callable[[], str] = lambda: "") -> list[QPushButton]:
        """Google and Microsoft, if the owner has set them up."""
        made = []
        for name in found["info"].get("providers", []):
            if name in NAMES:
                made.append(button(f"  Continue with {NAMES[name]}", lambda name=name: self.browser(found, name, bare_code(invite()))))
                made[-1].setIcon(theme.logo(name))
        return made

    def browser(self, found: dict, provider: str, invite: str = "") -> None:
        self.submit = None
        client = CloudClient(found["url"], found["cert"])

        def over() -> None:
            client.close()
            self.window().raise_()
            self.window().activateWindow()

        def ok(answer: dict) -> None:
            over()
            self.waiting("Signing in")
            self._finish(found, answer)

        def failed(e: Exception) -> None:
            over()
            if not isinstance(e, Cancelled):
                self.login(found, message_of(e))

        tried = BrowserLogin(self.box, client, provider, ok, failed, invite)
        self._page(f"Continue with {NAMES[provider]}", label("Sign in on the page that opened in your browser. This app goes on by itself.", "muted", wrap=True),
                   row("stretch", button("Cancel", lambda: (tried.cancel.set(), self.login(found)))))  # fmt: skip

    def _finish(self, found: dict, answer: dict) -> None:
        """Trade the ticket for a sign-in, and ask for the two-factor code if the account has one."""

        def failed(e: ApiError) -> None:
            if e.code == "need_code":
                box, show = self._code_box()
                self._form(found, "Two-factor login", "/auth/finish", "Sign in", {}, [row(button("Back", lambda: self.login(found), "link"), "stretch")], box, show, fixed=answer)
                show(e)
            else:
                self.login(found, message_of(e))

        self._send(found, "/auth/finish", answer, failed)

    def _send(self, found: dict, path: str, body: dict, failed: Callable) -> None:
        def work() -> dict:
            client = CloudClient(found["url"], found["cert"])
            try:
                return client.post(path, device=this_device(), **body)
            finally:
                client.close()

        def ok(reply: dict) -> None:
            if reply.get("waiting"):
                self.login(found, "You asked for an account. Once the owner has approved it, you can sign in here.", good=True)
            else:
                self.signed_in.emit(found, reply["token"])

        run(self.box, work, ok, failed)

    def _code_box(self) -> tuple[QWidget, Callable[[ApiError], bool]]:
        """The field for the second factor. The second value shows it for the server's "need_code" answer, which says where the code is."""
        code, hint = text_input(), label("", "muted", wrap=True)
        code.setObjectName("code")

        def new() -> None:
            code.clear()
            self.submit.click()

        again = button("Send a new code", new, "link")
        box = QWidget()
        box.setLayout(col(field("Two-factor code", code), hint, row(again, "stretch"), gap=5))
        box.layout().setContentsMargins(0, 0, 0, 0)
        box.hide()

        def show(e: ApiError) -> bool:
            if e.code != "need_code":
                return False
            hint.setText(e.message if e.by == "email" else "From your authenticator app, or a backup code.")
            again.setVisible(e.by == "email")
            box.show()
            code.setFocus()
            return True

        return box, show

    def _form(self, found: dict, title: str, path: str, submit: str, entries: dict, extra: list,
              late: QWidget | None = None, more: Callable[[ApiError], bool] | None = None, intro: QWidget | None = None, fixed: dict | None = None) -> None:  # fmt: skip
        """entries is {name in the request: (text, input, hint)}. late is a field that more() shows when an answer asks for it."""

        late_inputs = late.findChildren(QLineEdit) if late else []

        def send() -> None:
            self.error.hide()
            self.submit.setEnabled(False)

            def failed(e: Exception) -> None:
                self.submit.setEnabled(True)
                if not (more and isinstance(e, ApiError) and more(e)):
                    self.say(message_of(e))

            body = {k: v[1].text() for k, v in entries.items()}
            if "invite" in body:
                body["invite"] = bare_code(body["invite"])
            self._send(found, path, {**(fixed or {}), **body, **{w.objectName(): w.text() for w in late_inputs}}, failed)

        go = self._submit(submit, send, *(v[1] for v in entries.values()), *late_inputs)
        self._page(title, intro, *(field(*v) for v in entries.values()), late, self._error(), go, *extra)
        for _, entry, *_ in list(entries.values())[:1]:
            entry.setFocus()

    def _certificate(self, found: dict) -> QLabel | None:
        if not found["cert"] or "//localhost" in found["url"]:
            return None
        text = "This server made its own certificate, and the app only accepts this one from now on. To be sure it's the right server, compare it with the fingerprint its owner sees in Settings, Name and address:\n"
        return label(text + found["fingerprint"], "muted", wrap=True, select=True)

    def login(self, found: dict, note: str = "", good: bool = False) -> None:
        code_box, show_code = self._code_box()
        entries = {"username": ("Username", text_input()), "password": ("Password", text_input(password=True))}

        new = button("Create an account", lambda: self.sign_up(found)) if found["info"].get("signup", "off") != "off" else None
        links = row(button("I have an invite code", lambda: self.join(found), "link"), "stretch", self._change())
        self._form(found, f"Sign in to {found['info']['name']}", "/login", "Sign in", entries, [new, links, *self._providers(found)], code_box, show_code, label(note, wrap=True) if good else None)
        if note and not good:
            self.say(note)

    def sign_up(self, found: dict) -> None:
        entries = {
            "display_name": ("Your name", text_input()),
            "username": ("Username", text_input(), "No spaces. Letters, digits, dots, dashes and underscores work."),
            "password": ("Password", text_input(password=True), "At least 10 characters"),
        }  # fmt: skip
        links = row(button("I already have an account", lambda: self.login(found), "link"), "stretch")
        note = label("The owner has to approve it before you can sign in.", "muted", wrap=True) if found["info"]["signup"] == "approve" else None
        self._form(found, f"Create an account on {found['info']['name']}", "/signup", "Create account", entries, [links, *self._providers(found)], intro=note)

    def join(self, found: dict, invite: str = "") -> None:
        entries = {
            "invite": ("Invite code or link", text_input(invite)), "display_name": ("Your name", text_input()),
            "username": ("Username", text_input(), "No spaces. Letters, digits, dots, dashes and underscores work."),
            "password": ("Password", text_input(password=True), "At least 10 characters"),
        }  # fmt: skip
        links = row(button("I already have an account", lambda: self.login(found), "link"), "stretch")
        self._form(found, f"Join {found['info']['name']}", "/join", "Create account", entries, [links, *self._providers(found, entries["invite"][1].text)])

    def setup(self, found: dict) -> None:
        entries = {
            "cloud_name": ("Name of your server", text_input("Strontium Cloud"), "People see this name when they connect."), "display_name": ("Your name", text_input()),
            "username": ("Username", text_input(), "No spaces. Letters, digits, dots, dashes and underscores work."),
            "password": ("Password", text_input(password=True), "At least 10 characters. You are the owner, so choose a strong one."),
        }  # fmt: skip
        client = CloudClient(found["url"], found["cert"])
        self.box.destroyed.connect(client.close)
        place = label("", "muted", wrap=True)
        change = button("Choose another folder", icon="folder")
        storage = card(label("Files and accounts are stored in", "strong"), place, row(change, "stretch"))
        busy = [False]

        def look() -> None:
            def ok(s: dict) -> None:
                busy[0] = busy[0] and s["state"] in ("copying", "finishing")
                place.setText(s["path"])
                change.setVisible(not s["fixed"])
                self.submit.setEnabled(not busy[0])
                if s["state"] == "error":
                    self.say(s["message"])
                if busy[0]:
                    QTimer.singleShot(500, storage, look)

            def failed(e: Exception) -> None:
                if busy[0]:  # the server is restarting in the new folder
                    QTimer.singleShot(500, storage, look)

            run(storage, lambda: client.get("/storage"), ok, failed)

        def begun() -> None:
            busy[0] = True
            self.submit.setEnabled(False)
            place.setText("Getting the new folder ready…")
            look()

        change.clicked.connect(lambda: choose_storage(self, client, begun))
        self._form(found, "Set up your server", "/setup", "Create owner account", entries, [], storage)
        look()
