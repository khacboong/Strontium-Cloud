"""Small helpers that the server and the client both need. The built client contains no server code."""

from __future__ import annotations

import hashlib
import os
import ssl
import sys
import tempfile
from pathlib import Path

TEXT_EXT = set(
    "txt md markdown rst log csv tsv json jsonl xml html htm css scss js mjs jsx ts tsx py pyw ipynb java kt c h "
    "cc cpp hpp cs go rs rb php swift lua luau sh bash zsh ps1 bat cmd sql yaml yml toml ini cfg conf env tex srt "
    "vtt svg gitignore dockerfile makefile r pl dart vue svelte gradle properties".split()
)


def is_text_name(name: str) -> bool:
    return name.rsplit(".", 1)[-1].lower() in TEXT_EXT


def file_sha256(path: Path) -> str:
    with path.open("rb") as f:
        digest = hashlib.sha256()
        while chunk := f.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def fingerprint(pem: str) -> str:
    """The first 16 bytes of the certificate's SHA-256, easy to compare by eye."""
    raw = hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest().upper()[:32]
    return " ".join(raw[i : i + 4] for i in range(0, 32, 4))


def inside_project() -> Path:
    """Where everything goes instead of the user's profile, once move_home() has filled it. GitHub never gets this folder."""
    return Path(__file__).resolve().parent.parent / "strontium-data"


def is_inside_project() -> bool:
    """Decided here and not by the start script, so every way to start finds the same cloud. A built app has no project."""
    return not getattr(sys, "frozen", False) and not os.environ.get("STRONTIUM_HOME") and (inside_project() / "storage.json").is_file()


def home_folder() -> Path:
    """Holds the settings of the desktop app, and the server's files unless they were moved."""
    return inside_project() if is_inside_project() else user_folder()


def own_temp() -> None:
    """Temporary files can be as large as an uploaded folder, so they belong on the disk that was chosen for the cloud."""
    if is_inside_project():
        folder = inside_project() / "temp"
        folder.mkdir(exist_ok=True)
        tempfile.tempdir = str(folder)


def user_folder() -> Path:
    """The usual place on this system."""
    if os.environ.get("STRONTIUM_HOME"):
        return Path(os.environ["STRONTIUM_HOME"])
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "StrontiumCloud"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "StrontiumCloud"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "strontium-cloud"
