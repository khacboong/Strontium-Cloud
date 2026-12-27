"""Keeps a folder on this computer and a folder in the cloud the same.

Every round compares three things: the local files, the cloud, and what both
looked like after the last round. That shows which side changed. Nothing is
ever overwritten or deleted for good: the cloud has versions and a trash, and
local files go to a trash folder inside the synced folder.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import threading
import time
import unicodedata
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

from .api import ApiError, CloudClient, Offline, file_sha256, safe_name

HIDDEN = ".strontium-"
TRASH = ".strontium-trash"
TMP = ".strontium-tmp"
MARKER = ".strontium-sync"
IGNORED = {".ds_store", "thumbs.db", "desktop.ini"}
RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
SETTLE = 1.0  # a file changed this recently may still be being written


class SyncStopped(Exception):
    """Sync needs the person before it can go on."""

    def __init__(self, message: str, code: str):
        super().__init__(message)
        self.code = code


@dataclass
class Local:
    rel: str
    folder: bool
    size: int = 0
    mtime: int = 0


@dataclass
class Known:
    """What an item looked like when both sides were last the same."""

    rel: str
    folder: bool
    id: str
    sha: str = ""
    size: int = 0
    mtime: int = 0


def key_of(rel: str) -> str:
    return unicodedata.normalize("NFC", rel.casefold())


def ignored(name: str) -> bool:
    low = name.lower()
    return low.startswith((HIDDEN, "~$", ".~lock.")) or low in IGNORED or low.endswith((".part", ".tmp", ".crdownload"))


def usable_name(name: str) -> bool:
    """Never let a name from the server point outside the folder."""
    if name in ("", ".", "..") or "/" in name or "\\" in name or "\0" in name:
        return False
    return os.name != "nt" or (name.split(".")[0].lower() not in RESERVED and ":" not in name and name[-1] not in " .")


class SyncFolder:
    def __init__(self, client: CloudClient, local: Path, remote_id: str, state_file: Path):
        self.client, self.local, self.remote_id, self.state_file = client, local, remote_id, state_file
        self.known: dict[str, Known] = {}
        self.problems: list[str] = []
        self.report: Callable[[str], None] = lambda text: None
        self.stop = threading.Event()
        if state_file.exists():
            saved = json.loads(state_file.read_text("utf-8"))
            if saved["remote_id"] == remote_id and saved["local"] == str(local):
                self.known = {k: Known(**v) for k, v in saved["known"].items()}

    def save(self) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(".new")
        data = {"remote_id": self.remote_id, "local": str(self.local), "known": {k: asdict(v) for k, v in self.known.items()}}
        tmp.write_text(json.dumps(data), "utf-8")
        os.replace(tmp, self.state_file)

    # ---- looking at both sides ------------------------------------------------

    def _scan_local(self) -> dict[str, Local]:
        out: dict[str, Local] = {}

        def walk(folder: Path, prefix: str) -> None:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if ignored(entry.name) or entry.is_symlink():
                        continue
                    rel = prefix + entry.name
                    if safe_name(entry.name) != entry.name:
                        self.problems.append(f"{rel}: the cloud can't store this name. Rename it to sync it.")
                        continue
                    if key_of(rel) in out:
                        self.problems.append(f"{rel}: another item here has the same name in different case.")
                        continue
                    if entry.is_dir():
                        out[key_of(rel)] = Local(rel, True)
                        walk(folder / entry.name, rel + "/")
                    elif entry.is_file():
                        stat = entry.stat()
                        out[key_of(rel)] = Local(rel, False, stat.st_size, stat.st_mtime_ns)

        walk(self.local, "")
        return out

    def _scan_remote(self) -> dict[str, dict]:
        out: dict[str, dict] = {}
        paths = {self.remote_id: ""}
        for node in self.client.get(f"/nodes/{self.remote_id}/tree"):
            if node["id"] == self.remote_id:
                continue
            parent = paths.get(node["parent_id"])
            if parent is None:
                continue  # inside something that was skipped
            if not usable_name(node["name"]):
                self.problems.append(f"{node['name']}: this computer can't store that name.")
                continue
            if ignored(node["name"]):
                continue
            node["rel"] = parent + node["name"]
            if node["kind"] == "folder":
                paths[node["id"]] = node["rel"] + "/"
            out[key_of(node["rel"])] = node
        return out

    def _hash(self, item: Local) -> str | None:
        """The file's SHA-256, or None while someone is still writing it."""
        path = self.local / item.rel
        try:
            before = path.stat()
            if abs(time.time() - before.st_mtime) < SETTLE:
                time.sleep(SETTLE)
                before = path.stat()
            sha = file_sha256(path)
            after = path.stat()
        except OSError:
            return None
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            return None
        item.size, item.mtime = after.st_size, after.st_mtime_ns
        return sha

    # ---- one round ------------------------------------------------------------

    def run_once(self, allow_many_deletes: bool = False) -> int:
        """Bring both sides together. Returns how many things were done."""
        self.problems = []
        if not self.local.is_dir():
            raise SyncStopped(f"The folder {self.local} is missing. Is its disk connected?", "missing")
        marker = self.local / MARKER
        if self.known and not marker.exists():
            # An empty mount point would look as if everything had been deleted.
            raise SyncStopped(f"{self.local} doesn't look like the folder that was synced before.", "missing")
        marker.write_text("Strontium Cloud syncs this folder. Leave this file here.\n")
        self._remote = self._scan_remote()
        self._locals = self._scan_local()
        self._done = 0
        self._sha: dict[str, str | None] = {}
        try:
            self._folders_down()
            self._check_deletes(allow_many_deletes)
            self._removed_folders()
            self._moved_files()
            self._removed_folders()  # folders that the moves left empty
            for key in sorted(set(self._locals) | set(self._remote) | set(self.known)):
                if self.stop.is_set():
                    break
                self._one_file(key)
            self._forget_gone()
        finally:
            self.save()
            shutil.rmtree(self.local / TMP, ignore_errors=True)
        self._empty_old_trash()
        return self._done

    def _changed_locally(self, key: str) -> bool:
        item, known = self._locals[key], self.known.get(key)
        if known is None or known.folder != item.folder:
            return True
        if item.folder or (item.size, item.mtime) == (known.size, known.mtime):
            return False
        sha = self._local_sha(key)
        if sha == known.sha:
            known.size, known.mtime = item.size, item.mtime
        return sha != known.sha

    def _local_sha(self, key: str) -> str | None:
        if key not in self._sha:
            item, known = self._locals[key], self.known.get(key)
            if known and not known.folder and (item.size, item.mtime) == (known.size, known.mtime):
                self._sha[key] = known.sha
            else:
                self._sha[key] = self._hash(item)
        return self._sha[key]

    def _remember(self, key: str, node: dict) -> None:
        item = self._locals[key]
        self.known[key] = Known(item.rel, item.folder, node["id"], node.get("sha256") or "", item.size, item.mtime)

    def _folders_down(self) -> None:
        """Make new folders on the side that lacks them, parents first."""
        for key in sorted(set(self._locals) | set(self._remote), key=lambda k: (k.count("/"), k)):
            item, node = self._locals.get(key), self._remote.get(key)
            if item and node:
                if item.folder and node["kind"] == "folder":
                    self._remember(key, node)
                elif item.folder != (node["kind"] == "folder"):
                    self.problems.append(f"{item.rel}: a file here and a folder in the cloud have the same name.")
            elif item and item.folder and key not in self.known:
                self._make_remote_folder(key, item.rel)
            elif node and node["kind"] == "folder" and key not in self.known:
                self._make_local_folder(key, node)

    def _make_remote_folder(self, key: str, rel: str) -> None:
        parent = self._remote_parent(rel)
        if parent is None:
            return
        node = self._try(rel, lambda: self.client.post("/folders", parent_id=parent, name=rel.rsplit("/", 1)[-1], exist_ok=True))
        if node:
            node["rel"] = rel
            self._remote[key] = node
            self._remember(key, node)
            self._done += 1

    def _make_local_folder(self, key: str, node: dict) -> None:
        (self.local / node["rel"]).mkdir(parents=True, exist_ok=True)
        self._locals[key] = Local(node["rel"], True)
        self._remember(key, node)
        self._done += 1

    def _remote_parent(self, rel: str) -> str | None:
        if "/" not in rel:
            return self.remote_id
        key = key_of(rel.rsplit("/", 1)[0])
        if key not in self._remote:
            self._make_remote_folder(key, rel.rsplit("/", 1)[0])
        node = self._remote.get(key)
        return node["id"] if node and node["kind"] == "folder" else None

    def _check_deletes(self, allowed: bool) -> None:
        files = [k for k, v in self.known.items() if not v.folder]
        gone_here = sum(1 for k in files if k not in self._locals and k in self._remote)
        gone_there = sum(1 for k in files if k not in self._remote and k in self._locals)
        worst = max(gone_here, gone_there)
        if not allowed and worst > 25 and worst > len(files) / 3:
            where = "on this computer" if gone_here >= gone_there else "in the cloud"
            raise SyncStopped(f"{worst} files were deleted {where}. Sync is waiting until you confirm that.", "many_deletes")

    def _removed_folders(self) -> None:
        """A whole folder that went away on one side goes away in one step on the other."""
        for key in sorted((k for k, v in self.known.items() if v.folder), key=lambda k: k.count("/")):
            if key not in self.known:
                continue
            inside = key + "/"
            if key not in self._locals and key in self._remote:
                below = [k for k in self._remote if k.startswith(inside)]
                if all(k in self.known and self._remote[k].get("sha256") in (None, self.known[k].sha) for k in below):
                    # Files that were moved elsewhere keep their history, so they are handled one by one.
                    if self._any_moved(below):
                        continue
                    node = self._remote[key]
                    if self._try(node["rel"], lambda n=node: self.client.delete(f"/nodes/{n['id']}")):
                        self._drop(key, below, self._remote)
            elif key in self._locals and key not in self._remote:
                below = [k for k in self._locals if k.startswith(inside)]
                if not any(self._changed_locally(k) for k in below):
                    self._to_trash(self._locals[key].rel)
                    self._drop(key, below, self._locals)
                else:
                    del self.known[key]
                    self._make_remote_folder(key, self._locals[key].rel)
            elif key not in self._locals:
                del self.known[key]

    def _drop(self, key: str, below: list[str], side: dict) -> None:
        for k in [key, *below]:
            side.pop(k, None)
            self.known.pop(k, None)
        self._done += 1

    def _any_moved(self, keys: list[str]) -> bool:
        gone = {self.known[k].sha for k in keys if self.known[k].sha}
        return any(self._local_sha(k) in gone for k, v in self._locals.items() if not v.folder and k not in self.known)

    def _moved_files(self) -> None:
        """A file that vanished and one that appeared with the same contents are a move."""
        gone: dict[str, str] = {}
        for key, known in self.known.items():
            node = self._remote.get(key)
            if not known.folder and known.size and key not in self._locals and node and node.get("sha256") == known.sha:
                gone[known.sha] = key
        if not gone:
            return
        for key, item in list(self._locals.items()):
            if item.folder or key in self.known or key in self._remote:
                continue
            old = gone.get(self._local_sha(key) or "")
            if old is None:
                continue
            parent = self._remote_parent(item.rel)
            if parent is None:
                continue
            node = self._remote[old]
            name = item.rel.rsplit("/", 1)[-1]
            moved = self._try(item.rel, lambda n=node, p=parent, m=name: self.client.patch(f"/nodes/{n['id']}", parent_id=p, name=m))
            if moved:
                del gone[self.known[old].sha], self.known[old], self._remote[old]
                moved["rel"] = item.rel
                self._remote[key] = moved
                self._remember(key, moved)
                self._done += 1

    def _one_file(self, key: str) -> None:
        item, node, known = self._locals.get(key), self._remote.get(key), self.known.get(key)
        if (item and item.folder) or (node and node["kind"] == "folder") or (known and known.folder):
            return
        if item and node:
            local_new = self._changed_locally(key)
            remote_new = known is None or node["sha256"] != known.sha
            if not local_new and not remote_new:
                return
            if local_new and self._local_sha(key) is None:
                return  # still being written, next round
            if self._local_sha(key) == node["sha256"]:
                self._remember(key, node)
            elif not remote_new:
                self._upload(key, node)
            elif not local_new:
                self._download(key, node)
            else:
                self._conflict(key, node)
        elif item:
            if known and not self._changed_locally(key):
                self._to_trash(item.rel)
                self._drop(key, [], self._locals)
            else:
                self._upload(key, None)
        elif node:
            if known and node["sha256"] == known.sha:
                if self._try(node["rel"], lambda: self.client.delete(f"/nodes/{node['id']}")):
                    self._drop(key, [], self._remote)
            else:
                self._download(key, node)

    def _upload(self, key: str, node: dict | None) -> None:
        item = self._locals[key]
        if self._local_sha(key) is None:
            return
        self.report(f"Uploading {item.rel}")
        path = self.local / item.rel
        if node:
            result = self._try(item.rel, lambda: self.client.upload(path, node_id=node["id"], if_version=node["version"], cancel=self.stop))
        else:
            parent = self._remote_parent(item.rel)
            if parent is None:
                return
            result = self._try(item.rel, lambda: self.client.upload(path, parent_id=parent, on_conflict="fail", cancel=self.stop))
        if result:
            self._remote[key] = {**result, "rel": item.rel}
            # If the file changed during the upload, the next round sees a different size or time.
            self._remember(key, result)
            self._done += 1

    def _download(self, key: str, node: dict) -> None:
        self.report(f"Downloading {node['rel']}")
        target = self.local / node["rel"]
        old = self._locals.get(key)
        if old:
            target = self.local / old.rel
        tmp = self.local / TMP
        tmp.mkdir(exist_ok=True)
        fresh = tmp / node["id"]

        def fetch() -> bool:
            self.client.download(f"/nodes/{node['id']}/content", fresh, sha256=node["sha256"], cancel=self.stop)
            os.utime(fresh, (time.time(), node["modified_at"]))
            if old:
                stat = target.stat()
                if (stat.st_size, stat.st_mtime_ns) != (old.size, old.mtime):
                    return False  # edited during the download, so the next round treats it as a conflict
                self._to_trash(old.rel)
            elif target.exists():
                return False
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(fresh, target)
            return True

        if self._try(node["rel"], fetch):
            stat = target.stat()
            self._locals[key] = Local(old.rel if old else node["rel"], False, stat.st_size, stat.st_mtime_ns)
            self._sha.pop(key, None)
            self._remember(key, node)
            self._done += 1

    def _conflict(self, key: str, node: dict) -> None:
        """Both sides changed. Keep both: the local one gets a new name."""
        item = self._locals[key]
        folder, _, name = item.rel.rpartition("/")
        stem, dot, ext = name.rpartition(".")
        stem, ext = (stem, dot + ext) if stem else (name, "")
        label = f"{stem} (conflict from {safe_name(socket.gethostname())} {time.strftime('%Y-%m-%d %H%M%S')}){ext}"
        rel = f"{folder}/{label}" if folder else label
        os.rename(self.local / item.rel, self.local / rel)
        new_key = key_of(rel)
        self._locals[new_key] = Local(rel, False, item.size, item.mtime)
        self._sha[new_key] = self._sha.pop(key)
        del self._locals[key]
        self.known.pop(key, None)
        self.problems.append(f"{item.rel} was changed in two places. Both versions were kept.")
        self._upload(new_key, None)
        self._download(key, node)

    def _forget_gone(self) -> None:
        for key in [k for k in self.known if k not in self._locals and k not in self._remote]:
            del self.known[key]

    def _try(self, rel: str, action):
        """One file that can't be synced shouldn't stop the others."""
        try:
            result = action()
            return True if result is None else result
        except Offline:
            raise
        except ApiError as e:
            if e.status == 401:
                raise
            self.problems.append(f"{rel}: {e.message}")
        except OSError as e:
            self.problems.append(f"{rel}: {e.strerror or e}")
        return None

    def _to_trash(self, rel: str) -> None:
        day = self.local / TRASH / time.strftime("%Y-%m-%d")
        target, n = day / rel, 0
        while target.exists():
            n += 1
            target = day / f"{rel}.{n}"
        target.parent.mkdir(parents=True, exist_ok=True)
        os.rename(self.local / rel, target)

    def _empty_old_trash(self) -> None:
        trash = self.local / TRASH
        limit = time.strftime("%Y-%m-%d", time.localtime(time.time() - 30 * 86400))
        if trash.is_dir():
            for day in trash.iterdir():
                if len(day.name) == 10 and day.name < limit:
                    shutil.rmtree(day, ignore_errors=True)


