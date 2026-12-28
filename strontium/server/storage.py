"""Where the server keeps its files and database, and moving all of it to another folder or disk.

Files are copied while the server runs, because a stored file never changes. Then the server stops for a
moment, the last new files and the database follow, and it starts again in the new folder. The old folder
is only read. Until the last step has worked, the server keeps using it.
"""

from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path

from strontium.common import home_folder, inside_project, is_inside_project

from .files import CloudError

log = logging.getLogger("strontium")
DATABASE = "strontium.db"
MARK = "unfinished-move.txt"  # is in the new folder until everything has arrived
FOLDER_NAME = "Strontium Cloud"
OURS = ("blobs", "incoming", "thumbs", "apps", DATABASE, f"{DATABASE}-wal", f"{DATABASE}-shm", "server.crt", "server.key")
SPARE = 500_000_000


def pointer() -> Path:
    return home_folder() / "storage.json"


def read_pointer() -> dict:
    try:
        saved = json.loads(pointer().read_text("utf-8"))
        return {"data": str(saved["data"]), "old": [str(p) for p in saved.get("old", [])]}
    except FileNotFoundError:
        return {"data": "", "old": []}
    except (OSError, ValueError, KeyError, TypeError) as e:
        # Starting an empty cloud instead would look as if everything was gone.
        raise SystemExit(f"Can't read {pointer()}, which says where your files are stored: {e}") from e


