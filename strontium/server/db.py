"""SQLite storage for everything except file contents."""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'member',      -- owner | member
    disabled INTEGER NOT NULL DEFAULT 0,
    totp_secret TEXT,
    totp_on INTEGER NOT NULL DEFAULT 0,       -- two-factor login is on, with an app or by email
    totp_last INTEGER NOT NULL DEFAULT 0,     -- last accepted time step, stops replays
    avatar BLOB,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS signups (             -- people who wait for the owner's approval
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    outside INTEGER NOT NULL,                 -- asked through Funnel
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS recovery_codes (
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    code_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS mail_codes (          -- people whose two-factor codes come by email instead of from an app
    user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    email TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS identities (          -- Google and Microsoft accounts that people sign in with
    provider TEXT NOT NULL,
    subject TEXT NOT NULL,                    -- the provider's own id. Email addresses can change hands.
    user_id TEXT REFERENCES users(id) ON DELETE CASCADE,
    signup_id TEXT REFERENCES signups(id) ON DELETE CASCADE,  -- until the owner approves
    email TEXT NOT NULL,                      -- only to show it
    created_at REAL NOT NULL,
    PRIMARY KEY (provider, subject)
);

CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind TEXT NOT NULL DEFAULT 'login',       -- login | app (WebDAV password)
    device TEXT NOT NULL,
    trusted INTEGER NOT NULL DEFAULT 0,       -- signed in at home, or paired by a device that was
    created_at REAL NOT NULL,
    seen_at REAL NOT NULL,
    expires_at REAL
);
CREATE TABLE IF NOT EXISTS pairings (
    code_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    trusted INTEGER NOT NULL,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS invites (
    id TEXT PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    note TEXT NOT NULL DEFAULT '',
    quota INTEGER,
    max_uses INTEGER NOT NULL DEFAULT 1,
    uses INTEGER NOT NULL DEFAULT 0,
    expires_at REAL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS groups (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    created_by TEXT REFERENCES users(id) ON DELETE SET NULL
);
CREATE TABLE IF NOT EXISTS group_members (
    group_id TEXT NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    PRIMARY KEY (group_id, user_id)
);

CREATE TABLE IF NOT EXISTS drives (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,                       -- personal | shared
    owner_id TEXT REFERENCES users(id) ON DELETE CASCADE,  -- personal drives only
    quota INTEGER,                            -- bytes, NULL = no limit
    rev INTEGER NOT NULL DEFAULT 0,           -- goes up on every change, so clients can poll cheaply
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS drive_members (
    drive_id TEXT NOT NULL REFERENCES drives(id) ON DELETE CASCADE,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    PRIMARY KEY (drive_id, user_id)
);
CREATE TABLE IF NOT EXISTS nodes (
    id TEXT PRIMARY KEY,
    drive_id TEXT NOT NULL REFERENCES drives(id) ON DELETE CASCADE,
    parent_id TEXT REFERENCES nodes(id) ON DELETE CASCADE,  -- NULL for the root of a drive
    kind TEXT NOT NULL,                       -- folder | file
    name TEXT NOT NULL,
    name_key TEXT NOT NULL,                   -- case-folded, so names also fit Windows and macOS
    mime TEXT,
    size INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT,
    version INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    created_by TEXT REFERENCES users(id) ON DELETE SET NULL,
    modified_at REAL NOT NULL,
    modified_by TEXT REFERENCES users(id) ON DELETE SET NULL,
    trashed_at REAL                           -- set on the item itself, not on what is inside it
);
CREATE UNIQUE INDEX IF NOT EXISTS nodes_name ON nodes(parent_id, name_key) WHERE trashed_at IS NULL;
CREATE INDEX IF NOT EXISTS nodes_parent ON nodes(parent_id);
CREATE INDEX IF NOT EXISTS nodes_drive ON nodes(drive_id, modified_at);
CREATE TABLE IF NOT EXISTS versions (
    node_id TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    number INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    size INTEGER NOT NULL,
    mime TEXT,
    created_at REAL NOT NULL,
    created_by TEXT REFERENCES users(id) ON DELETE SET NULL,
    note TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (node_id, number)
);
CREATE INDEX IF NOT EXISTS versions_sha ON versions(sha256);
CREATE INDEX IF NOT EXISTS versions_size ON versions(node_id, size);
CREATE TABLE IF NOT EXISTS uploads (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    parent_id TEXT,
    node_id TEXT,
    name TEXT NOT NULL,
    size INTEGER NOT NULL,
    modified_at REAL,
    on_conflict TEXT NOT NULL,
    if_version INTEGER,
    unpack INTEGER NOT NULL DEFAULT 0,        -- a ZIP of a folder, to be unpacked on arrival
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS share_keys (
    id TEXT PRIMARY KEY,
    node_id TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    code TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL,
    max_uses INTEGER,
    uses INTEGER NOT NULL DEFAULT 0,
    expires_at REAL,
    created_by TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS key_redemptions (
    key_id TEXT NOT NULL REFERENCES share_keys(id) ON DELETE CASCADE,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    PRIMARY KEY (key_id, user_id)
);
CREATE TABLE IF NOT EXISTS shares (
    id TEXT PRIMARY KEY,
    node_id TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    user_id TEXT REFERENCES users(id) ON DELETE CASCADE,
    group_id TEXT REFERENCES groups(id) ON DELETE CASCADE,
    key_id TEXT REFERENCES share_keys(id) ON DELETE CASCADE,  -- cancelling the key ends the access
    role TEXT NOT NULL,
    created_by TEXT REFERENCES users(id) ON DELETE SET NULL,
    created_at REAL NOT NULL,
    CHECK ((user_id IS NULL) <> (group_id IS NULL))
);
CREATE INDEX IF NOT EXISTS shares_node ON shares(node_id);
CREATE INDEX IF NOT EXISTS shares_user ON shares(user_id);
CREATE TABLE IF NOT EXISTS trusted_only (        -- people who only take files from accounts they trust
    user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS contacts (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    other_id TEXT REFERENCES users(id) ON DELETE SET NULL,  -- NULL if there is no such account
    name TEXT NOT NULL,                       -- as this person entered or saw it
    kind TEXT NOT NULL,                       -- trusted | blocked
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS contacts_user ON contacts(user_id, other_id);
-- Which shares count for whom. A block works in both directions, also inside a group. Whoever only takes files from
-- trusted accounts still gets what they entered a share key for.
CREATE VIEW IF NOT EXISTS reaches AS
    SELECT s.id, s.node_id, s.role, s.key_id, s.created_by, s.created_at, u.id AS user_id
    FROM users u JOIN shares s ON s.user_id=u.id OR s.group_id IN (SELECT group_id FROM group_members WHERE user_id=u.id)
    JOIN nodes n ON n.id=s.node_id JOIN drives d ON d.id=n.drive_id
    WHERE NOT EXISTS (SELECT 1 FROM contacts c WHERE c.kind='blocked'
            AND ((c.user_id=u.id AND c.other_id IN (s.created_by, d.owner_id)) OR (c.other_id=u.id AND c.user_id IN (s.created_by, d.owner_id))))
        AND (s.key_id IS NOT NULL OR NOT EXISTS (SELECT 1 FROM trusted_only t WHERE t.user_id=u.id)
            OR EXISTS (SELECT 1 FROM contacts c WHERE c.kind='trusted' AND c.user_id=u.id AND c.other_id IN (s.created_by, d.owner_id)));
CREATE TABLE IF NOT EXISTS links (
    id TEXT PRIMARY KEY,
    node_id TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    token TEXT NOT NULL UNIQUE,
    password_hash TEXT,
    expires_at REAL,
    views INTEGER NOT NULL DEFAULT 0,
    created_by TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS comments (
    id TEXT PRIMARY KEY,
    node_id TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    user_id TEXT REFERENCES users(id) ON DELETE SET NULL,
    body TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS stars (
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    node_id TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    PRIMARY KEY (user_id, node_id)
);
CREATE TABLE IF NOT EXISTS activity (
    id INTEGER PRIMARY KEY,
    node_id TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    user_id TEXT REFERENCES users(id) ON DELETE SET NULL,
    action TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS activity_node ON activity(node_id, at);
CREATE VIRTUAL TABLE IF NOT EXISTS search_index USING fts5(node_id UNINDEXED, body);
"""
# Which row of search_index belongs to a file. The index itself can only be read from start to end to find that.
SEARCH_ROWS = """
CREATE TABLE search_rows (node_id TEXT PRIMARY KEY REFERENCES nodes(id) ON DELETE CASCADE, row INTEGER NOT NULL) WITHOUT ROWID;
INSERT OR IGNORE INTO search_rows SELECT s.node_id, s.rowid FROM search_index s JOIN nodes n ON n.id=s.node_id;
"""


def new_id() -> str:
    return secrets.token_hex(8)


class Database:
    """One SQLite connection per thread. Reads are plain, writes go through tx()."""

    def __init__(self, path: Path):
        self.path = path
        self._local = threading.local()
        self.closed = threading.Event()
        fresh = not path.exists()
        self.conn.executescript(SCHEMA)
        if self.one("SELECT 1 FROM sqlite_master WHERE name='search_rows'") is None:
            self.conn.executescript(f"BEGIN IMMEDIATE; {SEARCH_ROWS} COMMIT;")
        if fresh and os.name == "posix":
            path.chmod(0o600)

    @property
    def conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            if self.closed.is_set():
                raise sqlite3.ProgrammingError("The database is closed.")
            conn = sqlite3.connect(self.path, timeout=30, isolation_level=None, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            self._local.conn = conn
        return conn

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """A write transaction. Nested calls join the outer one."""
        conn = self.conn
        if conn.in_transaction:
            yield conn
            return
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")

    def all(self, sql: str, *args) -> list[sqlite3.Row]:
        return self.conn.execute(sql, args).fetchall()

    def one(self, sql: str, *args) -> sqlite3.Row | None:
        return self.conn.execute(sql, args).fetchone()

    def get_setting(self, key: str, default=None):
        row = self.one("SELECT value FROM settings WHERE key=?", key)
        return default if row is None else json.loads(row["value"])

    def set_setting(self, key: str, value) -> None:
        with self.tx() as c:
            c.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, json.dumps(value)))

    def close(self) -> None:
        """Let go of every connection. SQLite crashes if one is closed while another thread
        still uses it, so a busy connection closes by itself when that thread is done."""
        self.closed.set()
        self._local = threading.local()


def now() -> float:
    return time.time()
