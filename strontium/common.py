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


def project_folder() -> Path | None:
    """The folder with start.py. A built app has none, and neither has a package that was installed without the project."""
    folder = Path(__file__).resolve().parent.parent
    return None if getattr(sys, "frozen", False) or not (folder / "start.py").is_file() else folder


def home_folder() -> Path:
    """Holds the server's files unless another folder was chosen, and the settings of the desktop app.

    Beside the program's folder, for example "F:/Strontium Data" for F:/Strontium. That is the disk which was chosen
    for it, and replacing the program or putting it on GitHub never touches this folder.
    """
    project = project_folder()
    return user_folder() if os.environ.get("STRONTIUM_HOME") or project is None else project.with_name(f"{project.name} Data")


def own_temp() -> None:
    """Temporary files can be as large as an uploaded folder, so they belong on the same disk."""
    if project_folder():
        folder = home_folder() / "temp"
        folder.mkdir(parents=True, exist_ok=True)
        tempfile.tempdir = str(folder)


def user_folder() -> Path:
    """The usual place on this system, for built apps and the key that signs them."""
    if os.environ.get("STRONTIUM_HOME"):
        return Path(os.environ["STRONTIUM_HOME"])
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "StrontiumCloud"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "StrontiumCloud"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "strontium-cloud"
