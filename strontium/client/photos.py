"""One-way photo backup: copies new pictures into Photos/<year>/<month> in My files."""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path

from PIL import Image

from .api import ApiError, CloudClient, Offline, file_sha256

MEDIA = set("jpg jpeg png gif webp heic heif avif tif tiff bmp dng cr2 cr3 nef arw mp4 mov m4v avi mkv webm 3gp mts".split())


def taken_at(path: Path) -> time.struct_time:
    """When the camera says the photo was taken, or else the date of the file."""
    if path.suffix.lower() in (".jpg", ".jpeg", ".tif", ".tiff", ".png", ".webp"):
        try:
            with Image.open(path) as image:
                exif = image.getexif()
                stamp = exif.get_ifd(0x8769).get(0x9003) or exif.get(0x0132)
            if stamp:
                return time.strptime(str(stamp)[:19], "%Y:%m:%d %H:%M:%S")
        except (OSError, ValueError, SyntaxError, KeyError, Image.DecompressionBombError):
            pass
    return time.localtime(max(0, path.stat().st_mtime))


class PhotoBackup(threading.Thread):
    def __init__(self, client: CloudClient, root_id: str, folders: list[Path], state_file: Path,
                 on_status: Callable[[str, str], None], every: float = 300):  # fmt: skip
        super().__init__(daemon=True, name="photos")
        self.client, self.root_id, self.folders, self.state_file = client, root_id, folders, state_file
        self.on_status, self.every = on_status, every
        self.stopping = threading.Event()
        self.seen: dict[str, list] = json.loads(state_file.read_text("utf-8")) if state_file.exists() else {}
        self._cloud_folders: dict[str, str] = {}
        self._existing: dict[str, set[str]] = {}

    def stop(self) -> None:
        self.stopping.set()

    def run(self) -> None:
        while not self.stopping.is_set():
            try:
                count, failed = self.run_once()
                text = f"{count} new photos backed up" if count else "All photos are backed up"
                self.on_status("ok" if not failed else "error", f"{failed} photos couldn't be backed up" if failed else text)
            except Offline as e:
                self.on_status("offline", e.message)
            except Exception as e:
                if self.stopping.is_set():
                    return
                self.on_status("error", str(e) or type(e).__name__)
            self.stopping.wait(self.every)

    def run_once(self) -> tuple[int, int]:
        self._cloud_folders.clear()
        self._existing.clear()
        new = []
        for folder in self.folders:
            for root, _, names in os.walk(folder):
                for name in names:
                    path = Path(root) / name
                    if path.suffix[1:].lower() in MEDIA and not name.startswith(".") and not path.is_symlink():
                        stat = path.stat()
                        if self.seen.get(str(path)) != [stat.st_size, stat.st_mtime_ns]:
                            new.append((path, stat))
        done = failed = 0
        try:
            for i, (path, stat) in enumerate(new, 1):
                if self.stopping.is_set():
                    break
                self.on_status("busy", f"Backing up photo {i} of {len(new)}")
                try:
                    done += self._backup(path)
                    self.seen[str(path)] = [stat.st_size, stat.st_mtime_ns]
                except Offline:
                    raise
                except ApiError as e:
                    if e.status in (401, 413, 507):  # signed out or full, so the rest would fail too
                        raise
                    failed += 1
                except OSError:
                    failed += 1
        finally:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_file.with_suffix(".new")
            tmp.write_text(json.dumps(self.seen), "utf-8")
            os.replace(tmp, self.state_file)
        return done, failed

    def _folder(self, path: str) -> str:
        if path not in self._cloud_folders:
            above, _, name = path.rpartition("/")
            parent = self._folder(above) if above else self.root_id
            self._cloud_folders[path] = self.client.post("/folders", parent_id=parent, name=name, exist_ok=True)["id"]
        return self._cloud_folders[path]

    def _backup(self, path: Path) -> int:
        when = taken_at(path)
        folder = self._folder(f"Photos/{when.tm_year}/{when.tm_mon:02}")
        if folder not in self._existing:
            self._existing[folder] = {n["sha256"] for n in self.client.get(f"/nodes/{folder}/children")}
        if file_sha256(path) in self._existing[folder]:
            return 0  # already there, for example from another device
        node = self.client.upload(path, parent_id=folder, on_conflict="rename", cancel=self.stopping)
        self._existing[folder].add(node["sha256"])
        return 1
