"""Starts the desktop app: strontium"""

from __future__ import annotations

import argparse
import hashlib
import logging
import os
import signal
import sys
import time

from PySide6.QtCore import QObject, QTimer, qVersion
from PySide6.QtGui import QGuiApplication
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from strontium import __version__
from strontium.client.api import CloudClient
from strontium.common import home_folder

from . import theme
from .config import Config, config_dir
from .connect import Gate, known, split_link
from .tasks import message_of, run
from .widgets import Attempts, confirm
from .window import Window

log = logging.getLogger("strontium")


class Desktop(QObject):
    def __init__(self, app: QApplication, link: str = "", hidden: bool = False, server: dict | None = None):
        """server is None on the computer that runs the server. A client has {"url", "cert", "fixed"}: with fixed it only
        ever connects there. Otherwise it asks if url is the right server, or for an address if url is empty."""
        super().__init__()
        self.app, self.link, self.hidden, self.server = app, link, hidden, server
        self.config = Config("home" if server is None else "fixed" if server["fixed"] else "client")
        self.host = None
        if server is None:
            from .host import Host  # the built client doesn't have this

            self.host = Host()
        self.gate: Gate | None = None
        self.window: Window | None = None
        self.client: CloudClient | None = None
        self.quitting = False
        self.told = False
        self.last_crash = float("-inf")
        theme.apply(app, self.config["theme"], self.config["color"])
        app.setWindowIcon(theme.app_icon())
        app.styleHints().colorSchemeChanged.connect(lambda _: self.recolor() if self.config["theme"] == "system" else None)
        app.setQuitOnLastWindowClosed(False)
        self.tray = None
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = QSystemTrayIcon(theme.app_icon(), self)
            self.tray.setToolTip("Strontium Cloud")
            self.menu = QMenu()
            self.menu.addAction("Open Strontium Cloud", self.show)
            self.menu.addAction("Sync and photo backup", self.show_sync)
            self.menu.addSeparator()
            self.menu.addAction("Quit", self.quit)
            self.tray.setContextMenu(self.menu)
            self.tray.activated.connect(lambda why: self.show() if why == QSystemTrayIcon.ActivationReason.Trigger else None)
            self.tray.show()

    # ---- starting ------------------------------------------------------------

    def start(self) -> None:
        address, what, code = split_link(self.link)
        self.link = ""
        if self.config.mode == "home":
            self.start_hosting(what, code)
        elif self.config.mode == "fixed":
            self.use_server(self.server, what, code)
        elif address:
            self.open_gate().ask_server(address, self.start if self.config["home_url"] else None)
            self.gate.check(address + (f"#{what}={code}" if what else ""), self.start if self.config["home_url"] else None)
        elif self.config["home_url"]:
            self.enter()
        else:
            self.open_gate().ask_server(self.server["url"])
            if self.server["url"]:  # set when the app was built, so only its name needs a yes
                self.gate.check(self.server["url"])

    def open_gate(self) -> Gate:
        if self.gate is None:
            self.gate = Gate(self.config.mode)
            self.gate.server_chosen.connect(self.use_server)
            self.gate.change_wanted.connect(self.change_server)
            self.gate.signed_in.connect(self.signed_in)
            self.gate.installEventFilter(self)
            if not self.hidden:
                self.gate.show()
        return self.gate

    def start_hosting(self, what: str = "", code: str = "") -> None:
        gate = self.open_gate()
        gate.waiting("Starting your cloud")
        again = lambda: self.start_hosting(what, code)  # noqa: E731
        log.info("Starting the server on this computer")
        run(gate, self.host.start, lambda found: self.use_server(found, what, code), lambda e: gate.problem("Can't start your cloud", message_of(e), again))

    def use_server(self, found: dict, what: str = "", code: str = "") -> None:
        """Remember this server. The account and the synced folder of another one don't belong to it."""
        if (found["url"], found["cert"]) != (self.config["home_url"], self.config["cert"]):
            # The home computer's own server may get a new certificate, but it stays the same cloud.
            if self.config.mode != "home" or found["url"] != self.config["home_url"]:
                self.config.forget_account()
            self.config.set(home_url=found["url"], cert=found["cert"])
        self.enter(what, code)

    def enter(self, what: str = "", code: str = "", note: str = "") -> None:
        """Open the cloud, or ask who it is."""
        if self.config["token"] and not what:
            self.sign_in()
            return
        gate = self.open_gate()
        gate.waiting("Connecting")
        again = lambda: self.enter(what, code, note)  # noqa: E731
        url, cert = self.config["home_url"], self.config["cert"]

        def ok(found: dict) -> None:
            gate.arrived(found, what, code, again)
            if note:
                gate.say(note)

        run(gate, lambda: known(url, cert), ok, lambda e: gate.problem("Can't reach your cloud", message_of(e), again))

    def change_server(self) -> None:
        """Nothing changes until the new server has answered and the person said yes."""
        if self.window and self.window.transfers.busy:
            self.window.toast("You can change the server after your transfers finish.")
            return
        self.hidden = False
        self.close_window()
        self.close_client()
        self.open_gate().ask_server(self.config["home_url"], self.start)

    def signed_in(self, _found: dict, token: str) -> None:
        self.config.set(token=token)
        self.sign_in()

    def close_client(self) -> None:
        if self.client:
            self.client.close()
            self.client = None

    def sign_in(self) -> None:
        config = self.config
        gate = self.open_gate()
        gate.waiting("Opening your cloud")
        client = CloudClient(config["home_url"], config["cert"], config["token"], config["outside_url"])

        def ok(me: dict) -> None:
            self.client = client
            if self.config["user"] not in ("", me["id"]):  # the synced folder belongs to someone else's account
                self.config.forget_account()
            self.config.set(token=client.token, user=me["id"])
            self.open_window(me)

        def failed(error: Exception) -> None:
            client.close()
            if getattr(error, "code", "") in ("signed_out", "disabled"):
                self.config.set(token="")  # the address and the synced folder are kept
                self.enter(note=message_of(error))
            else:
                gate.problem("Can't open your cloud", message_of(error), self.sign_in)

        run(gate, lambda: client.get("/me"), ok, failed)

    def open_window(self, me: dict) -> None:
        log.info("Signed in at %s", self.client.base)
        self.window = Window(self.config, self.client, me)
        self.window.installEventFilter(self)
        self.window.signed_out.connect(self.signed_out)
        self.window.look_chosen.connect(self.choose_look)
        self.window.change_wanted.connect(self.change_server)
        self.window.quit_wanted.connect(self.quit)
        if not self.hidden or not self.tray:
            self.window.show()
        self.close_gate()

    def close_gate(self) -> None:
        if self.gate:
            self.gate.removeEventFilter(self)
            self.gate.hide()
            self.gate.deleteLater()
            self.gate = None

    def close_window(self) -> None:
        if self.window:
            window, self.window = self.window, None
            window.removeEventFilter(self)
            window.shut()
            window.hide()
            window.deleteLater()

    # ---- while it runs -----------------------------------------------------------

    def signed_out(self) -> None:
        if self.window is None:
            return
        self.hidden = False
        self.close_window()
        self.close_client()
        self.config.forget_account()
        self.enter()

    def choose_look(self, mode: str, color: str) -> None:
        self.config.set(theme=mode, color=color)
        self.recolor()

    def recolor(self) -> None:
        """Icons have their color painted in, so the window is built again."""
        if self.window and self.window.transfers.busy:
            self.window.toast("The colors change after your transfers finish.")
            self.window.transfers.finished.connect(self.recolor)
            return
        theme.apply(self.app, self.config["theme"], self.config["color"])
        if self.window:
            me, was_open, view = self.window.me, self.window.isVisible(), self.window.view
            self.close_window()
            self.hidden = not was_open
            self.open_window(me)
            if self.window.view != view != "search":
                self.window.go(view)

    def show(self) -> None:
        self.hidden = False
        shown = self.window or self.gate
        if shown:
            shown.showNormal() if shown.isMinimized() else shown.show()
            shown.raise_()
            shown.activateWindow()

    def crashed(self, kind: type[BaseException], error: BaseException, trace) -> None:
        """A mistake in the app itself: the details go to the log, and the person sees that it didn't work."""
        log.error("Something went wrong in the app", exc_info=(kind, error, trace))
        if time.monotonic() - self.last_crash < 3:  # it may happen again with every repaint
            return
        self.last_crash = time.monotonic()
        text = f"That didn't work because of a mistake in the app ({kind.__name__}). The log has the details."
        try:
            box = self.app.activeModalWidget()
            if isinstance(box, Attempts):
                box.say(text)
            elif self.window:
                self.window.toast(text)
            elif self.gate:
                self.gate.say(text)
        except Exception:
            log.exception("The message couldn't be shown")

    def show_sync(self) -> None:
        self.show()
        if self.window:
            self.window.open_settings("sync")

    def eventFilter(self, watched, event) -> bool:
        if event.type() == event.Type.Close and not self.quitting:
            event.ignore()
            self.closing()
            return True
        return False

    def closing(self) -> None:
        """The window's close button. Hosting and sync go on in the tray."""
        background = self.config.mode == "home" or self.config["sync_on"] or self.config["photos_on"]
        if self.window and self.tray and (background or self.window.transfers.busy):
            self.window.hide()
            if not self.told:
                self.told = True
                self.tray.showMessage("Strontium Cloud is still running", "Use the icon here to open it again or to quit.", theme.app_icon())
        else:
            self.quit()

    def quit(self) -> None:
        if self.quitting:
            return
        if self.window and self.window.transfers.busy:
            self.show()
            confirm(self.window, "Quit while files are still being copied?", "Unfinished transfers are cancelled.", "Quit", self.really_quit)
        else:
            self.really_quit()

    def really_quit(self) -> None:
        self.quitting = True
        self.close_window()
        self.close_gate()
        if self.tray:
            self.tray.hide()
        if self.host:
            self.host.stop()
        self.app.quit()


