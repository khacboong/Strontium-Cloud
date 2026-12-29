"""The built app as one signed file: how it is packed, numbered, signed and checked.

The server only passes these files on. Whether an update may be installed is decided by the
signature, which only the computer that has the signing key can make.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import platform
import re
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

import strontium

from .common import file_sha256, user_folder

NAME = "Strontium Cloud Client"
SYSTEMS = {
    "mac-arm64": "Mac with Apple chip", "mac-x64": "Mac with Intel chip", "windows-x64": "Windows", "linux-x64": "Linux",
}  # fmt: skip
PURPOSE = b"strontium-cloud app v1\n"  # signed too, so that the signature can't stand for anything else
BUILD_FILE = "build.json"  # inside the app: its version, its server and the public key


class BadPackage(Exception):
    """An update that must not be installed. The text is for people."""


def system_id() -> str:
    system = {"darwin": "mac", "win32": "windows"}.get(sys.platform, "linux")
    machine = platform.machine().lower()
    return f"{system}-" + {"aarch64": "arm64", "x86_64": "x64", "amd64": "x64"}.get(machine, machine)


# ---- versions: 0.0.1 to 99.99.99, where a first part of 0 means a test version ------------


def parse_version(text: str) -> tuple[int, int, int]:
    if not re.fullmatch(r"v?\d{1,2}\.\d{1,2}\.\d{1,2}", text, re.ASCII):
        raise ValueError(f"{text} isn't a version. Use three numbers from 0 to 99, such as 0.0.2")
    return tuple(int(part) for part in text.lstrip("v").split("."))


def version_text(version: tuple[int, int, int]) -> str:
    return ".".join(map(str, version))


def next_version(text: str) -> str:
    major, minor, patch = parse_version(text)
    if patch < 99:
        return version_text((major, minor, patch + 1))
    return version_text((major, minor + 1, 0) if minor < 99 else (major + 1, 0, 0))


# ---- one file ------------------------------------------------------------------------------


def pack(app: Path, target: Path) -> None:
    """A ZIP that keeps links and permissions, because a Mac app doesn't start without them."""
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as z:

        def add(path: Path) -> None:
            info = zipfile.ZipInfo.from_file(path, path.relative_to(app.parent).as_posix(), strict_timestamps=False)
            info.create_system, info.compress_type = 3, zipfile.ZIP_DEFLATED
            mode = path.lstat().st_mode
            info.external_attr = (mode & 0xFFFF) << 16
            if stat.S_ISLNK(mode):
                info.filename = info.filename.rstrip("/")
                z.writestr(info, os.readlink(path))
            elif path.is_dir():
                info.external_attr |= 0x10
                z.writestr(info, b"")
                for inner in sorted(path.iterdir()):
                    add(inner)
            else:
                with path.open("rb") as f, z.open(info, "w") as out:
                    while chunk := f.read(1 << 20):
                        out.write(chunk)

        add(app)


