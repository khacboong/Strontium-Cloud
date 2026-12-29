"""Builds the Strontium Cloud client: the app for people who use your cloud, without the server.

    ./start.sh build          (Windows: start.bat build)

It asks for the server's address, whether people may change it in the app, and the version. Then it signs the app
and puts it on the server of this computer: people can download it in their browser, and apps they have update themselves.
With --address (or --address none), --change or --no-change, --version, --publish or --no-publish, and --yes it doesn't ask.

An app can only be built on its own system. The ones for Windows and Linux are built by GitHub without an address or
a key (that is what --generic does), and finished here.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

if __name__ == "__main__" and not all(importlib.util.find_spec(name) for name in ("PyInstaller", "PySide6", "httpx", "strontium.server", "fastapi")):
    # Started directly, for example from an editor. The start script installs what is missing and comes back here.
    if os.environ.get("STRONTIUM_BUILD"):
        sys.exit("Some packages are still missing. Run ./start.sh build --choose-python (Windows: start.bat build --choose-python).")
    print("Getting what the build needs first.", flush=True)
    start = [sys.executable, str(Path(__file__).resolve().with_name("start.py")), "build", *sys.argv[1:]]
    sys.exit(subprocess.run(start, env={**os.environ, "STRONTIUM_BUILD": "1"}).returncode)

import httpx  # noqa: E402

from strontium import __version__, apps  # noqa: E402
from strontium.apps import NAME  # noqa: E402
from strontium.client.api import ApiError, probe  # noqa: E402
from strontium.common import own_temp  # noqa: E402

HERE = Path(__file__).resolve().parent
WORK = HERE / "build" / "client"
OUT = HERE / "dist"
ANSWERS = WORK / "answers.json"  # what was answered last time
PARTS = HERE / "parts"  # apps that were built elsewhere, as SYSTEM.zip
FROM_GITHUB = "https://github.com/khacboong/Strontium-Cloud/releases/download/apps"
ELSEWHERE = ("windows-x64", "linux-x64")
LOCALHOST = f"https://localhost:{os.environ.get('STRONTIUM_PORT', '8765')}"
os.environ.setdefault("PYINSTALLER_CONFIG_DIR", str(HERE / "build" / "cache"))  # not on the system's disk
LEFT_OUT = ["strontium.server", "strontium.desktop.host", "fastapi", "uvicorn", "starlette", "tkinter"]


def ask(question: str) -> str:
    print(question, flush=True)  # a whole line, because the start script passes on lines
    return input().strip()


def yes(question: str, default: bool) -> bool:
    while True:
        answer = ask(f"{question} [{'Y/n' if default else 'y/N'}]").lower()
        if answer in ("", "y", "yes", "n", "no"):
            return answer[0] == "y" if answer else default
        print("Please type yes or no.", flush=True)


def is_local(url: str) -> bool:
    return urlsplit(url).hostname in ("localhost", "127.0.0.1", "::1")


def find_server(address: str) -> dict:
    found = probe(address)
    if found["url"].startswith("http://") and not is_local(found["url"]):
        raise ApiError(0, "That address isn't encrypted. Use one that starts with https://", "bad_address")
    return found


def choose(args: argparse.Namespace) -> dict:
    """What gets built into the client: url, cert and fixed."""
    last = answers()
    address, change = args.address, args.change
    if change is None:
        change = last["change"] if args.yes else yes("\nMay people change the server address in the app?", last["change"])
    if change:
        print("The first time, the app shows the server's name and asks if it's the right one. No lets people paste another address.")
        print("Enter none as the address if the app should ask for it instead.")
    else:
        print("The app will always use the address you enter now, without asking. A new address means building it again.")
    while True:
        if not address:
            address = last["address"] if args.yes else ask(f"\nServer address (press Enter for {last['address']}):") or last["address"]
        if address.lower() == "none":
            if change:
                return remember("none", change, {"url": "", "cert": None})
            print("The app can't work without an address if people may not change it.", flush=True)
            if args.yes:
                sys.exit(1)
            address = ""
            continue
        try:
            found = find_server(address)
        except ApiError as e:
            print(e.message, flush=True)
            if change and e.code == "offline" and (args.yes or yes("Use this address anyway?", False)):
                found = {"url": address, "cert": None}
                break
            if args.yes:
                sys.exit("Start the server first with ./start.sh or ./start.sh server, then build again.")
            print("Is the server running? Start it with ./start.sh or ./start.sh server.", flush=True)
            address = ""
            continue
        print(f"\nThe server at {found['url']} is called: {found['info']['name']}")
        if found["fingerprint"]:
            print(f"Its certificate fingerprint: {found['fingerprint']}", flush=True)
        if args.yes or yes("Is this the right server?", True):
            break
        address = ""
    if is_local(found["url"]):
        print("\nNote: localhost means the computer the app runs on, so this client only works on the server's own computer.")
        print("For other devices, use the Funnel address or the home network address.", flush=True)
    return remember(found["url"], change, found)


def remember(address: str, change: bool, found: dict) -> dict:
    save_answers(address=address, change=change)
    # When people confirm the server themselves, the app gets the certificate at that moment.
    return {"url": found["url"], "cert": None if change else found["cert"], "fixed": not change}


def answers() -> dict:
    try:
        last = {"address": LOCALHOST, "change": True, "version": "", **json.loads(ANSWERS.read_text("utf-8"))}
        return {**last, "address": LOCALHOST} if last["address"].startswith("https://localhost:") else last  # the port may be another one now
    except (OSError, ValueError):
        return {"address": LOCALHOST, "change": True, "version": ""}


def save_answers(**new) -> None:
    WORK.mkdir(parents=True, exist_ok=True)
    ANSWERS.write_text(json.dumps({**answers(), **new}), "utf-8")


def choose_version(args: argparse.Namespace, server_apps: Path | None) -> str:
    """The next number after the newest one, because apps only install a higher version."""
    known = [answers()["version"]] + [found[1]["version"] for system in apps.SYSTEMS if server_apps and (found := apps.published(server_apps, system))]
    known = [v for v in known if v]
    newest = max(known, key=apps.parse_version, default="")
    suggested = max(__version__, apps.next_version(newest), key=apps.parse_version) if newest else __version__
    version = args.version
    while True:
        if not version:
            version = suggested if args.yes else ask(f"\nVersion (press Enter for {suggested}):") or suggested
        try:
            version = apps.version_text(apps.parse_version(version))
        except ValueError as e:
            print(e, flush=True)
            if args.yes:
                sys.exit(1)
            version = ""
            continue
        if newest and apps.parse_version(version) <= apps.parse_version(newest):
            print(f"Note: apps that already have version {newest} won't update to {version}.", flush=True)
        return version


def server_folder() -> Path | None:
    """Where the server of this computer keeps the apps, if there is one."""
    from strontium.server.storage import DATABASE, find_data

    try:
        data = find_data(None)[0]
    except SystemExit as e:
        print(e, flush=True)
        return None
    return data / "apps" if (data / DATABASE).is_file() else None


def draw_icon(path: Path) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer

    image = QImage(1024, 1024, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    QSvgRenderer(str(HERE / "strontium" / "web" / "logo.svg")).render(painter)
    painter.end()
    image.save(str(path))


def build(options: dict) -> Path:
    """The app for this system. What was chosen goes into a file inside it, so that parts from GitHub can get it too."""
    WORK.mkdir(parents=True, exist_ok=True)
    entry, icon, chosen = WORK / "client.py", WORK / "icon.png", WORK / apps.BUILD_FILE
    entry.write_text(
        "import sys\n\nfrom strontium import apps\n\nbuilt = apps.built_in()\n\n"
        "from strontium.desktop.app import main  # noqa: E402\n\nsys.exit(main(built))\n", "utf-8",
    )  # fmt: skip
    chosen.write_text(json.dumps(options), "utf-8")
    draw_icon(icon)
    web = HERE / "strontium" / "web"
    command = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed", "--log-level", "WARN", "--name", NAME,
        "--icon", str(icon), "--osx-bundle-identifier", "cloud.strontium.client", "--paths", str(HERE),
        "--distpath", str(OUT), "--workpath", str(WORK / "work"), "--specpath", str(WORK), "--add-data", f"{chosen}{os.pathsep}.",
    ]  # fmt: skip
    for name in ("icons.json", "logo.svg", "google.svg", "microsoft.svg"):
        command += ["--add-data", f"{web / name}{os.pathsep}strontium/web"]
    for name in LEFT_OUT:
        command += ["--exclude-module", name]
    print("\nBuilding the client. This takes a few minutes.", flush=True)
    if subprocess.run([*command, str(entry)], cwd=HERE).returncode:
        sys.exit("The client couldn't be built. The lines above say why.")
    if sys.platform == "darwin":
        shutil.rmtree(OUT / NAME, ignore_errors=True)  # the same thing without its .app wrapper
        return OUT / f"{NAME}.app"
    return OUT / NAME


def packages(made: Path, options: dict) -> dict[str, Path]:
    """One file for each system: the app that was built here, and the ones from GitHub."""
    files = {apps.system_id(): OUT / f"{apps.system_id()}.zip"}
    apps.pack(made, files[apps.system_id()])
    for system in ELSEWHERE:
        if system in files:
            continue
        target = OUT / f"{system}.zip"
        target.unlink(missing_ok=True)
        if finish(system, options, target):
            files[system] = target
    return files


def finish(system: str, options: dict, target: Path) -> bool:
    """Put the server, the version and the key into an app that was built elsewhere from the same code."""
    name = apps.SYSTEMS[system]
    with tempfile.TemporaryDirectory(prefix="strontium-") as tmp:
        fetched = Path(tmp) / "part.zip"
        for place in (PARTS / f"{system}.zip", f"{FROM_GITHUB}/{system}.zip"):
            try:
                if isinstance(place, Path):
                    if not place.is_file():
                        continue
                    part = place
                else:
                    print(f"Looking for the {name} app on GitHub", flush=True)
                    with httpx.stream("GET", place, follow_redirects=True, timeout=30) as answer:
                        if answer.status_code != 200:
                            continue
                        with fetched.open("wb") as f:
                            for chunk in answer.iter_bytes(1 << 18):
                                f.write(chunk)
                    part = fetched
                folder = Path(tmp) / ("own" if part is not fetched else "github")
                app = apps.unpack(part, folder)
                if apps.read_build(app).get("source") != options["source"]:
                    print(f"The {name} app in {place} was built from other code, so it isn't used.", flush=True)
                    continue
                apps.write_build(app, options)
                apps.pack(app, target)
                return True
            except (httpx.HTTPError, OSError, ValueError, zipfile.BadZipFile, apps.BadPackage) as e:
                print(f"The {name} app in {place} can't be used: {e}", flush=True)
    print(f"There is no {name} app for this version.", flush=True)
    return False


def main() -> None:
    parser = argparse.ArgumentParser(prog="build", description="Build the Strontium Cloud client.")
    parser.add_argument("--address", default="", help="the server's address, or none")
    parser.add_argument("--change", action=argparse.BooleanOptionalAction, help="whether people may change the address in the app")
    parser.add_argument("--version", default="", help="three numbers from 0 to 99, such as 0.0.2")
    parser.add_argument("--publish", action=argparse.BooleanOptionalAction, help="whether to put the apps on the server of this computer")
    parser.add_argument("--yes", action="store_true", help="don't ask, and use the last answers for what isn't given")
    parser.add_argument("--generic", type=Path, metavar="FOLDER", help=argparse.SUPPRESS)
    args = parser.parse_args()
    own_temp()
    source = apps.source_stamp(HERE)
    if args.generic:
        args.generic.mkdir(parents=True, exist_ok=True)
        apps.pack(build({"source": source}), args.generic / f"{apps.system_id()}.zip")
        return
    server, folder = choose(args), server_folder()
    version = choose_version(args, folder)
    if not apps.key_file().exists():
        print(f"\nMaking the key that signs your apps: {apps.key_file()}")
        print("Keep a copy somewhere safe and never share it. Apps only accept updates that were signed with it.", flush=True)
    key = apps.signing_key()
    options = {**server, "version": version, "key": apps.public_text(key), "source": source}
    made = build(options)
    files = packages(made, options)
    signed = {system: apps.sign(package, system, version, key) for system, package in files.items()}
    save_answers(version=version)
    print(f"\nDone: {made}, version {version}")
    print(f"In {OUT} there is also one ZIP to send to people for: {', '.join(apps.SYSTEMS.get(s, s) for s in files)}", flush=True)
    if folder is None:
        print("There is no server on this computer yet, so the apps weren't put on one.", flush=True)
        return
    publish = args.publish
    if publish is None:
        publish = not args.yes and yes(f"\nPut version {version} on your server now? People can download it in their browser, and their apps update at the next start.", True)
    if publish:
        for system, package in files.items():
            apps.publish(folder, package, system, signed[system])
        print(f"Version {version} is on your server.", flush=True)


if __name__ == "__main__":
    main()
