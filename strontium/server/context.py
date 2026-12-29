"""What every route needs: the parts of the server, and who is asking."""

from __future__ import annotations

import ipaddress
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path

from fastapi import Request
from starlette.requests import HTTPConnection

from . import security
from .db import Database, now
from .files import ROLE_NAMES, CloudError, Files
from .funnel import Funnel
from .live import LiveDocs
from .logins import Flows
from .mail import MailCodes
from .storage import Mover
from .videos import Videos

SESSION_DAYS = 90
COOKIE = "strontium"

STANDARD_QUOTA = 30 * 10**9  # bytes in each account


class Cloud:
    def __init__(self, data: Path, port: int = 8765, funnel_port: int = 8766, https: bool = True):
        data.mkdir(parents=True, exist_ok=True)
        try:
            data.chmod(0o700)
        except OSError:
            pass
        self.data, self.port, self.https = data, port, https
        self.db = Database(data / "strontium.db")
        self._standard_quota()
        self.files = Files(self.db, data)
        self.videos = Videos(self.files)
        self.funnel = Funnel(self.db, funnel_port)
        self.live = LiveDocs(self)
        self.throttle = security.Throttle(limit=10, window=300)
        self.wide_throttle = security.Throttle(limit=60, window=300)
        self.logins = Flows()
        self.mail = MailCodes(self.db)
        self.confirmed: dict[str, float] = {}  # when a session was last confirmed by Google or Microsoft
        self.verified: dict[str, float] = {}  # when a session last gave a two-factor code
        self.new_factor: dict[str, tuple[str, str]] = {}  # what someone is setting up: ("app", secret) or ("email", address)
        self.jobs: dict[str, dict] = {}
        self.jobs_lock = threading.Lock()
        self.setup_code = security.new_code()
        self.lan_url = ""
        self.fingerprint = ""
        self.mover: Mover | None = None  # set by the command line, which can restart the server
        self.stop = lambda: None

    def _standard_quota(self) -> None:
        """Clouds from before the standard limit get it once. A limit the owner chose, or removes later, stays."""
        with self.db.tx() as c:
            if c.execute("SELECT 1 FROM settings WHERE key='standard_quota'").fetchone() is None:
                self.db.set_setting("standard_quota", STANDARD_QUOTA)
                c.execute("UPDATE drives SET quota=? WHERE kind='personal' AND quota IS NULL", (STANDARD_QUOTA,))
                c.execute("UPDATE invites SET quota=? WHERE quota IS NULL", (STANDARD_QUOTA,))

    def close(self) -> None:
        self.funnel.stop()
        self.videos.close()
        self.db.close()

    def throttle_check(self, *keys: str) -> None:
        if self.throttle.blocked(*keys) or self.wide_throttle.blocked(*keys):
            raise CloudError(429, "Too many wrong attempts. Wait five minutes and try again.", "throttled")


@dataclass
class User:
    id: str
    name: str
    is_owner: bool
    session_id: str
    trusted: bool
    row: sqlite3.Row


def cloud_of(conn: HTTPConnection) -> Cloud:
    return conn.app.state.cloud


def via_funnel(conn: HTTPConnection) -> bool:
    return conn.scope.get("strontium.funnel", False)


def client_ip(conn: HTTPConnection) -> str:
    """For throttling. Tunnel programs report the visitor's address in a header."""
    if via_funnel(conn):
        header = conn.headers.get("cf-connecting-ip") or conn.headers.get("x-forwarded-for", "").split(",")[-1]
        try:
            return "funnel " + str(ipaddress.ip_address(header.strip()))
        except ValueError:
            return "funnel"
    return conn.client.host if conn.client else "?"


def need_open(conn: HTTPConnection) -> None:
    """Sign-in pages, public links and similar work from outside only in “anyone” mode."""
    if via_funnel(conn) and cloud_of(conn).funnel.access != "anyone":
        raise CloudError(403, "From outside, this cloud only accepts devices that were connected at home.", "home_only")


def find_session(cloud: Cloud, token: str, kind: str) -> tuple[sqlite3.Row, sqlite3.Row] | None:
    session = cloud.db.one("SELECT * FROM sessions WHERE token_hash=? AND kind=?", security.digest(token), kind)
    if session is None or (session["expires_at"] and session["expires_at"] < now()):
        return None
    user = cloud.db.one("SELECT * FROM users WHERE id=? AND disabled=0", session["user_id"])
    if user is None:
        return None
    if now() - session["seen_at"] > 300:
        with cloud.db.tx() as c:
            expires = now() + SESSION_DAYS * 86400 if kind == "login" else None
            c.execute("UPDATE sessions SET seen_at=?, expires_at=? WHERE id=?", (now(), expires, session["id"]))
    return session, user


def authenticate(conn: HTTPConnection) -> User:
    cloud = cloud_of(conn)
    header = conn.headers.get("authorization", "")
    token = header[7:] if header.lower().startswith("bearer ") else ""
    if not token:
        token = conn.cookies.get(COOKIE, "")
        # Browsers attach cookies by themselves. Another website can't add this header.
        if token and conn.scope["type"] == "http" and conn.scope["method"] not in ("GET", "HEAD"):
            if conn.headers.get("x-strontium") != "1":
                raise CloudError(403, "Blocked a request from another website.", "csrf")
        if token and conn.scope["type"] == "websocket":
            origin = conn.headers.get("origin", "").split("://")[-1]
            if origin != conn.headers.get("host"):
                raise CloudError(403, "Blocked a request from another website.", "csrf")
    found = find_session(cloud, token, "login") if token else None
    if found is None:
        raise CloudError(401, "Sign in first.", "signed_out")
    session, user = found
    if via_funnel(conn) and cloud.funnel.access != "anyone" and not session["trusted"]:
        need_open(conn)
    return User(user["id"], user["display_name"], user["role"] == "owner", session["id"], bool(session["trusted"]), user)


def current_user(request: Request) -> User:
    return authenticate(request)


def owner_only(request: Request) -> User:
    user = authenticate(request)
    if not user.is_owner:
        raise CloudError(403, "Only the owner of this cloud can do that.", "forbidden")
    return user


def describe(cloud: Cloud, user_id: str, rows: list[sqlite3.Row], base_role: int | None = None) -> list[dict]:
    """Nodes as the apps see them. base_role skips the access lookup for items in one folder."""
    db = cloud.db
    stars = {r["node_id"] for r in db.all("SELECT node_id FROM stars WHERE user_id=?", user_id)}
    shared = {
        r["node_id"]
        for r in db.all("SELECT node_id FROM shares UNION SELECT node_id FROM links UNION SELECT node_id FROM share_keys")
    }
    names = {r["id"]: r["display_name"] for r in db.all("SELECT id, display_name FROM users")}
    out = []
    for n in rows:
        role = base_role
        if role is None or (role < 4 and n["id"] in shared):
            role = cloud.files.access(user_id, n["id"])[0]
        out.append({
            "id": n["id"], "drive_id": n["drive_id"], "parent_id": n["parent_id"], "kind": n["kind"],
            "name": n["name"], "mime": n["mime"], "size": n["size"], "sha256": n["sha256"], "version": n["version"],
            "created_at": n["created_at"], "modified_at": n["modified_at"], "trashed_at": n["trashed_at"],
            "modified_by": names.get(n["modified_by"], ""), "created_by": names.get(n["created_by"], ""),
            "role": ROLE_NAMES.get(role, ""), "starred": n["id"] in stars, "shared": n["id"] in shared,
        })  # fmt: skip
    return out