def unpack(package: Path, folder: Path) -> Path:
    """Returns the app. Nothing is written outside of folder."""
    folder.mkdir(parents=True, exist_ok=True)
    links = []
    with zipfile.ZipFile(package) as z:
        tops = {info.filename.split("/")[0] for info in z.infolist()}
        for info in z.infolist():
            parts = info.filename.rstrip("/").split("/")
            if any(p in ("", ".", "..") or "\\" in p or ":" in p for p in parts):
                raise BadPackage("The package holds a file with a name that isn't allowed.")
            path, mode = folder.joinpath(*parts), info.external_attr >> 16
            if stat.S_ISLNK(mode):
                links.append((path, z.read(info).decode()))
            elif info.is_dir():
                path.mkdir(parents=True, exist_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                with z.open(info) as f, path.open("wb") as out:  # compares the checksum while it reads
                    while chunk := f.read(1 << 20):
                        out.write(chunk)
                path.chmod(0o755 if mode & 0o100 else 0o644)
    for path, to in links:  # last, so that no file is written through a link
        inside = os.path.normpath(os.path.join(path.parent, to))
        if os.path.isabs(to) or not inside.startswith(str(folder) + os.sep):
            raise BadPackage("The package holds a link that leads out of it.")
        path.symlink_to(to)
    if len(tops) != 1:
        raise BadPackage("The package doesn't hold exactly one app.")
    return folder / tops.pop()


def program(app: Path) -> Path:
    """The file to start inside an app for this system."""
    if app.suffix == ".app":
        return app / "Contents" / "MacOS" / NAME
    return app / (NAME + (".exe" if (app / f"{NAME}.exe").exists() else ""))


# ---- what was chosen when the app was built --------------------------------------------------


def _build_file(app: Path) -> Path:
    return app / "Contents" / "Resources" / BUILD_FILE if app.suffix == ".app" else app / "_internal" / BUILD_FILE


def read_build(app: Path) -> dict:
    try:
        return json.loads(_build_file(app).read_text("utf-8"))
    except (OSError, ValueError) as e:
        raise BadPackage("The package isn't a complete app.") from e


def write_build(app: Path, build: dict) -> None:
    _build_file(app).write_text(json.dumps(build), "utf-8")
    if app.suffix == ".app":  # its seal covers this file. "-" means that no Apple account signs it.
        done = subprocess.run(["codesign", "--force", "--sign", "-", str(app)], capture_output=True, text=True)
        if done.returncode:
            raise BadPackage(f"The app couldn't be sealed again: {done.stderr.strip()}")


def built_in() -> dict:
    """For the running app. Also tells the rest of the program which version it is."""
    build = {"url": "", "cert": None, "fixed": False, "key": "", "version": strontium.__version__}
    build.update(json.loads((Path(sys._MEIPASS) / BUILD_FILE).read_text("utf-8")))
    strontium.__version__ = build["version"]
    return build


def source_stamp(root: Path) -> str:
    """The same for the same program code, so parts that were built elsewhere can be compared with it."""
    digest, server = hashlib.sha256(), root / "strontium" / "server"
    files = [p for p in (root / "strontium").rglob("*.py") if server not in p.parents and p.name != "host.py"]
    files += [root / "strontium" / "web" / name for name in ("icons.json", "logo.svg", "google.svg", "microsoft.svg")]
    for path in sorted(files, key=lambda p: p.as_posix()):
        content = path.read_bytes().replace(b"\r\n", b"\n")
        digest.update(f"{path.relative_to(root).as_posix()} {len(content)}\n".encode() + content)
    return digest.hexdigest()


# ---- signing -----------------------------------------------------------------------------------


def key_file() -> Path:
    """Not in the project folder, so it can't end up on GitHub, and not in the server's folder either."""
    return user_folder() / "update-key.pem"


def signing_key(create: bool = True):
    """The secret key of this computer. Whoever has it can give the clients any program."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    path = key_file()
    if not path.exists() and create:
        key = Ed25519PrivateKey.generate()
        plain = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        path.parent.mkdir(parents=True, exist_ok=True)
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(plain)
    return serialization.load_pem_private_key(path.read_bytes(), None)


def public_text(key) -> str:
    return base64.b64encode(key.public_key().public_bytes_raw()).decode()


def sign(package: Path, system: str, version: str, key) -> dict:
    manifest = json.dumps({
        "system": system, "version": version_text(parse_version(version)), "size": package.stat().st_size, "sha256": file_sha256(package),
    })  # fmt: skip
    return {"manifest": manifest, "signature": base64.b64encode(key.sign(PURPOSE + manifest.encode())).decode()}


def check(answer: dict, key: str, system: str) -> dict:
    """What the server says about its newest app, if it was signed by the one who built this app."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    try:
        text = answer["manifest"].encode()
        Ed25519PublicKey.from_public_bytes(base64.b64decode(key)).verify(base64.b64decode(answer["signature"]), PURPOSE + text)
        manifest = json.loads(text)
        parse_version(manifest["version"])
        if manifest["system"] != system:
            raise BadPackage("The update is for another system.")
        return {"version": manifest["version"], "size": int(manifest["size"]), "sha256": str(manifest["sha256"])}
    except InvalidSignature as e:
        raise BadPackage("The update wasn't made by the owner of this cloud.") from e
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise BadPackage("The server's answer about updates can't be read.") from e


def publish(folder: Path, package: Path, system: str, signed: dict) -> None:
    """Put an app into the server's folder. People who are downloading the last one keep it until they are done."""
    folder.mkdir(parents=True, exist_ok=True)
    version = json.loads(signed["manifest"])["version"]
    target = folder / f"{system}-{version}.zip"
    part = folder / f"{target.name}.part"
    with package.open("rb") as f, part.open("wb") as out:
        while chunk := f.read(1 << 20):
            out.write(chunk)
        out.flush()
        os.fsync(out.fileno())
    os.replace(part, target)
    entry = folder / f"{system}.json"
    new = entry.with_suffix(".new")
    new.write_text(json.dumps(signed), "utf-8")
    os.replace(new, entry)
    for old in folder.glob(f"{system}-*.zip"):
        if old != target:
            try:
                old.unlink()
            except OSError:
                pass  # Windows keeps a file while someone downloads it. The next time gets it.


def published(folder: Path, system: str) -> tuple[dict, dict, Path] | None:
    """The signed text, what it says, and the file. None if there is no app for this system."""
    if system not in SYSTEMS:
        return None
    try:
        signed = json.loads((folder / f"{system}.json").read_text("utf-8"))
        manifest = json.loads(signed["manifest"])
        path = folder / f"{system}-{version_text(parse_version(manifest['version']))}.zip"
        return (signed, manifest, path) if path.stat().st_size == manifest["size"] else None
    except (OSError, ValueError, KeyError, TypeError):
        return None
