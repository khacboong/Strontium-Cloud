"""Starts the desktop app: strontium"""

from __future__ import annotations

import argparse
import hashlib
import logging
import signal
import sys

from PySide6.QtCore import QObject, QTimer, qVersion
from PySide6.QtGui import QGuiApplication
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from strontium import __version__
from strontium.client.api import CloudClient, probe

from . import dialogs, theme
from .config import Config, config_dir
from .connect import Gate, split_link
from .host import ADDRESS, Host
from .tasks import message_of, run
from .widgets import confirm
from .window import Window

log = logging.getLogger("strontium")


class Desktop(QObject):
    def __init__(self, app: QApplication, link: str = "", hidden: bool = False):
        super().__init__()
        self.app, self.link, self.hidden = app, link, hidden
        self.config = Config()
        self.host = Host()
        self.gate: Gate | None = None
        self.window: Window | None = None
        self.client: CloudClient | None = None
        self.quitting = False
        self.told = False
        theme.apply(app, self.config["theme"])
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
        if self.link:
            self.open_gate().welcome()
            self.gate.connect_to(self.link)
        elif self.config["hosting"]:
            self.start_hosting()
        elif self.config["token"]:
            self.sign_in()
        else:
            self.open_gate().welcome()

    def open_gate(self) -> Gate:
        if self.gate is None:
            self.gate = Gate()
            self.gate.host_wanted.connect(self.start_hosting)
            self.gate.signed_in.connect(self.signed_in)
            self.gate.installEventFilter(self)
            if not self.hidden:
                self.gate.show()
        return self.gate

    def start_hosting(self) -> None:
        gate = self.open_gate()
        gate.waiting("Starting your cloud")

        def ok(found: dict) -> None:
            self.config.set(hosting=True)
            if self.config["token"] and not found["info"]["needs_setup"]:
                self.config.set(home_url=found["url"], cert=found["cert"])
                self.sign_in()
            else:
                gate.arrived(found, hosting=True)

        def failed(error: Exception) -> None:
            gate.problem("Can't start your cloud", message_of(error), self.start_hosting)

        log.info("Starting the server on this computer")
        run(gate, self.host.start, ok, failed)

    def signed_in(self, found: dict, token: str) -> None:
        here = found["url"] == ADDRESS and self.config["hosting"]
        self.config.set(home_url=found["url"], cert=found["cert"], token=token, outside_url="", hosting=here)
        self.sign_in()

    def sign_in(self) -> None:
        config = self.config
        gate = self.open_gate()
        gate.waiting("Opening your cloud")
        client = CloudClient(config["home_url"], config["cert"], config["token"], config["outside_url"])

        def ok(me: dict) -> None:
            self.client = client
            self.open_window(me)

        def failed(error: Exception) -> None:
            client.close()
            if getattr(error, "code", "") in ("signed_out", "disabled"):
                self.ask_login(message_of(error))
            else:
                gate.problem("Can't open your cloud", message_of(error), self.start)

        run(gate, lambda: client.get("/me"), ok, failed)

    def ask_login(self, note: str = "") -> None:
        """The token no longer works. The address and the synced folder are kept."""
        self.config.set(token="")
        gate = self.open_gate()
        gate.waiting("Opening your cloud")
        address = self.config["home_url"]
        run(gate, lambda: probe(address), lambda found: gate.login(found, note), lambda e: gate.problem("Can't open your cloud", message_of(e), self.start))

    def open_window(self, me: dict) -> None:
        log.info("Signed in at %s", self.client.base)
        self.window = Window(self.config, self.client, me)
        self.window.installEventFilter(self)
        self.window.signed_out.connect(self.signed_out)
        self.window.theme_chosen.connect(self.choose_theme)
        self.window.quit_wanted.connect(self.quit)
        if not self.hidden or not self.tray:
            self.window.show()
        self.close_gate()

    def close_gate(self) -> None:
        if self.gate:
            self.gate.removeEventFilter(self)
            self.gate.stop()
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
        self.client.close()
        self.client = None
        address = self.config["home_url"]
        self.config.forget_account()
        gate = self.open_gate()
        if self.config["hosting"]:
            gate.waiting("Opening your cloud")
            run(gate, lambda: probe(address), lambda found: gate.arrived(found, hosting=True), lambda _: gate.welcome())
        else:
            gate.welcome()

    def choose_theme(self, choice: str) -> None:
        self.config.set(theme=choice)
        self.recolor()

    def recolor(self) -> None:
        """Icons have their color painted in, so the window is built again."""
        if self.window and self.window.transfers.busy:
            self.window.toast("The colors change after your transfers finish.")
            self.window.transfers.finished.connect(self.recolor)
            return
        theme.apply(self.app, self.config["theme"])
        if self.window:
            me, was_open = self.window.me, self.window.isVisible()
            self.close_window()
            self.hidden = not was_open
            self.open_window(me)

    def show(self) -> None:
        self.hidden = False
        shown = self.window or self.gate
        if shown:
            shown.showNormal() if shown.isMinimized() else shown.show()
            shown.raise_()
            shown.activateWindow()

    def show_sync(self) -> None:
        self.show()
        if self.window:
            dialogs.sync_dialog(self.window, self.window)

    def eventFilter(self, watched, event) -> bool:
        if event.type() == event.Type.Close and not self.quitting:
            event.ignore()
            self.closing()
            return True
        return False

    def closing(self) -> None:
        """The window's close button. Hosting and sync go on in the tray."""
        background = self.config["hosting"] or self.config["sync_on"] or self.config["photos_on"]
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


def main() -> int:
    parser = argparse.ArgumentParser(prog="strontium", description="Strontium Cloud for the desktop")
    parser.add_argument("link", nargs="?", default="", help="the link to your cloud, or an invite link")
    parser.add_argument("--hidden", action="store_true", help="start in the tray, for example when you sign in to the computer")
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    log.setLevel(logging.INFO)
    log.info("Strontium Cloud %s, Qt %s", __version__, qVersion())
    QGuiApplication.setDesktopFileName("strontium-cloud")
    app = QApplication(sys.argv[:1])
    app.setApplicationName("Strontium Cloud")
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("strontium.cloud")
    name = "strontium-" + hashlib.sha256(str(config_dir()).encode()).hexdigest()[:16]
    server = only_one(name)
    if server is None:
        return 0
    desktop = Desktop(app, args.link if split_link(args.link)[0] else "", args.hidden)
    server.newConnection.connect(lambda: (server.nextPendingConnection().deleteLater(), desktop.show()))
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