def only_one(desktop_name: str) -> QLocalServer | None:
    """If the app is already running, bring that one to the front and return None."""
    socket = QLocalSocket()
    socket.connectToServer(desktop_name)
    if socket.waitForConnected(300):
        socket.write(b"show")
        socket.waitForBytesWritten(500)
        return None
    QLocalServer.removeServer(desktop_name)
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    server.listen(desktop_name)
    return server


def main(server: dict | None = None) -> int:
    """server is what build_client.py put into a built client."""
    parser = argparse.ArgumentParser(prog="strontium", description="Strontium Cloud for the desktop")
    parser.add_argument("link", nargs="?", default="", help="an invite link")
    if server is None:
        parser.add_argument("--client", action="store_true", help="don't run a server here, but connect to one")
    parser.add_argument("--hidden", action="store_true", help="start in the tray, for example when you sign in to the computer")
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args()
    if server is None and args.client:
        server = {"url": "", "cert": None, "fixed": False}
    if server:  # keeps its settings apart from the app that runs the server, which may be on the same computer
        name = "client-" + hashlib.sha256(server["url"].encode()).hexdigest()[:12] if server["fixed"] else "client"
        os.environ.setdefault("STRONTIUM_CONFIG", str(home_folder() / name))
    where = {"filename": config_dir() / "client.log", "filemode": "w", "encoding": "utf-8"} if getattr(sys, "frozen", False) else {}
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(message)s" if where else "%(levelname)s %(message)s", **where)
    log.setLevel(logging.INFO)
    log.info("Strontium Cloud %s, Qt %s", __version__, qVersion())
    QGuiApplication.setDesktopFileName("strontium-cloud")
    app = QApplication(sys.argv[:1])
    app.setApplicationName("Strontium Cloud")
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("strontium.cloud")
    name = "strontium-" + hashlib.sha256(str(config_dir()).encode()).hexdigest()[:16]
    listener = only_one(name)
    if listener is None:
        return 0
    desktop = Desktop(app, args.link, args.hidden, server)
    sys.excepthook = desktop.crashed
    listener.newConnection.connect(lambda: (listener.nextPendingConnection().deleteLater(), desktop.show()))
    # Python only notices Ctrl+C while it runs, so give it a moment now and then.
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: desktop.really_quit())
    tick = QTimer(interval=300)
    tick.timeout.connect(lambda: None)
    tick.start()
    QTimer.singleShot(0, desktop, desktop.start)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
