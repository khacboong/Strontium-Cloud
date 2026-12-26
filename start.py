"""Picks a Python for Strontium Cloud, installs what it needs there, and starts it.

start.sh and start.bat find a Python that is new enough and run this file with it.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import sysconfig
from pathlib import Path

HERE = Path(__file__).resolve().parent
CHOICE = HERE / ".python-choice.json"  # which Python was picked, and what is installed in it


def python_in(env: Path) -> Path:
    return env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def ask(question: str, default: bool) -> bool:
    while True:
        answer = input(f"{question} [{'Y/n' if default else 'y/N'}] ").strip().lower()
        if answer in ("", "y", "yes", "n", "no"):
            return answer[0] == "y" if answer else default
        print("Please type yes or no.")


def is_locked() -> bool:
    """Homebrew, Debian and others don't let pip add packages to their own Python."""
    in_env = sys.prefix != sys.base_prefix
    return not in_env and (Path(sysconfig.get_path("stdlib")) / "EXTERNALLY-MANAGED").exists()


def new_env() -> Path:
    """Create an environment next to this file, without touching one that is already there."""
    folder = next(p for i in range(1, 100) if not (p := HERE / (".venv" if i == 1 else f".venv-{i}")).exists())
    print(f"Creating a new Python environment in {folder.name}")
    if subprocess.call([sys.executable, "-m", "venv", str(folder)]):
        sys.exit("That didn't work. On Debian and Ubuntu, run this first: sudo apt install python3-venv")
    return python_in(folder)


def choose() -> Path:
    current = Path(sys.executable)
    in_env = sys.prefix != sys.base_prefix
    if not sys.stdin or not sys.stdin.isatty():  # started by the system, so nobody can answer
        return current if in_env else new_env()
    kind = f"the environment {sys.prefix}" if in_env else "installed on this computer"
    print(f"\nFound Python {sys.version.split()[0]}, {kind}\n  {current}\n")
    if is_locked():
        print("This Python doesn't allow other programs to add packages to it, so Strontium Cloud needs its own.")
        if not ask("Create a new Python environment in this folder?", True):
            sys.exit("Nothing was installed. To use another Python, activate its environment and start this again.")
        return new_env()
    print("  yes = create a new one in this folder, only for Strontium Cloud")
    print("  no  = use the one above, and install the packages there")
    return new_env() if ask("Create a new Python environment?", not in_env) else current


def install(python: Path, mode: str, done: dict) -> None:
    """Runs again after an update, and when the app is used for the first time after the server."""
    wanted = hashlib.sha256((HERE / "pyproject.toml").read_bytes()).hexdigest()
    if done.get(mode) == wanted:
        return
    print("Installing what Strontium Cloud needs. The first time takes a few minutes.")
    package = f"{HERE}[desktop]" if mode == "app" else str(HERE)
    command = [str(python), "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "-e", package]
    if subprocess.call(command, env={**os.environ, "PYTHONWARNINGS": "ignore"}):
        sys.exit("The installation didn't work. The lines above say why. Use --choose-python to pick another Python.")
    done[mode] = wanted
    CHOICE.write_text(json.dumps({"python": str(python), "installed": done}, indent=1), "utf-8")


def main(args: list[str]) -> int:
    mode = "app"
    if args[:1] == ["server"]:
        mode, args = "server", args[1:]
    again = "--choose-python" in args
    args = [a for a in args if a != "--choose-python"]
    try:
        saved = json.loads(CHOICE.read_text("utf-8"))
        python, done = Path(saved["python"]), dict(saved["installed"])
    except (OSError, ValueError, KeyError, TypeError):
        python, done = None, {}
    if again or python is None or not python.exists():
        picked = choose()
        python, done = picked, done if picked == python else {}
    install(python, mode, done)

    if mode == "app" and os.name == "nt":
        subprocess.Popen([str(python.with_name("pythonw.exe")), "-m", "strontium", *args], cwd=HERE)
        return 0
    command = [str(python), "-m", "strontium" if mode == "app" else "strontium.server", *args]
    if os.name == "nt":
        return subprocess.call(command)
    sys.stdout.flush()
    os.execv(command[0], command)


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nStopped.")
