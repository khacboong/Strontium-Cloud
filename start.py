"""Picks a Python for Strontium Cloud, installs what it needs there, and starts it.

start.sh and start.bat find a Python that is new enough and run this file with it.
Everything that is printed is also saved in logs/strontium.log, without passwords and codes.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import signal
import subprocess
import sys
import sysconfig
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
CHOICE = HERE / ".python-choice.json"  # which Python was picked, and what is installed in it
LOG = HERE / "logs" / "strontium.log"
LOG_LIMIT = 2_000_000
NEEDS = {"app": "PyInstaller", "client": "PySide6", "server": "fastapi", "build": "PyInstaller"}  # what shows that the packages are there
EXTRAS = {"app": "[desktop,build]", "client": "[desktop]", "server": "", "build": "[desktop,build]"}
SECRETS = [
    (re.compile(r"#(join|pair|key)=[^\s\"'<>]+"), r"#\1=(hidden)"),
    (re.compile(r"/s/[\w-]{10,}"), "/s/(hidden)"),
    (re.compile(r"\b[A-Z2-9]{4}(-[A-Z2-9]{4})+\b"), "(hidden code)"),  # setup codes, invites, keys
    (re.compile(r"(?i)\b(bearer\s+|(?:auth)?token[=: ]+|password[=: ]+)[^\s,;]+"), r"\1(hidden)"),
    (re.compile(r"\beyJ[\w.=-]{20,}"), "(hidden token)"),
    (re.compile(r"://[^/\s:@]+:[^/\s@]+@"), "://(hidden)@"),
]


def save(text: str) -> None:
    """Add text to the log. A log that can't be written never stops the app."""
    for pattern, instead in SECRETS:
        text = pattern.sub(instead, text)
    try:
        LOG.parent.mkdir(exist_ok=True)
        with os.fdopen(os.open(LOG, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a", encoding="utf-8") as f:
            f.writelines(f"{time.strftime('%H:%M:%S')}  {line}\n" for line in text.splitlines())
    except OSError:
        pass


def say(text: str) -> None:
    print(text, flush=True)
    save(text)


def stop(text: str) -> None:
    save(text)
    sys.exit(text)


def open_log(args: list[str]) -> None:
    try:
        if LOG.stat().st_size > LOG_LIMIT:
            LOG.replace(LOG.with_name("strontium.old.log"))
    except OSError:
        pass
    save(f"\n======== {time.strftime('%Y-%m-%d')}  start {' '.join(args)}".rstrip())
    save(f"{platform.platform()}, Python {sys.version.split()[0]} at {sys.executable}")


def run(command: list[str], **env: str) -> int:
    """Run a program. What it prints goes to the terminal and to the log."""
    process = subprocess.Popen(
        command, cwd=HERE, env={**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONFAULTHANDLER": "1", "PYTHONIOENCODING": "utf-8", **env},
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
    )  # fmt: skip

    def copy() -> None:
        for line in process.stdout:
            try:
                print(line, end="", flush=True)
            except (OSError, ValueError):
                pass  # the terminal was closed, but the log goes on
            save(line)

    reader = threading.Thread(target=copy, daemon=True)
    reader.start()
    # Ctrl+C reaches the program too. Wait for it to finish properly instead of leaving first.
    old = {s: signal.signal(s, lambda number, _: number == signal.SIGTERM and process.terminate()) for s in (signal.SIGINT, signal.SIGTERM)}
    try:
        code = process.wait()
    finally:
        for number, handler in old.items():
            signal.signal(number, handler)
    reader.join(3)  # a browser that the app opened may keep the pipe open, so don't wait for that
    return code


def python_in(env: Path) -> Path:
    return env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def ask(question: str, default: bool) -> bool:
    while True:
        prompt = f"{question} [{'Y/n' if default else 'y/N'}] "
        answer = input(prompt).strip().lower()
        save(prompt + answer)
        if answer in ("", "y", "yes", "n", "no"):
            return answer[0] == "y" if answer else default
        say("Please type yes or no.")


def is_locked() -> bool:
    """Homebrew, Debian and others don't let pip add packages to their own Python."""
    in_env = sys.prefix != sys.base_prefix
    return not in_env and (Path(sysconfig.get_path("stdlib")) / "EXTERNALLY-MANAGED").exists()


def new_env() -> Path:
    """Create an environment next to this file, without touching one that is already there."""
    folder = next(p for i in range(1, 100) if not (p := HERE / (".venv" if i == 1 else f".venv-{i}")).exists())
    say(f"Creating a new Python environment in {folder.name}")
    if run([sys.executable, "-m", "venv", str(folder)]):
        stop("That didn't work. On Debian and Ubuntu, run this first: sudo apt install python3-venv")
    return python_in(folder)


def choose() -> Path:
    current = Path(sys.executable)
    in_env = sys.prefix != sys.base_prefix
    if not sys.stdin or not sys.stdin.isatty():  # started by the system, so nobody can answer
        return current if in_env else new_env()
    kind = f"the environment {sys.prefix}" if in_env else "installed on this computer"
    say(f"\nFound Python {sys.version.split()[0]}, {kind}\n  {current}\n")
    if is_locked():
        say("This Python doesn't allow other programs to add packages to it, so Strontium Cloud needs its own.")
        if not ask("Create a new Python environment in this folder?", True):
            stop("Nothing was installed. To use another Python, activate its environment and start this again.")
        return new_env()
    say("  yes = create a new one in this folder, only for Strontium Cloud")
    say("  no  = use the one above, and install the packages there")
    return new_env() if ask("Create a new Python environment?", not in_env) else current


def has(python: Path, module: str) -> bool:
    """Whether the packages are really there. Someone may have made the environment again, or removed some."""
    code = f"import importlib.util, sys; sys.exit(importlib.util.find_spec({module!r}) is None)"
    return subprocess.run([str(python), "-c", code], cwd=HERE, capture_output=True).returncode == 0


def install(python: Path, mode: str, done: dict) -> None:
    """Runs again after an update, and when the app is used for the first time after the server."""
    wanted = hashlib.sha256((HERE / "pyproject.toml").read_bytes()).hexdigest()
    if done.get(mode) == wanted and has(python, NEEDS[mode]):
        return
    say("Installing what Strontium Cloud needs. The first time takes a few minutes.")
    package = f"{HERE}{EXTRAS[mode]}"
    # Not quiet, so that everyone can see that it's still busy.
    if run([str(python), "-m", "pip", "install", "--disable-pip-version-check", "-e", package], PYTHONWARNINGS="ignore"):
        if mode == "app" and done.get(mode) == wanted and has(python, "PySide6"):  # only the build tool is missing
            say("That didn't work, but Strontium Cloud can start without it. It tries again at the next start.")
            return
        stop("The installation didn't work. The lines above say why. Use --choose-python to pick another Python.")
    done.update({m: wanted for m in EXTRAS if EXTRAS[m] == EXTRAS[mode]})
    CHOICE.write_text(json.dumps({"python": str(python), "installed": done}, indent=1), "utf-8")
    say("Installed.")


def main(args: list[str]) -> int:
    open_log(args)
    mode = "app"
    if args and args[0] in EXTRAS:
        mode, args = args[0], args[1:]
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

    if mode == "build":
        return run([str(python), "build_client.py", *args])
    if mode == "client":
        args = ["--client", *args]
    say(f"Starting Strontium Cloud. What it prints is also saved in {LOG.relative_to(HERE)}")
    if mode != "server" and os.name == "nt":  # without a console window that has to stay open
        with LOG.open("ab") as log:
            subprocess.Popen([str(python.with_name("pythonw.exe")), "-m", "strontium", *args], cwd=HERE, stdout=log, stderr=log)
        return 0
    code = run([str(python), "-m", "strontium.server" if mode == "server" else "strontium", *args])
    if code < 0:
        say(f"Strontium Cloud stopped because of a crash ({signal.Signals(-code).name}).")
        return 1
    say("Strontium Cloud stopped." if code == 0 else f"Strontium Cloud stopped with error {code}. The lines above say why.")
    return code


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (KeyboardInterrupt, EOFError):
        stop("\nStopped.")
