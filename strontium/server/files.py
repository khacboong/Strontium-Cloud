"""Drives, folders, files and who may touch them."""

from __future__ import annotations

import hashlib
import io
import mimetypes
import os
import re
import shutil
import sqlite3
import threading
import time
import unicodedata
import zipfile
import zlib
from collections.abc import Callable, Iterator
from pathlib import Path

from strontium.common import TEXT_EXT, file_sha256, is_text_name

from .db import Database, new_id, now

ROLES = {"viewer": 1, "commenter": 2, "editor": 3, "manager": 4}
ROLE_NAMES = {v: k for k, v in ROLES.items()}
KEEP_VERSIONS = 100
TRASH_DAYS = 30
INDEX_LIMIT = 1_000_000
FREE_SPACE_RESERVE = 200 * 1024 * 1024
MAX_ZIP_ENTRIES = 200_000
MAX_DEPTH = 100
COUNT_EVERY = 500  # files of a folder that are unpacked between two looks at the storage limit

for _ext, _type in {
    ".md": "text/markdown", ".heic": "image/heic", ".heif": "image/heif", ".webp": "image/webp",
    ".mkv": "video/x-matroska", ".flac": "audio/flac", ".m4a": "audio/mp4", ".opus": "audio/ogg",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".odt": "application/vnd.oasis.opendocument.text", ".ts": "text/plain", ".yaml": "text/plain",
    ".yml": "text/plain", ".toml": "text/plain", ".csv": "text/csv", ".js": "text/javascript",
}.items():  # fmt: skip
    mimetypes.add_type(_type, _ext)

class CloudError(Exception):
    """An error with a message that is meant for the person using the app."""

    def __init__(self, status: int, message: str, code: str = "error", **more):
        super().__init__(message)
        self.status, self.message, self.code, self.more = status, message, code, more


def not_found() -> CloudError:
    # Also used when access is missing, so ids can't be probed.
    return CloudError(404, "That file or folder doesn't exist, or you don't have access to it.", "not_found")


def clean_name(name: str) -> str:
    name = unicodedata.normalize("NFC", name).strip()
    if not name or name in (".", "..") or name.endswith("."):
        raise CloudError(400, "That name can't be used.", "bad_name")
    if any(ch in '/\\:*?"<>|' or ord(ch) < 32 or ord(ch) == 127 for ch in name):
        raise CloudError(400, 'Names can\'t contain / \\ : * ? " < > |', "bad_name")
    if len(name.encode()) > 240:
        raise CloudError(400, "That name is too long.", "bad_name")
    return name


def name_key(name: str) -> str:
    return unicodedata.normalize("NFC", name.casefold())


def guess_mime(name: str) -> str:
    return mimetypes.guess_type(name)[0] or ("text/plain" if is_text_name(name) else "application/octet-stream")


def split_ext(name: str) -> tuple[str, str]:
    stem, dot, ext = name.rpartition(".")
    return (stem, dot + ext) if stem else (name, "")


