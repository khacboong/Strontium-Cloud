"""Builds the Strontium Cloud client: the app for people who use your cloud, without the server.

    ./start.sh build          (Windows: start.bat build)

It asks for the server's address, and whether people may change it in the app.
With --address (or --address none), --change or --no-change, and --yes it doesn't ask.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

from strontium import __version__
from strontium.client.api import ApiError, probe

HERE = Path(__file__).resolve().parent
WORK = HERE / "build" / "client"
OUT = HERE / "dist"
ANSWERS = WORK / "answers.json"  # what was answered last time
NAME = "Strontium Cloud Client"
LOCALHOST = "https://localhost:8765"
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
    try:
        last = json.loads(ANSWERS.read_text("utf-8"))
    except (OSError, ValueError):
        last = {"address": LOCALHOST, "change": True}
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
    WORK.mkdir(parents=True, exist_ok=True)
    ANSWERS.write_text(json.dumps({"address": address, "change": change}), "utf-8")
    # When people confirm the server themselves, the app gets the certificate at that moment.
    return {"url": found["url"], "cert": None if change else found["cert"], "fixed": not change}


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


def build(server: dict) -> Path:
    WORK.mkdir(parents=True, exist_ok=True)
    entry, icon = WORK / "client.py", WORK / "icon.png"
    entry.write_text(f"import sys\n\nfrom strontium.desktop.app import main\n\nsys.exit(main({server!r}))\n", "utf-8")
    draw_icon(icon)
    web = HERE / "strontium" / "web"
    command = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed", "--log-level", "WARN", "--name", NAME,
        "--icon", str(icon), "--osx-bundle-identifier", "cloud.strontium.client", "--paths", str(HERE),
        "--distpath", str(OUT), "--workpath", str(WORK / "work"), "--specpath", str(WORK),
    ]  # fmt: skip
    for name in ("icons.json", "logo.svg"):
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


def main() -> None:
    parser = argparse.ArgumentParser(prog="build", description=f"Build the Strontium Cloud {__version__} client.")
    parser.add_argument("--address", default="", help="the server's address, or none")
    parser.add_argument("--change", action=argparse.BooleanOptionalAction, help="whether people may change the address in the app")
    parser.add_argument("--yes", action="store_true", help="don't ask, and use the last answers for what isn't given")
    server = choose(parser.parse_args())
    made = build(server)
    print(f"\nDone: {made}")
    print("Copy it to other computers with the same system. Send it as a ZIP, because it is a folder.", flush=True)


if __name__ == "__main__":
    main()
