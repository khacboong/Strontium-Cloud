"""Lets the built app replace itself with a newer version from its own cloud server.

The new version is downloaded next to the app, checked, and started once as a test. Only then do the
two change places, in one step. Whatever goes wrong before that leaves the app as it was.
"""

from __future__ import annotations

import ctypes
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path

import strontium
from strontium import apps
from strontium.client.api import CloudClient
from strontium.common import file_sha256

log = logging.getLogger("strontium")
KEPT = ("url", "cert", "fixed")  # an update never changes which server an app uses

# Windows doesn't let a program move itself while it runs, so this waits until it has stopped.
# The names come in as variables, because this file can't hold every letter that a folder may have.
WINDOWS_SWAP = r"""@echo off
for /l %%i in (1,1,60) do (
  move "%SC_APP%" "%SC_OLD%" >nul 2>&1 && goto moved
  ping -n 2 127.0.0.1 >nul
)
goto start
:moved
move "%SC_NEW%" "%SC_APP%" >nul 2>&1 || move "%SC_OLD%" "%SC_APP%" >nul 2>&1
:start
start "" "%SC_PROGRAM%" %SC_ARGS%
"""


def app_folder() -> Path:
    """The whole app: a .app on a Mac, and the folder around the program on other systems."""
    path = Path(sys.executable)
    return path.parents[2] if sys.platform == "darwin" else path.parent


def workplace(app: Path) -> Path:
    """On the same disk as the app, so that they can change places in one step."""
    return app.with_name(f".{app.name}.update")


def look(client: CloudClient, key: str) -> dict | None:
    """The newest version, if it is newer than this one."""
    system = apps.system_id()
    found = apps.check(client.send("GET", f"/api/apps/{system}", timeout=5).json(), key, system)
    newer = apps.parse_version(found["version"]) > apps.parse_version(strontium.__version__)
    return found if newer else None  # an older one would bring back mistakes that were fixed


def environment() -> dict:
    """For starting another copy of a built app. Without this it would use the files of this one."""
    return {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}


def prepare(client: CloudClient, found: dict, build: dict, progress: Callable, cancel: threading.Event) -> Path:
    """Download the new version, check it and try it. Returns the app that is ready to take over."""
    app = app_folder()
    if "/AppTranslocation/" in str(app):
        raise apps.BadPackage("Move the app to your Applications folder first, and open it from there.")
    if not os.access(app.parent, os.W_OK):
        raise apps.BadPackage(f"You aren't allowed to change the folder {app.parent}.")
    if shutil.disk_usage(app.parent).free < found["size"] * 5:
        raise apps.BadPackage("There isn't enough free disk space.")
    place = workplace(app)
    shutil.rmtree(place, ignore_errors=True)
    place.mkdir(mode=0o700)

    def watch(done: int, total: int) -> None:
        if max(done, total) > found["size"]:
            raise apps.BadPackage("The download is larger than it should be.")
        progress(done, found["size"])

    package = place / "update.zip"
    client.download(f"/apps/{apps.system_id()}/download", package, sha256=found["sha256"], progress=watch, cancel=cancel)
    if package.stat().st_size != found["size"] or file_sha256(package) != found["sha256"]:
        raise apps.BadPackage("The download was damaged.")
    new = apps.unpack(package, place / "new")
    package.unlink()
    inside = apps.read_build(new)
    if inside.get("version") != found["version"]:
        raise apps.BadPackage("The package holds another version than it says.")
    if any(inside.get(name) != build[name] for name in KEPT):
        try:
            apps.write_build(new, {**inside, **{name: build[name] for name in KEPT}})
        except apps.BadPackage as e:  # macOS can't seal a broken program
            raise DoesNotStart(str(e)) from e
    try_out(new, found["version"])
    return new


class DoesNotStart(apps.BadPackage):
    """Trying this version again wouldn't help."""


def try_out(new: Path, version: str) -> None:
    with tempfile.TemporaryDirectory(prefix="strontium-") as tmp:
        answer = Path(tmp) / "version"
        try:
            done = subprocess.run([str(apps.program(new)), "--self-test", str(answer)], env=environment(), timeout=90, stdin=subprocess.DEVNULL)
            works = done.returncode == 0 and answer.read_text("utf-8") == version
        except (OSError, subprocess.TimeoutExpired) as e:
            log.warning("%s", e)
            works = False
    if not works:
        raise DoesNotStart("The new version doesn't start on this computer.")


def exchange(one: Path, other: Path) -> bool:
    """Let two folders change places at once. False if this system or disk can't do that."""
    a, b = os.fsencode(one), os.fsencode(other)
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        if sys.platform == "darwin":
            return libc.renamex_np(a, b, 2) == 0
        return libc.renameat2(-100, a, -100, b, 2) == 0
    except (AttributeError, OSError):
        return False


def swap(new: Path) -> None:
    """Not on Windows, where restart() does it."""
    app = app_folder()
    if exchange(new, app):
        return
    old = workplace(app) / "old"
    app.rename(old)
    try:
        new.rename(app)
    except OSError:
        old.rename(app)
        raise


def restart(new: Path, args: list[str]) -> None:
    """Start the new version. The last thing this one does."""
    app = app_folder()
    if sys.platform != "win32":
        subprocess.Popen([str(apps.program(app)), *args], env=environment(), start_new_session=True)
        return
    folder = Path(tempfile.mkdtemp(prefix="strontium-"))
    script = folder / "update.cmd"
    script.write_text(WINDOWS_SWAP, "ascii")
    names = {
        "SC_APP": str(app), "SC_NEW": str(new), "SC_OLD": str(workplace(app) / "old"),
        "SC_PROGRAM": str(app / Path(sys.executable).name), "SC_ARGS": subprocess.list2cmdline(args),
    }  # fmt: skip
    subprocess.Popen(["cmd", "/c", str(script)], env={**environment(), **names}, cwd=folder, creationflags=subprocess.CREATE_NO_WINDOW)


def clean() -> None:
    """What an update left behind: the version before this one, or an update that was interrupted."""
    shutil.rmtree(workplace(app_folder()), ignore_errors=True)
