"""Lets the video player stream from the cloud.

Qt's player can't send a sign-in token or check our certificate. It connects to
this small server instead, which only listens on this computer and only answers
addresses that contain a random secret.
"""

from __future__ import annotations

import re
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx

from strontium.client.api import ApiError, CloudClient


class MediaProxy:
    def __init__(self, client: CloudClient):
        self.items: dict[str, tuple[str, str]] = {}
        proxy = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self) -> None:
                secret, _, part = self.path[1:].partition("/")
                item = proxy.items.get(secret)
                if item is None or not (part.startswith("media.") or re.fullmatch(r"\d+(\.m3u8|-\d+\.ts)", part)):
                    self.send_error(404)
                    return
                what = "content" if part.startswith("media.") else f"video/{part}"
                headers = {"Range": self.headers["Range"]} if self.headers["Range"] else {}
                try:
                    answer = client.send("GET", f"/api/nodes/{item[0]}/{what}", headers=headers, stream=True)
                except ApiError as e:
                    self.send_error(e.status or 502)
                    return
                try:
                    self.send_response(answer.status_code)
                    for name in ("content-length", "content-range", "accept-ranges", "content-type"):
                        if name in answer.headers:
                            self.send_header(name, answer.headers[name])
                    self.send_header("Connection", "close")
                    self.end_headers()
                    if self.command == "GET":
                        for chunk in answer.iter_bytes(1 << 16):
                            self.wfile.write(chunk)
                except (OSError, httpx.HTTPError):
                    pass  # the player closed or jumped somewhere else
                finally:
                    self.close_connection = True
                    answer.close()

            do_HEAD = do_GET

            def log_message(self, *args) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True, name="media").start()

    def url(self, node: dict) -> str:
        """The original. With 720.m3u8 instead of the last part, it is the video in that quality."""
        secret = secrets.token_urlsafe(24)
        self.items[secret] = (node["id"], node["name"])
        ext = node["name"].rsplit(".", 1)[-1] if "." in node["name"] else "bin"
        return f"http://127.0.0.1:{self.server.server_port}/{secret}/media.{ext if ext.isalnum() else 'bin'}"

    def forget(self) -> None:
        self.items.clear()

    def close(self) -> None:
        threading.Thread(target=self.server.shutdown, daemon=True).start()
        self.server.server_close()