def write_pointer(data: Path, old: list[str]) -> None:
    path = pointer()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".new")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump({"data": str(data), "old": old}, f, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def find_data(chosen: Path | None) -> tuple[Path, bool]:
    """The folder to use, and whether it was given for this start only."""
    if chosen or os.environ.get("STRONTIUM_DATA"):
        return Path(chosen or os.environ["STRONTIUM_DATA"]).expanduser().resolve(), True
    saved = read_pointer()["data"]
    if not saved:
        return (home_folder() / "server").resolve(), False
    data = Path(saved)
    if not (data / DATABASE).is_file():
        raise SystemExit(
            f"Your files are stored in {data}, but that folder isn't there. Connect the disk and start again. "
            "If the disk has another name now, start the server once with --use-data and the new folder."
        )
    return data, False


def use_data(folder: Path) -> Path:
    folder = folder.expanduser().resolve()
    if not (folder / DATABASE).is_file() or (folder / MARK).exists():
        raise SystemExit(f"There is no complete Strontium Cloud in {folder}.")
    write_pointer(folder, [p for p in read_pointer()["old"] if Path(p) != folder])
    return folder


def sha256_of(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest() if hasattr(hashlib, "file_digest") else _digest(f)


def _digest(f) -> str:
    digest = hashlib.sha256()
    while chunk := f.read(1 << 20):
        digest.update(chunk)
    return digest.hexdigest()


def folder_size(folder: Path) -> int:
    total = 0
    for name in OURS:
        path = folder / name
        for p in path.rglob("*") if path.is_dir() else [path]:
            try:
                total += p.stat().st_size if p.is_file() else 0
            except OSError:
                pass  # deleted just now
    return total


def in_words(error: Exception) -> str:
    code = getattr(error, "errno", None)
    if code in (errno.ENOSPC, errno.EDQUOT if hasattr(errno, "EDQUOT") else -1):
        return "The new disk is full."
    if isinstance(error, PermissionError):
        return "The server isn't allowed to write in that folder. Allow it in the system's privacy settings, or choose another one."
    if code in (errno.EROFS,):
        return "That disk can only be read."
    if isinstance(error, (CloudError, OSError, sqlite3.Error)):
        return str(error)
    return f"Something went wrong: {error}"


def bad(text: str) -> CloudError:
    return CloudError(400, text, "bad_folder")


class Mover:
    """Lives as long as the program, while the server inside it restarts."""

    def __init__(self, data: Path, fixed: bool):
        self.data, self.fixed = data, fixed
        self.target: Path | None = None
        self.state = "idle"  # idle | copying | finishing | done | error
        self.message = ""
        self.done = self.total = 0
        self.stopping = threading.Event()
        self.copied: set[str] = set()
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None
        self.size: int | None = None

    # ---- checking the new place ------------------------------------------------

    def check(self, chosen: str) -> dict:
        """Where it would go, and whether it fits. Nothing is written yet."""
        folder = Path(chosen.strip()).expanduser()
        if self.fixed:
            raise bad("This server was started with --data, so change the folder there.")
        if not chosen.strip() or not folder.is_absolute():
            raise bad("Enter the whole path of the folder.")
        folder = folder.resolve()
        if not folder.is_dir():
            raise bad("That folder doesn't exist on the server's computer. Is the disk connected?")
        try:
            target = folder
            if self._in_use(folder):
                target = folder / FOLDER_NAME
                if target.exists() and (not target.is_dir() or self._in_use(target)):
                    raise bad(f"{target} already has files in it. Choose another folder.")
            if target == self.data or self.data in target.parents:
                raise bad("That is inside the folder that is used now. Choose another one.")
            self.size = size = folder_size(self.data)
            there = folder_size(target) if target.exists() else 0
            free = shutil.disk_usage(folder).free
        except OSError as e:
            raise bad(in_words(e)) from e
        need = max(0, size - there) + SPARE
        if free < need:
            raise bad(f"There isn't enough room: {need / 1e9:.1f} GB is needed and {free / 1e9:.1f} GB is free.")
        return {"target": str(target), "size": size, "free": free}

    @staticmethod
    def _in_use(folder: Path) -> bool:
        """An unfinished move may go on where it stopped."""
        names = {p.name for p in folder.iterdir()} - {".DS_Store", "desktop.ini", "Thumbs.db"}
        return bool(names) and MARK not in names

    # ---- moving --------------------------------------------------------------------

    def begin(self, chosen: str, ready: Callable[[], None]) -> dict:
        """Copy in the background. ready is called when the server has to stop for the last part."""
        with self.lock:
            if self.state in ("copying", "finishing"):
                raise CloudError(409, "The files are already being moved.", "busy")
            plan = self.check(chosen)
            self._prepare(Path(plan["target"]), plan["size"])
        self.thread = threading.Thread(target=self._copy_files, args=(ready,), daemon=True, name="move")
        self.thread.start()
        return plan

    def _prepare(self, target: Path, size: int) -> None:
        try:
            target.mkdir(exist_ok=True)
            (target / MARK).write_text(f"Strontium Cloud is moving here from {self.data}\n", "utf-8")
            if os.name == "posix":
                target.chmod(0o700)
        except OSError as e:
            raise bad(in_words(e)) from e
        self.target, self.state, self.message, self.done, self.total = target, "copying", "", 0, size
        self.copied.clear()
        self.stopping.clear()

    def _copy_files(self, ready: Callable[[], None]) -> None:
        try:
            self._copy_blobs()
        except InterruptedError:
            self._fail("The move was stopped. Your files are still in the old folder.")
        except Exception as e:
            log.warning("Moving the files failed: %s", e)
            self._fail(in_words(e))
        else:
            self.state = "finishing"
            ready()

    def _fail(self, text: str) -> None:
        self.state, self.message = "error", text

    def cancel(self) -> None:
        self.stopping.set()

    def finish(self) -> bool:
        """The last part, while the server is stopped. True if the new folder is in use from now on."""
        old, new = self.data, self.target
        try:
            self._copy_blobs()
            wanted = {str(p.relative_to(old)) for p in (old / "blobs").glob("*/*")}
            for p in (new / "blobs").glob("*/*"):
                if str(p.relative_to(new)) not in wanted:
                    p.unlink()  # deleted in the cloud while it was copied
            shutil.rmtree(new / "incoming", ignore_errors=True)
            for source in [*(old / "incoming").rglob("*"), *(old / "apps").glob("*"), old / "server.crt", old / "server.key"]:
                if source.is_file():
                    self._copy(source, new / source.relative_to(old))
            self._copy_database(old / DATABASE, new / DATABASE)
            (new / MARK).unlink()
            left = [p for p in read_pointer()["old"] if Path(p) != new]
            write_pointer(new, [*left, str(old)])
        except Exception as e:
            log.warning("Moving the files failed: %s", e)
            self._fail(in_words(e))
            return False
        self.data, self.state, self.message, self.size = new, "done", "", None
        log.info("Everything was copied to %s and checked. The old copy is still in %s", new, old)
        return True

    def _copy_blobs(self) -> None:
        for source in sorted((self.data / "blobs").glob("*/*")):
            if self.stopping.is_set():
                raise InterruptedError
            if source.name in self.copied:
                continue
            try:
                self._copy(source, self.target / source.relative_to(self.data))
            except FileNotFoundError:
                if source.exists():
                    raise
                continue  # deleted in the cloud just now
            self.copied.add(source.name)

    def _copy(self, source: Path, target: Path) -> None:
        """Copy one file and read it back. A copy from an earlier try is used if it is complete."""
        size = source.stat().st_size
        if target.is_file() and target.stat().st_size == size and sha256_of(target) == sha256_of(source):
            self.done += size
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(target.name + ".part")
        digest = hashlib.sha256()
        with source.open("rb") as f, part.open("wb") as out:
            if os.name == "posix":
                os.chmod(part, 0o600)
            while chunk := f.read(1 << 20):
                if self.stopping.is_set():
                    raise InterruptedError
                out.write(chunk)
                digest.update(chunk)
                self.done += len(chunk)
            out.flush()
            os.fsync(out.fileno())
        if sha256_of(part) != digest.hexdigest():
            raise OSError(f"The new disk didn't store {source.name} correctly.")
        os.replace(part, target)

    @staticmethod
    def _copy_database(source: Path, target: Path) -> None:
        part = target.with_name(target.name + ".part")
        part.unlink(missing_ok=True)
        lock, old, new = (sqlite3.connect(p, timeout=60, isolation_level=None) for p in (source, source, part))
        try:
            lock.execute("BEGIN IMMEDIATE")  # waits for a change that is still being written
            old.backup(new)
            if new.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise OSError("The copy of the database isn't correct.")
            count = "SELECT (SELECT COUNT(*) FROM users), (SELECT COUNT(*) FROM nodes), (SELECT COUNT(*) FROM versions)"
            if old.execute(count).fetchone() != new.execute(count).fetchone():
                raise OSError("The copy of the database isn't complete.")
        finally:
            for conn in (new, old, lock):
                conn.close()
        with part.open("rb+") as f:
            os.fsync(f.fileno())
        if os.name == "posix":
            part.chmod(0o600)
        for tail in ("-wal", "-shm"):
            Path(f"{part}{tail}").unlink(missing_ok=True)
            Path(f"{target}{tail}").unlink(missing_ok=True)
        os.replace(part, target)

    # ---- the old copy -----------------------------------------------------------------

    def old_copies(self) -> list[dict]:
        if self.fixed:
            return []
        found = [Path(p) for p in read_pointer()["old"]]
        return [{"path": str(p), "size": folder_size(p)} for p in found if p != self.data and any((p / name).exists() for name in OURS)]

    def delete_old(self, folder: str) -> None:
        """Only what the server itself made. Anything else in that folder stays."""
        saved = read_pointer()
        path = Path(folder)
        if self.fixed or folder not in saved["old"] or path == self.data or Path(saved["data"]) != self.data:
            raise bad("That isn't an old copy.")
        if self.state in ("copying", "finishing"):
            raise CloudError(409, "Wait until the files have been moved.", "busy")
        try:
            # The database goes first, so that a half deleted copy is never taken for a cloud.
            for name in sorted(OURS, key=lambda n: n != DATABASE):
                item = path / name
                shutil.rmtree(item) if item.is_dir() and not item.is_symlink() else item.unlink(missing_ok=True)
            if path.is_dir() and not any(path.iterdir()):
                path.rmdir()
        except OSError as e:
            raise CloudError(500, f"The old copy couldn't be deleted completely. {in_words(e)}", "delete_failed") from e
        write_pointer(self.data, [p for p in saved["old"] if p != folder])

    def describe(self) -> dict:
        if self.size is None:
            self.size = folder_size(self.data)
        try:
            free = shutil.disk_usage(self.data).free
        except OSError:
            free = 0
        return {
            "path": str(self.data), "size": self.size, "free": free, "fixed": self.fixed, "old": self.old_copies(),
            "state": self.state, "message": self.message, "target": str(self.target or ""),
            "done": min(self.done, self.total), "total": self.total,
        }  # fmt: skip


def move_home() -> None:
    """Move the server's files and the app's settings into the project folder. Nothing is running now.

    storage.json arrives there last. Until then everything keeps using the old folder, so this can stop at any
    moment and go on at the next start. The key that signs the apps stays in the user's profile.
    """
    if is_inside_project():
        return
    old, new = home_folder(), inside_project()
    new.mkdir(exist_ok=True)
    if os.name == "posix":
        new.chmod(0o700)
    data = find_data(None)[0]
    if (data / DATABASE).is_file() and data.is_relative_to(old.resolve()):
        (new / "server").mkdir(exist_ok=True)
        mover = Mover(data, False)
        try:
            mover.begin(str(new / "server"), lambda: None)
        except CloudError as e:
            raise SystemExit(e.message) from e
        log.info("Moving your cloud to %s. Every file is checked, so this can take a while.", new)
        while mover.thread.is_alive():
            mover.thread.join(5)
            log.info("%d%%", 100 * mover.done / max(1, mover.total))
        if mover.state == "error" or not mover.finish():
            raise SystemExit(f"{mover.message} Nothing was changed, and your files are still in {data}.")
    for folder in (old / "desktop", old / "client"):
        if folder.is_dir():
            shutil.copytree(folder, new / folder.name, ignore=shutil.ignore_patterns("unfinished"), dirs_exist_ok=True)
    saved = read_pointer()
    text = json.dumps(saved, indent=1)
    part = new / "storage.new"
    with part.open("w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(part, new / "storage.json")
    log.info("From now on, everything is in %s", new)
    if saved["old"]:
        log.info("The old copy still takes up room on the other disk. Look around in your cloud, then delete it under Settings > Storage folder.")
