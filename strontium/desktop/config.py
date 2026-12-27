"""What the desktop app remembers between starts."""

from __future__ import annotations

import json
import os
from pathlib import Path

from strontium.common import home_folder


def config_dir() -> Path:
    path = Path(os.environ["STRONTIUM_CONFIG"]) if os.environ.get("STRONTIUM_CONFIG") else home_folder() / "desktop"
    path.mkdir(parents=True, exist_ok=True)
    return path


class Config:
    DEFAULTS = {
        "home_url": "", "outside_url": "", "cert": None, "token": "", "user": "", "grid": False, "details": False,
        "theme": "system", "color": "green", "sync_folder": "", "sync_on": False, "photo_folders": [], "photos_on": False, "geometry": "",
        "version": "", "update_failed": "",
    }  # fmt: skip

    def __init__(self, mode: str = "home"):
        # home: this computer runs the server. client: the person picks the server. fixed: it was set when the app was built.
        self.mode = mode
        self.path = config_dir() / "settings.json"
        try:
            saved = json.loads(self.path.read_text("utf-8"))
        except (OSError, ValueError):
            saved = {}
        self.values = {**self.DEFAULTS, **saved}

    def __getitem__(self, key: str):
        return self.values[key]

    def set(self, **values) -> None:
        self.values.update(values)
        tmp = self.path.with_suffix(".new")
        # The file holds the sign-in token, so only this person may read it.
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self.values, f, indent=1)
        os.replace(tmp, self.path)

    def forget_account(self) -> None:
        """The address of the server is kept."""
        self.set(outside_url="", token="", user="", sync_on=False, sync_folder="", photos_on=False, photo_folders=[])
        for name in ("sync.json", "photos.json"):
            (self.path.parent / name).unlink(missing_ok=True)