class Files:
    def __init__(self, db: Database, data: Path):
        self.db = db
        self.blobs = data / "blobs"
        self.incoming = data / "incoming"
        self.thumbs = data / "thumbs"
        self.videos = data / "videos"
        for folder in (self.blobs, self.incoming, self.thumbs, self.videos):
            folder.mkdir(parents=True, exist_ok=True)
        self._finishing: set[str] = set()
        self._finish_lock = threading.Lock()
        self.stopping = threading.Event()

    # ---- access -------------------------------------------------------------

    def access(self, user_id: str, node_id: str) -> tuple[int, bool]:
        """Return (role number, is it in the trash). Role 0 means no access."""
        chain = self.db.all(
            """WITH RECURSIVE up(id, parent_id, drive_id, trashed_at) AS (
                 SELECT id, parent_id, drive_id, trashed_at FROM nodes WHERE id=?
                 UNION ALL
                 SELECT n.id, n.parent_id, n.drive_id, n.trashed_at FROM nodes n JOIN up ON n.id=up.parent_id)
               SELECT * FROM up""",
            node_id,
        )
        if not chain:
            return 0, False
        role = self.drive_role(user_id, chain[0]["drive_id"])
        trashed = any(r["trashed_at"] for r in chain)
        if not trashed and role < 4:
            marks = ",".join("?" * len(chain))
            rows = self.db.all(
                f"""SELECT r.role FROM reaches r LEFT JOIN share_keys k ON k.id=r.key_id
                    WHERE r.user_id=? AND r.node_id IN ({marks}) AND (k.expires_at IS NULL OR k.expires_at > ?)""",
                user_id, *[r["id"] for r in chain], now(),
            )  # fmt: skip
            role = max([role, *(ROLES[r["role"]] for r in rows)])
        return role, trashed

    def drive_role(self, user_id: str, drive_id: str) -> int:
        row = self.db.one(
            """SELECT d.kind, d.owner_id, m.role FROM drives d
               LEFT JOIN drive_members m ON m.drive_id=d.id AND m.user_id=? WHERE d.id=?""",
            user_id, drive_id,
        )  # fmt: skip
        if row is None:
            return 0
        if row["kind"] == "personal":
            return 4 if row["owner_id"] == user_id else 0
        return ROLES.get(row["role"], 0)

    def need(self, user_id: str, node_id: str, role: str = "viewer", trashed: bool = False) -> sqlite3.Row:
        """Return the node if the user has at least this role, else raise."""
        have, in_trash = self.access(user_id, node_id)
        if not have or (in_trash and not trashed):
            raise not_found()
        if have < ROLES[role]:
            raise CloudError(403, f"You need {role} access to do that.", "forbidden")
        return self.db.one("SELECT * FROM nodes WHERE id=?", node_id)

    def need_parent(self, user_id: str, node: sqlite3.Row, trashed: bool = False) -> None:
        """Moving or deleting an item changes its folder, so that needs edit access too."""
        if node["parent_id"] is None:
            raise CloudError(400, "The top folder of a drive can't be moved or deleted.", "is_root")
        self.need(user_id, node["id"], "editor", trashed)
        have, _ = self.access(user_id, node["parent_id"])
        if have < ROLES["editor"]:
            raise CloudError(403, "Only someone who can edit the folder it's in can do that.", "forbidden")

    # ---- reading ------------------------------------------------------------

    def children(self, node_id: str) -> list[sqlite3.Row]:
        return self.db.all(
            "SELECT * FROM nodes WHERE parent_id=? AND trashed_at IS NULL ORDER BY kind DESC, name_key", node_id
        )

    def child(self, parent_id: str, name: str) -> sqlite3.Row | None:
        return self.db.one(
            "SELECT * FROM nodes WHERE parent_id=? AND name_key=? AND trashed_at IS NULL",
            parent_id, name_key(unicodedata.normalize("NFC", name)),
        )  # fmt: skip

    def tree(self, node_id: str) -> list[sqlite3.Row]:
        """The node and everything below it, parents before children."""
        return self.db.all(
            """WITH RECURSIVE sub(id, depth) AS (
                 SELECT id, 0 FROM nodes WHERE id=?
                 UNION ALL
                 SELECT n.id, depth+1 FROM nodes n JOIN sub ON n.parent_id=sub.id WHERE n.trashed_at IS NULL)
               SELECT n.*, sub.depth FROM sub JOIN nodes n ON n.id=sub.id ORDER BY sub.depth, n.name_key""",
            node_id,
        )

    def is_inside(self, node_id: str, ancestor_id: str) -> bool:
        return (
            self.db.one(
                """WITH RECURSIVE up(id) AS (
                     SELECT ? UNION ALL SELECT n.parent_id FROM nodes n JOIN up ON n.id=up.id WHERE n.parent_id IS NOT NULL)
                   SELECT 1 FROM up WHERE id=?""",
                node_id, ancestor_id,
            )
            is not None
        )  # fmt: skip

    def path_to(self, user_id: str, node_id: str) -> list[sqlite3.Row]:
        """Folders from the highest one the user can see, down to the node."""
        out: list[sqlite3.Row] = []
        current: str | None = node_id
        while current and self.access(user_id, current)[0]:
            node = self.db.one("SELECT * FROM nodes WHERE id=?", current)
            out.insert(0, node)
            current = node["parent_id"]
        return out

    def drive_used(self, drive_id: str) -> int:
        return self.db.one(
            "SELECT COALESCE(SUM(v.size),0) AS n FROM versions v JOIN nodes n ON n.id=v.node_id WHERE n.drive_id=?",
            drive_id,
        )["n"]

    def blob(self, sha256: str) -> Path:
        return self.blobs / sha256[:2] / sha256

    # ---- changes ------------------------------------------------------------

    def _touch(self, drive_id: str) -> None:
        self.db.conn.execute("UPDATE drives SET rev=rev+1 WHERE id=?", (drive_id,))

    def log(self, node_id: str, user_id: str | None, action: str, detail: str = "") -> None:
        with self.db.tx() as c:
            c.execute(
                "INSERT INTO activity(node_id,user_id,action,detail,at) VALUES (?,?,?,?,?)",
                (node_id, user_id, action, detail, now()),
            )

    def create_drive(self, name: str, kind: str, owner_id: str | None, quota: int | None) -> str:
        with self.db.tx() as c:
            drive_id, t = new_id(), now()
            c.execute(
                "INSERT INTO drives(id,name,kind,owner_id,quota,created_at) VALUES (?,?,?,?,?,?)",
                (drive_id, name, kind, owner_id, quota, t),
            )
            c.execute(
                """INSERT INTO nodes(id,drive_id,parent_id,kind,name,name_key,created_at,modified_at,created_by)
                   VALUES (?,?,NULL,'folder',?,?,?,?,?)""",
                (new_id(), drive_id, name, name_key(name), t, t, owner_id),
            )
        return drive_id

    def root_of(self, drive_id: str) -> str:
        return self.db.one("SELECT id FROM nodes WHERE drive_id=? AND parent_id IS NULL", drive_id)["id"]

    def free_name(self, parent_id: str, name: str) -> str:
        """name, or "name (1)" and so on if it's taken."""
        stem, ext = split_ext(name)
        candidate, n = name, 0
        while self.child(parent_id, candidate):
            n += 1
            candidate = f"{stem} ({n}){ext}"
        return candidate

    def _insert(self, parent: sqlite3.Row, kind: str, name: str, user_id: str | None, modified: float | None = None) -> str:
        node_id, t = new_id(), now()
        self.db.conn.execute(
            """INSERT INTO nodes(id,drive_id,parent_id,kind,name,name_key,created_at,created_by,modified_at,modified_by)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (node_id, parent["drive_id"], parent["id"], kind, name, name_key(name), t, user_id, modified or t, user_id),
        )
        return node_id

    def make_folder(self, user_id: str, parent_id: str, name: str, exist_ok: bool = False) -> str:
        name = clean_name(name)
        with self.db.tx():
            parent = self.need(user_id, parent_id, "editor")
            if parent["kind"] != "folder":
                raise CloudError(400, "That isn't a folder.", "not_folder")
            existing = self.child(parent_id, name)
            if existing:
                if exist_ok and existing["kind"] == "folder":
                    return existing["id"]
                raise CloudError(409, f"There is already something called “{name}” here.", "exists")
            node_id = self._insert(parent, "folder", name, user_id)
            self._touch(parent["drive_id"])
            self.log(node_id, user_id, "created")
        return node_id

    def check_quota(self, drive_id: str, extra: int, on_disk: bool = False) -> None:
        """on_disk: the bytes are already in the storage folder, so only the limit of the drive counts them."""
        quota = self.db.one("SELECT quota FROM drives WHERE id=?", drive_id)["quota"]
        if quota is not None and self.drive_used(drive_id) + extra > quota:
            raise CloudError(413, "There isn't enough storage left. Empty the trash, delete old files, or ask the owner of this cloud for more.", "quota")
        self.check_disk(0 if on_disk else extra)

    def check_disk(self, extra: int) -> None:
        if shutil.disk_usage(self.blobs).free < extra + FREE_SPACE_RESERVE:
            raise CloudError(507, "The disk of the home cloud is full.", "disk_full")

    def add_content(
        self, user_id: str | None, source: Path, *, parent_id: str | None = None, node_id: str | None = None,
        name: str = "", modified: float | None = None, on_conflict: str = "version",
        if_version: int | None = None, note: str = "", merge_note: bool = False, sha: str | None = None,
        count_quota: bool = True,
    ) -> str:  # fmt: skip
        """Store a finished file as a new file, or as a new version of an existing one.

        The source file is consumed. The caller has already checked access. With
        merge_note, a recent version with the same note is replaced instead of
        adding another, so live editing doesn't create hundreds of versions.

        Counting what a drive holds reads every file of it. So for a folder, unpack()
        counts once for many files, and turns it off here.
        """
        sha, size = sha or file_sha256(source), source.stat().st_size

        with self.db.tx() as c:
            if node_id is None:
                name = clean_name(name)
                parent = self.db.one("SELECT * FROM nodes WHERE id=? AND kind='folder'", parent_id)
                if parent is None:
                    raise not_found()
                existing = self.child(parent_id, name)
                if existing and on_conflict == "fail":
                    raise CloudError(409, f"There is already something called “{name}” here.", "exists")
                if existing and (on_conflict == "rename" or existing["kind"] == "folder"):
                    name, existing = self.free_name(parent_id, name), None
                node_id = existing["id"] if existing else self._insert(parent, "file", name, user_id, modified)
            node = self.db.one("SELECT * FROM nodes WHERE id=?", node_id)
            if node is None or node["kind"] != "file":
                raise not_found()
            if if_version is not None and node["version"] != if_version:
                raise CloudError(409, "The file was changed by someone else in the meantime.", "version_conflict")
            if node["sha256"] == sha:
                if modified:
                    c.execute("UPDATE nodes SET modified_at=? WHERE id=?", (modified, node_id))
                source.unlink(missing_ok=True)
                return node_id
            self.check_quota(node["drive_id"], size, on_disk=True) if count_quota else self.check_disk(0)

            # Inside the transaction, so cleanup can't remove a blob we are about to reuse.
            target = self.blob(sha)
            if target.exists():
                source.unlink(missing_ok=True)
            else:
                target.parent.mkdir(exist_ok=True)
                os.replace(source, target)

            t, mime = now(), guess_mime(node["name"])
            last = self.db.one("SELECT * FROM versions WHERE node_id=? AND number=?", node_id, node["version"])
            old_shas: list[str] = []
            if merge_note and last and last["note"] == note and t - last["created_at"] < 600:
                number = node["version"]
                old_shas.append(last["sha256"])
                c.execute(
                    "UPDATE versions SET sha256=?, size=?, created_by=? WHERE node_id=? AND number=?",
                    (sha, size, user_id, node_id, number),
                )
            else:
                number = self.db.one("SELECT COALESCE(MAX(number),0)+1 AS n FROM versions WHERE node_id=?", node_id)["n"]
                c.execute(
                    "INSERT INTO versions VALUES (?,?,?,?,?,?,?,?)", (node_id, number, sha, size, mime, t, user_id, note)
                )
                old = self.db.all("SELECT * FROM versions WHERE node_id=? AND number<=?", node_id, number - KEEP_VERSIONS)
                old_shas += [r["sha256"] for r in old]
                c.execute("DELETE FROM versions WHERE node_id=? AND number<=?", (node_id, number - KEEP_VERSIONS))
                self.log(node_id, user_id, "uploaded" if number == 1 else "edited")
            c.execute(
                "UPDATE nodes SET sha256=?, size=?, mime=?, version=?, modified_at=?, modified_by=? WHERE id=?",
                (sha, size, mime, number, modified or t, user_id, node_id),
            )
            self._touch(node["drive_id"])
            self._index(node_id, node["name"], sha)
            self._drop_blobs(old_shas)
        return node_id

    def add_bytes(self, user_id: str | None, data: bytes, **kwargs) -> str:
        tmp = self.incoming / f"{new_id()}.tmp"
        tmp.write_bytes(data)
        try:
            return self.add_content(user_id, tmp, **kwargs)
        finally:
            tmp.unlink(missing_ok=True)

    def restore_version(self, user_id: str, node_id: str, number: int) -> None:
        with self.db.tx() as c:
            node = self.need(user_id, node_id, "editor")
            old = self.db.one("SELECT * FROM versions WHERE node_id=? AND number=?", node_id, number)
            if old is None:
                raise not_found()
            if old["number"] == node["version"]:
                return
            self.check_quota(node["drive_id"], old["size"], on_disk=True)
            new = self.db.one("SELECT MAX(number)+1 AS n FROM versions WHERE node_id=?", node_id)["n"]
            t = now()
            c.execute(
                "INSERT INTO versions VALUES (?,?,?,?,?,?,?,?)",
                (node_id, new, old["sha256"], old["size"], old["mime"], t, user_id, f"Restored version {number}"),
            )
            c.execute(
                "UPDATE nodes SET sha256=?, size=?, version=?, modified_at=?, modified_by=? WHERE id=?",
                (old["sha256"], old["size"], new, t, user_id, node_id),
            )
            self._touch(node["drive_id"])
            self._index(node_id, node["name"], old["sha256"])
            self.log(node_id, user_id, "restored", f"version {number}")

    def rename(self, user_id: str, node_id: str, name: str) -> None:
        name = clean_name(name)
        with self.db.tx() as c:
            node = self.need(user_id, node_id, "editor")
            if node["parent_id"] is None:
                raise CloudError(400, "Rename the drive itself instead.", "is_root")
            clash = self.child(node["parent_id"], name)
            if clash and clash["id"] != node_id:
                raise CloudError(409, f"There is already something called “{name}” here.", "exists")
            mime = guess_mime(name) if node["kind"] == "file" else None
            c.execute("UPDATE nodes SET name=?, name_key=?, mime=? WHERE id=?", (name, name_key(name), mime, node_id))
            self._touch(node["drive_id"])
            if name != node["name"]:
                self.log(node_id, user_id, "renamed", f"from {node['name']}")

    def move(self, user_id: str, node_id: str, parent_id: str, name: str | None = None) -> None:
        with self.db.tx() as c:
            node = self.need(user_id, node_id, "editor")
            self.need_parent(user_id, node)
            target = self.need(user_id, parent_id, "editor")
            if target["kind"] != "folder":
                raise CloudError(400, "That isn't a folder.", "not_folder")
            if self.is_inside(parent_id, node_id):
                raise CloudError(400, "A folder can't be moved into itself.", "loop")
            name = clean_name(name or node["name"])
            if node["parent_id"] == parent_id and name == node["name"]:
                return
            clash = self.child(parent_id, name)
            if clash and clash["id"] != node_id:
                name = self.free_name(parent_id, name)
            if node["drive_id"] != target["drive_id"]:
                # This takes the file away from the people in the old drive.
                self.need(user_id, node_id, "manager")
                ids = self._all_below(node_id)
                marks = ",".join("?" * len(ids))
                size = c.execute(f"SELECT COALESCE(SUM(size),0) FROM versions WHERE node_id IN ({marks})", ids).fetchone()[0]
                self.check_quota(target["drive_id"], size, on_disk=True)
                c.execute(f"UPDATE nodes SET drive_id=? WHERE id IN ({marks})", [target["drive_id"], *ids])
                self._touch(target["drive_id"])
            c.execute("UPDATE nodes SET parent_id=?, name=?, name_key=? WHERE id=?", (parent_id, name, name_key(name), node_id))
            self._touch(node["drive_id"])
            self.log(node_id, user_id, "moved", f"to {target['name']}")

    def copy(self, user_id: str, node_id: str, parent_id: str, name: str | None = None) -> str:
        with self.db.tx() as c:
            node = self.need(user_id, node_id)
            target = self.need(user_id, parent_id, "editor")
            if target["kind"] != "folder":
                raise CloudError(400, "That isn't a folder.", "not_folder")
            if self.is_inside(parent_id, node_id):
                raise CloudError(400, "A folder can't be copied into itself.", "loop")
            items = self.tree(node_id)
            self.check_quota(target["drive_id"], sum(n["size"] for n in items), on_disk=True)
            new_ids = {}
            for item in items:
                if item["id"] == node_id:
                    parent = target
                    item_name = self.free_name(parent_id, clean_name(name or node["name"]))
                else:
                    parent = {"id": new_ids[item["parent_id"]], "drive_id": target["drive_id"]}
                    item_name = item["name"]
                copy_id = new_ids[item["id"]] = self._insert(parent, item["kind"], item_name, user_id, item["modified_at"])
                if item["kind"] == "file":
                    c.execute(
                        "INSERT INTO versions VALUES (?,1,?,?,?,?,?,'')",
                        (copy_id, item["sha256"], item["size"], item["mime"], now(), user_id),
                    )
                    c.execute(
                        "UPDATE nodes SET sha256=?, size=?, mime=?, version=1 WHERE id=?",
                        (item["sha256"], item["size"], item["mime"], copy_id),
                    )
                    self._index(copy_id, item_name, item["sha256"])
            self._touch(target["drive_id"])
            self.log(new_ids[node_id], user_id, "copied", f"from {node['name']}")
            return new_ids[node_id]

    def trash(self, user_id: str, node_id: str) -> None:
        with self.db.tx() as c:
            node = self.need(user_id, node_id, "editor")
            self.need_parent(user_id, node)
            c.execute("UPDATE nodes SET trashed_at=? WHERE id=?", (now(), node_id))
            self._touch(node["drive_id"])
            self.log(node_id, user_id, "trashed")

    def untrash(self, user_id: str, node_id: str) -> None:
        with self.db.tx() as c:
            node = self.need(user_id, node_id, "editor", trashed=True)
            self.need_parent(user_id, node, trashed=True)
            if not node["trashed_at"]:
                return
            parent_id = node["parent_id"]
            if self.access(user_id, parent_id)[1]:
                parent_id = self.root_of(node["drive_id"])  # its folder is in the trash too
            name = self.free_name(parent_id, node["name"])
            c.execute(
                "UPDATE nodes SET trashed_at=NULL, parent_id=?, name=?, name_key=? WHERE id=?",
                (parent_id, name, name_key(name), node_id),
            )
            self._touch(node["drive_id"])
            self.log(node_id, user_id, "restored", "from the trash")

    def delete_forever(self, user_id: str, node_id: str) -> None:
        with self.db.tx():
            node = self.need(user_id, node_id, "editor", trashed=True)
            self.need_parent(user_id, node, trashed=True)
            if not self.access(user_id, node_id)[1]:
                raise CloudError(400, "Move it to the trash first.", "not_trashed")
            self._purge(node_id)

    def _all_below(self, node_id: str) -> list[str]:
        """Like tree(), but includes items that were trashed on their own."""
        rows = self.db.all(
            """WITH RECURSIVE sub(id) AS (SELECT ? UNION ALL SELECT n.id FROM nodes n JOIN sub ON n.parent_id=sub.id)
               SELECT id FROM sub""",
            node_id,
        )
        return [r["id"] for r in rows]

    def _purge(self, node_id: str) -> None:
        with self.db.tx() as c:
            node = self.db.one("SELECT drive_id FROM nodes WHERE id=?", node_id)
            if node is None:
                return
            shas = []
            for item in self._all_below(node_id):
                shas += [r["sha256"] for r in self.db.all("SELECT sha256 FROM versions WHERE node_id=?", item)]
                self._forget_text(item)
            c.execute("DELETE FROM nodes WHERE id=?", (node_id,))
            self._touch(node["drive_id"])
            self._drop_blobs(shas)

    def delete_drive(self, drive_id: str) -> None:
        with self.db.tx() as c:
            self._purge(self.root_of(drive_id))
            c.execute("DELETE FROM drives WHERE id=?", (drive_id,))

    def _drop_blobs(self, shas: list[str]) -> None:
        for sha in set(shas):
            if self.db.one("SELECT 1 FROM versions WHERE sha256=? LIMIT 1", sha) is None:
                try:
                    self.blob(sha).unlink(missing_ok=True)
                    for thumb in self.thumbs.glob(f"{sha}*"):
                        thumb.unlink(missing_ok=True)
                    shutil.rmtree(self.videos / sha, ignore_errors=True)
                except OSError:
                    pass  # Windows keeps open files. housekeeping() gets it later.

    def housekeeping(self) -> None:
        """Empty old trash, forget abandoned uploads and remove files nothing points to."""
        for row in self.db.all("SELECT id FROM nodes WHERE trashed_at < ?", now() - TRASH_DAYS * 86400):
            self._purge(row["id"])
        with self.db.tx() as c:
            c.execute("DELETE FROM uploads WHERE created_at < ?", (now() - 2 * 86400,))
            c.execute("DELETE FROM pairings WHERE expires_at < ?", (now(),))
            c.execute("DELETE FROM sessions WHERE expires_at < ?", (now(),))
        live = {r["id"] for r in self.db.all("SELECT id FROM uploads")}
        for path in self.incoming.iterdir():
            if path.stem not in live and time.time() - path.stat().st_mtime > 86400:
                path.unlink(missing_ok=True)
        for path in self.blobs.glob("*/*"):
            if self.stopping.is_set():
                return
            with self.db.tx():
                self._drop_blobs([path.name])

    # ---- chunked uploads ----------------------------------------------------

    def start_upload(self, user_id: str, *, parent_id: str | None, node_id: str | None, name: str, size: int,
                     modified: float | None, on_conflict: str, if_version: int | None, unpack: bool = False) -> str:  # fmt: skip
        if node_id:
            node = self.need(user_id, node_id, "editor")
            if node["kind"] != "file":
                raise CloudError(400, "That isn't a file.", "not_file")
            name = node["name"]
        else:
            node = self.need(user_id, parent_id or "", "editor")
            if node["kind"] != "folder":
                raise CloudError(400, "That isn't a folder.", "not_folder")
            name = clean_name(name)
        self.check_quota(node["drive_id"], size)
        upload_id = new_id()
        (self.incoming / f"{upload_id}.part").touch()
        with self.db.tx() as c:
            c.execute(
                "INSERT INTO uploads VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (upload_id, user_id, parent_id, node_id, name, size, modified, on_conflict, if_version, unpack, now()),
            )
        return upload_id

    def upload(self, user_id: str, upload_id: str) -> tuple[sqlite3.Row, Path]:
        row = self.db.one("SELECT * FROM uploads WHERE id=? AND user_id=?", upload_id, user_id)
        path = self.incoming / f"{upload_id}.part"
        if row is None or not path.exists():
            raise CloudError(404, "That upload has expired. Start it again.", "no_upload")
        return row, path

    def finish_upload(self, user_id: str, upload_id: str, sha256: str, parent_id: str | None = None,
                      progress: Callable[[int, int], None] | None = None) -> str:  # fmt: skip
        """Check that what arrived is identical to the original, then store it.

        Until now it only waited in the incoming folder, so it can still go to another folder: parent_id.
        """
        with self._finish_lock:
            if upload_id in self._finishing:
                raise CloudError(409, "That upload is already being finished.", "busy")
            self._finishing.add(upload_id)
        try:
            row, path = self.upload(user_id, upload_id)
            if path.stat().st_size != row["size"]:
                raise CloudError(409, "The upload isn't complete yet.", "incomplete")
            if parent_id and row["node_id"]:
                raise CloudError(400, "A new version of a file can't go to another folder.", "bad_upload")
            parent_id = parent_id or row["parent_id"]
            # Access may have been removed while the file was uploading.
            if self.need(user_id, row["node_id"] or parent_id, "editor")["kind"] != ("file" if row["node_id"] else "folder"):
                raise CloudError(400, "That isn't a folder.", "not_folder")
            if file_sha256(path) != sha256.lower():
                path.unlink(missing_ok=True)
                raise CloudError(422, "The file was damaged on the way. Upload it again.", "checksum")
            if row["unpack"]:
                node_id = self.unpack(user_id, path, parent_id, row["name"], progress)
                path.unlink(missing_ok=True)
            else:
                node_id = self.add_content(
                    user_id, path, parent_id=parent_id, node_id=row["node_id"], name=row["name"], sha=sha256.lower(),
                    modified=row["modified_at"], on_conflict=row["on_conflict"], if_version=row["if_version"],
                )  # fmt: skip
            with self.db.tx() as c:
                c.execute("DELETE FROM uploads WHERE id=?", (upload_id,))
            return node_id
        finally:
            with self._finish_lock:
                self._finishing.discard(upload_id)

    def unpack(
        self, user_id: str, archive: Path, parent_id: str, name: str, progress: Callable[[int, int], None] | None = None
    ) -> str:
        """Turn an uploaded ZIP back into a folder. Merges into a folder of the same name.

        Nothing is ever extracted to a path taken from the archive: contents go to a
        randomly named temporary file and names only become rows in the database.
        """
        drive_id = self.need(user_id, parent_id, "editor")["drive_id"]
        try:
            with zipfile.ZipFile(archive) as z:
                entries = z.infolist()
                if len(entries) > MAX_ZIP_ENTRIES:
                    raise CloudError(400, "That folder has too many files for one upload.", "too_many")
                # Read the declared sizes first, which stops ZIP bombs. zipfile never reads past them.
                left = sum(e.file_size for e in entries)
                self.check_quota(drive_id, left)
                plan = []
                for entry in entries:
                    if entry.flag_bits & 1:
                        raise CloudError(400, "Encrypted ZIP files can't be unpacked.", "bad_zip")
                    parts = tuple(clean_name(p) for p in entry.filename.rstrip("/").split("/"))
                    if len(parts) > MAX_DEPTH:
                        raise CloudError(400, "That folder is nested too deeply.", "too_deep")
                    plan.append((entry, parts))
                top = self.make_folder(user_id, parent_id, name, exist_ok=True)
                folders = {(): top}

                def folder(parts: tuple[str, ...]) -> str:
                    if parts not in folders:
                        folders[parts] = self.make_folder(user_id, folder(parts[:-1]), parts[-1], exist_ok=True)
                    return folders[parts]

                for number, (entry, parts) in enumerate(plan):
                    if number % COUNT_EVERY == COUNT_EVERY - 1:
                        self.check_quota(drive_id, left)  # other uploads may have filled the drive in the meantime
                    if progress:
                        progress(number, len(plan))
                    if entry.is_dir():
                        folder(parts)
                        continue
                    tmp = self.incoming / f"{new_id()}.tmp"
                    try:
                        # Reading to the end also checks the CRC of each file.
                        digest = hashlib.sha256()
                        with z.open(entry) as source, tmp.open("wb") as out:
                            while piece := source.read(1 << 20):
                                digest.update(piece)
                                out.write(piece)
                        try:
                            modified = time.mktime((*entry.date_time, 0, 0, -1))
                        except (ValueError, OverflowError):
                            modified = None
                        self.add_content(
                            user_id, tmp, parent_id=folder(parts[:-1]), name=parts[-1], modified=modified,
                            sha=digest.hexdigest(), count_quota=False,
                        )  # fmt: skip
                        left -= entry.file_size
                    finally:
                        tmp.unlink(missing_ok=True)
                return top
        except (zipfile.BadZipFile, zlib.error, NotImplementedError, EOFError, UnicodeError) as e:
            raise CloudError(400, "That ZIP file is damaged.", "bad_zip") from e

    # ---- search -------------------------------------------------------------

    def _index(self, node_id: str, name: str, sha: str) -> None:
        text = self.extract_text(name, self.blob(sha))
        c = self.db.conn
        self._forget_text(node_id)
        if text:
            row = c.execute("INSERT INTO search_index(node_id, body) VALUES (?,?)", (node_id, text)).lastrowid
            c.execute("INSERT INTO search_rows VALUES (?,?)", (node_id, row))

    def _forget_text(self, node_id: str) -> None:
        self.db.conn.execute("DELETE FROM search_index WHERE rowid=(SELECT row FROM search_rows WHERE node_id=?)", (node_id,))
        self.db.conn.execute("DELETE FROM search_rows WHERE node_id=?", (node_id,))

    def extract_text(self, name: str, path: Path) -> str:
        """The words in a text or Office file, for search."""
        ext = name.rsplit(".", 1)[-1].lower()
        try:
            if ext in TEXT_EXT:
                with path.open("rb") as f:
                    return f.read(INDEX_LIMIT).decode("utf-8", "ignore")
            wanted = {
                "docx": r"word/document\.xml", "xlsx": r"xl/sharedStrings\.xml",
                "pptx": r"ppt/slides/slide\d+\.xml", "odt": r"content\.xml", "ods": r"content\.xml",
                "odp": r"content\.xml",
            }.get(ext)  # fmt: skip
            if wanted:
                out, left = [], INDEX_LIMIT * 5
                with zipfile.ZipFile(path) as z:
                    for info in z.infolist():
                        if left > 0 and re.fullmatch(wanted, info.filename):
                            with z.open(info) as f:
                                raw = f.read(left)
                            left -= len(raw)
                            out.append(re.sub(r"<[^>]*>", " ", raw.decode("utf-8", "ignore")))
                return " ".join(out)[:INDEX_LIMIT]
        except (OSError, zipfile.BadZipFile, NotImplementedError, RuntimeError, ValueError, EOFError):
            pass
        return ""

    def search(self, user_id: str, query: str, limit: int = 200) -> list[sqlite3.Row]:
        """Files and folders whose name or text matches, that the user can open."""
        words = re.findall(r"\w+", query)
        like = "%" + re.sub(r"([\\%_])", r"\\\1", name_key(query.strip())) + "%"
        rows = self.db.all(
            """SELECT * FROM nodes WHERE name_key LIKE ? ESCAPE '\\' AND parent_id IS NOT NULL
               ORDER BY modified_at DESC LIMIT 5000""",
            like,
        )
        if words:
            match = " ".join(f'"{w}"*' for w in words)
            rows += self.db.all(
                """SELECT n.* FROM search_index s JOIN nodes n ON n.id=s.node_id
                   WHERE search_index MATCH ? ORDER BY rank LIMIT 5000""",
                match,
            )
        out, seen = [], set()
        for row in rows:
            if row["id"] in seen:
                continue
            seen.add(row["id"])
            role, trashed = self.access(user_id, row["id"])
            if role and not trashed:
                out.append(row)
                if len(out) >= limit:
                    break
        return out

    # ---- downloads ----------------------------------------------------------

    def zip_plan(self, node_ids: list[str]) -> ZipPlan:
        """What goes into a ZIP of files and folders."""
        entries, used = [], set()
        for top in node_ids:
            paths: dict[str, str] = {}
            for item in self.tree(top):
                if item["id"] == top:
                    name, n = item["name"], 0
                    while name_key(name) in used:
                        n += 1
                        stem, ext = split_ext(item["name"])
                        name = f"{stem} ({n}){ext}"
                    used.add(name_key(name))
                else:
                    name = f"{paths[item['parent_id']]}/{item['name']}"
                paths[item["id"]] = name
                stamp = time.localtime(min(max(item["modified_at"], 315619200), 4354732800))[:6]
                if item["kind"] == "folder":
                    entries.append((name + "/", stamp, None, 0))
                else:
                    entries.append((name, stamp, item["sha256"], item["size"]))
        return ZipPlan(self, entries)


class ZipPlan:
    """A ZIP that is made while it downloads.

    Files are stored without compressing them. So the size is known before it starts, and the
    same bytes can be made again to continue a download that was paused or interrupted.
    """

    def __init__(self, files: Files, entries: list[tuple]):
        self.files, self.entries = files, entries
        self.etag = hashlib.sha256(repr(entries).encode()).hexdigest()
        self.size = self._size()

    @staticmethod
    def _large(size: int) -> bool:
        return size > zipfile.ZIP64_LIMIT

    def _size(self) -> int:
        """Follows what Python's zipfile writes to a stream that can't go back."""
        here = directory = 0
        for name, _, _, size in self.entries:
            length, large = len(name.encode()), self._large(size)
            fields = 2 * large + self._large(here)
            directory += 46 + length + (4 + 8 * fields if fields else 0)
            here += 30 + length + (20 if large else 0) + size + (24 if large else 16)
        end = 22
        if len(self.entries) > zipfile.ZIP_FILECOUNT_LIMIT or self._large(here) or self._large(directory):
            end += 56 + 20
        return here + directory + end

    def stream(self, start: int = 0) -> Iterator[bytes]:
        for piece in self._pieces():
            if start >= len(piece):
                start -= len(piece)
                continue
            yield piece[start:]
            start = 0

    def _pieces(self) -> Iterator[bytes]:
        sink = _Sink()
        with zipfile.ZipFile(sink, "w", zipfile.ZIP_STORED) as z:
            for name, stamp, sha, size in self.entries:
                info = zipfile.ZipInfo(name, stamp)
                if sha is None:
                    z.writestr(info, b"")
                    continue
                # A file that was deleted in the meantime stops the download. Leaving it out would go unnoticed.
                with self.files.blob(sha).open("rb") as source, z.open(info, "w", force_zip64=self._large(size)) as out:
                    while chunk := source.read(1 << 18):
                        out.write(chunk)
                        if sink.size >= 1 << 18:  # thousands of tiny pieces would be slow to send
                            yield sink.take()
        yield sink.take()


class _Sink(io.RawIOBase):
    """A write-only target that hands over what was written so far."""

    def __init__(self):
        self.parts: list[bytes] = []
        self.size = 0

    def writable(self) -> bool:
        return True

    def write(self, data) -> int:
        self.parts.append(bytes(data))
        self.size += len(data)
        return len(data)

    def take(self) -> bytes:
        data = b"".join(self.parts)
        self.parts.clear()
        self.size = 0
        return data
