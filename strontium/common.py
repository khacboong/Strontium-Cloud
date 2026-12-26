"""Small helpers that the server and the client both need. The built client contains no server code."""

from __future__ import annotations

import hashlib
import os
import ssl
import sys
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


def default_data() -> Path:
    """Where the server keeps its files. The desktop app keeps its settings next to it."""
    if os.environ.get("STRONTIUM_DATA"):
        return Path(os.environ["STRONTIUM_DATA"])
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "StrontiumCloud" / "server"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "StrontiumCloud" / "server"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "strontium-cloud" / "server"
