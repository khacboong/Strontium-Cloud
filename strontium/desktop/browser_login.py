"""Signing in with Google or Microsoft through the person's own browser.

The browser comes back to a small page that this app offers on its own computer for a moment. The
ticket it brings only works together with a secret that never leaves the app.
"""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
from collections.abc import Callable
from html import escape
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

from PySide6.QtCore import QObject, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices

from strontium.client.api import ApiError, Cancelled, CloudClient

from .tasks import run

NAMES = {"google": "Google", "microsoft": "Microsoft"}
MINUTES = 10
PAGE = """<!doctype html><html lang="en"><meta charset="utf-8"><title>Strontium Cloud</title>
<style>body{font:16px system-ui,sans-serif;display:grid;place-items:center;height:90vh;color:#1d2623;background:#f4f6f5}</style>
<main><h1>%s</h1><p>%s</p></main></html>"""


class BrowserLogin(QObject):
    """One try. ok gets {"ticket", "secret"} for /auth/finish."""

    ready = Signal(str)

    def __init__(self, owner: QObject, client: CloudClient, provider: str, ok: Callable, failed: Callable, invite: str = "", link: bool = False):
        super().__init__(owner)
        self.client, self.provider, self.invite, self.link = client, provider, invite, link
        self.cancel = threading.Event()
        self.ready.connect(lambda url: QDesktopServices.openUrl(QUrl(url)), Qt.ConnectionType.QueuedConnection)
        self.destroyed.connect(self.cancel.set)
        run(self, self._work, ok, failed)

    def _work(self) -> dict:
        secret, found = secrets.token_urlsafe(32), []

        class Answer(BaseHTTPRequestHandler):
            timeout = 5  # so that a connection without a request doesn't hold everything up

            def do_GET(self) -> None:
                ticket = parse_qs(urlsplit(self.path).query).get("login", [""])[0]
                if ticket:
                    found.append(ticket)
                title, text = ("Go back to Strontium Cloud", "You can close this page.") if ticket else ("Nothing to see here", "")
                body = (PAGE % (escape(title), escape(text))).encode()
                self.send_response(200 if ticket else 404)
                for name, value in (("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(body))), ("Connection", "close")):
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_) -> None:
                pass  # the address holds the ticket

        with HTTPServer(("127.0.0.1", 0), Answer) as server:
            server.timeout = 0.3
            answer = self.client.post(
                f"/auth/{self.provider}/start", return_to=f"http://127.0.0.1:{server.server_port}/",
                challenge=hashlib.sha256(secret.encode()).hexdigest(), invite=self.invite, link=self.link,
            )  # fmt: skip
            self.ready.emit(answer["url"])
            end = time.monotonic() + MINUTES * 60
            while not found:
                if self.cancel.is_set():
                    raise Cancelled
                if time.monotonic() > end:
                    raise ApiError(0, "Nobody signed in within ten minutes. Try again.", "late")
                server.handle_request()
        return {"ticket": found[0], "secret": secret}