class SyncRunner(threading.Thread):
    """Runs rounds in the background, whenever something changes on either side."""

    def __init__(self, folder: SyncFolder, on_status: Callable[[str, str, list[str]], None], poll: float = 10):
        super().__init__(daemon=True, name="sync")
        self.folder, self.on_status, self.poll = folder, on_status, poll
        self.wake = threading.Event()
        self.allow_deletes = False
        folder.report = lambda text: on_status("busy", text, [])

    def stop(self) -> None:
        self.folder.stop.set()
        self.wake.set()

    def confirm_deletes(self) -> None:
        self.allow_deletes = True
        self.wake.set()

    def run(self) -> None:
        observer = self._watch()
        revision, dirty = None, True
        try:
            while not self.folder.stop.is_set():
                try:
                    current = self.folder.client.get("/revision")["revision"]
                    if dirty or current != revision:
                        self.wake.clear()
                        self.on_status("busy", "Checking for changes", [])
                        self.folder.run_once(self.allow_deletes)
                        self.allow_deletes = False
                        # Our own uploads changed the number too. Seeing it once more costs one quick check.
                        revision = current
                        self.on_status("ok", "Up to date", self.folder.problems)
                    dirty = False
                except SyncStopped as e:
                    self.on_status(e.code, str(e), [])
                    dirty = True
                except Offline as e:
                    self.on_status("offline", e.message, [])
                    dirty = True
                except Exception as e:
                    if self.folder.stop.is_set():
                        break
                    self.on_status("error", str(e) or type(e).__name__, [])
                    dirty = True
                if self.wake.wait(self.poll):
                    self.wake.clear()
                    dirty = True
                    self.folder.stop.wait(1)  # let a burst of changes finish
        finally:
            if observer:
                observer.stop()

    def _watch(self):
        try:
            from watchdog.events import FileSystemEventHandler
            from watchdog.observers import Observer
        except ImportError:
            return None
        runner = self

        class Handler(FileSystemEventHandler):
            def on_any_event(self, event) -> None:
                if event.event_type in ("created", "modified", "moved", "deleted") and HIDDEN not in str(event.src_path):
                    runner.wake.set()

        try:
            observer = Observer()
            observer.schedule(Handler(), str(self.folder.local), recursive=True)
            observer.start()
            return observer
        except OSError:
            return None  # polling still finds the changes
