"""Picks a Python for Strontium Cloud, installs what it needs there, and starts it.

start.sh and start.bat find a Python that is new enough and run this file with it.
Everything that is printed is also saved in logs/strontium.log, without passwords and codes.
While the cloud runs, the terminal takes commands such as stop, build and port. help lists them.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import signal
import socket
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
CHOICE = HERE / ".python-choice.json"  # which Python was picked, and what is installed in it
SETTINGS = HERE / ".start-settings.json"  # the port, and whether the files stay on the other disk
LOG = HERE / "logs" / "strontium.log"
LOG_LIMIT = 2_000_000
NEEDS = {"app": "PyInstaller", "client": "PySide6", "server": "fastapi", "build": "PyInstaller"}  # what shows that the packages are there
EXTRAS = {"app": "[desktop,build]", "client": "[desktop]", "server": "", "build": "[desktop,build]"}
ONCE = {"--reset-owner", "--move-data", "--move-home", "--use-data", "--version", "--help", "-h"}  # these do one thing and end
PROMPT = "> "
HELP = """Commands:
  status         whether the cloud is running, and its addresses
  open           open the cloud in your browser
  port           show the port, or change it: port 9000
  build          make the client app for other people, with the same options as ./start.sh build
  restart        stop the cloud and start it again
  stop           stop the cloud and its Funnel, and end this program"""
SECRETS = [
    (re.compile(r"(Funnel is on: )\S+"), r"\1(hidden)"),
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
    save(text)
    try:
        print(text, flush=True)
    except (OSError, ValueError):
        pass  # the terminal was closed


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


def run(command: list[str], console: Console | None = None, **env: str) -> int:
    """Run a program. What it prints goes to the terminal and to the log. With a console, the person can type meanwhile."""
    # On Windows, closing the terminal would stop every program in it at once. This way the cloud isn't in it, and can end properly.
    extra = {"stdin": subprocess.PIPE, "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if console else {}
    process = subprocess.Popen(
        command, cwd=HERE, env={**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONFAULTHANDLER": "1", "PYTHONIOENCODING": "utf-8", **env},
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace", **extra,
    )  # fmt: skip

    def copy() -> None:
        for line in process.stdout:
            try:
                console.show(line) if console else print(line, end="", flush=True)
            except (OSError, ValueError):
                pass  # the terminal was closed, but the log goes on
            save(line)

    reader = threading.Thread(target=copy, daemon=True)
    reader.start()

    def leave(number: int, _) -> None:
        # Ctrl+C reaches the program too. Wait for it to finish properly instead of leaving first.
        if console:
            console.end()
        elif number != signal.SIGINT:
            process.terminate()

    numbers = [signal.SIGINT, signal.SIGTERM]
    if console and hasattr(signal, "SIGHUP") and signal.getsignal(signal.SIGHUP) != signal.SIG_IGN:
        numbers.append(signal.SIGHUP)
    if threading.current_thread() is not threading.main_thread():
        numbers = []  # the build command. The main thread looks after the signals.
    old = {s: signal.signal(s, leave) for s in numbers}
    try:
        if console:
            console.process = process
            console.start()
        while True:
            try:
                code = process.wait(0.5)  # Windows only notices Ctrl+C in between
                break
            except subprocess.TimeoutExpired:
                pass
    finally:
        for number, handler in old.items():
            signal.signal(number, handler)
    reader.join(3)  # a browser that the app opened may keep the pipe open, so don't wait for that
    return code


class Console:
    """Takes commands in the terminal while the cloud runs."""

    def __init__(self, python: Path, done: dict, args: list[str]):
        self.python, self.done, self.args = python, done, args
        self.process: subprocess.Popen | None = None
        self.asking = False  # the prompt is on the screen
        self.again = False
        self.began = time.monotonic()
        self.funnel = ""
        self.screen = threading.Lock()

    def start(self) -> None:
        threading.Thread(target=self.read, daemon=True).start()

    def show(self, line: str) -> None:
        """Print a line of the cloud above the prompt."""
        found = re.search(r"Funnel (is|isn't) .*", line)
        if found:
            self.funnel = found[0]
        with self.screen:
            print(f"\r  \r{line}{PROMPT}" if self.asking else line, end="", flush=True)

    def end(self) -> None:
        """The cloud notices that its input was closed, and stops properly on every system."""
        try:
            self.process.stdin.close()
        except (OSError, ValueError):
            pass

    def read(self) -> None:
        while True:
            self.asking = True
            try:
                line = input(PROMPT).strip()
            except (EOFError, KeyboardInterrupt, OSError, ValueError):
                self.asking = False
                return
            self.asking = False
            if not line:
                continue
            save(PROMPT + line)
            word, *rest = line.split()
            command = {"exit": "stop", "quit": "stop", "?": "help"}.get(word.lower(), word.lower())
            try:
                if command not in ("help", "status", "open", "port", "build", "restart", "stop"):
                    say(f"There is no command “{word}”. Type help to see them all.")
                elif getattr(self, f"do_{command}")(rest):
                    return
            except SystemExit as e:  # stop() has saved the reason, and only the command ends
                if e.code:
                    print(e.code, flush=True)
            except Exception as e:
                say(f"That didn't work: {e}")

    # ---- the commands. True: the cloud is ending, so no more questions ------------

    def do_help(self, _) -> None:
        say(HELP)

    def do_status(self, _) -> None:
        port = port_of(self.args)
        try:
            socket.create_connection(("localhost", port), 2).close()
            minutes = int(time.monotonic() - self.began) // 60
            say(f"Your cloud is running, for {minutes // 60} h {minutes % 60} min.\n  http://localhost:{port}")
        except OSError:
            say(f"Your cloud doesn't answer on port {port}. The lines above may say why.")
        say(f"  {self.funnel or 'Funnel is off.'}")

    def do_open(self, _) -> None:
        webbrowser.open(f"http://localhost:{port_of(self.args)}")

    def do_port(self, rest: list[str]) -> bool:
        now = port_of(self.args)
        if not rest:
            say(f"The port is {now}. To change it, type for example: port {now + 10}")
            return False
        if "--port" in " ".join(self.args) or os.environ.get("STRONTIUM_PORT"):
            say("The port was given when this was started. Start it again without that to change it here.")
            return False
        new = int(rest[0]) if rest[0].isascii() and rest[0].isdigit() else 0
        if not 1024 <= new <= 65534:
            say("Type a number from 1024 to 65534.")
        elif new == now:
            say(f"The port is already {now}.")
        elif not (is_free(new) and (is_free(new + 1) or new + 1 == now)):
            say(f"Another program uses port {new} or {new + 1}. Your cloud needs both. Try another number.")
        else:
            say(f"The address becomes http://localhost:{new}, and the same port in your home network. A Funnel keeps its address.")
            say("Apps and bookmarks with the old port stop working until people enter the new one, or get an app that you build again.")
            if ask("Change the port and restart the cloud?", False):
                remember(port=new)
                return self.do_restart(rest)
        return False

    def do_build(self, rest: list[str]) -> None:
        install(self.python, "build", self.done)
        code = run([str(self.python), "build_client.py", *rest], STRONTIUM_PORT=str(port_of(self.args)))
        say("The build is finished." if code == 0 else "The build didn't finish. The lines above say why.")

    def do_restart(self, _) -> bool:
        self.again = True
        say("Restarting")
        self.end()
        return True

    def do_stop(self, _) -> bool:
        say("Stopping")
        self.end()
        return True


def remember(**new) -> None:
    try:
        old = json.loads(SETTINGS.read_text("utf-8"))
    except (OSError, ValueError):
        old = {}
    SETTINGS.write_text(json.dumps({**old, **new}), "utf-8")


def home_elsewhere() -> Path | None:
    """The folder with the cloud's files, if it is on another disk than this program."""
    sys.path.insert(0, str(HERE))
    from strontium.common import is_inside_project, user_folder

    if is_inside_project() or os.environ.get("STRONTIUM_HOME") or os.environ.get("STRONTIUM_DATA"):
        return None
    home = there = user_folder()
    while not there.exists():
        there = there.parent
    return home if there.stat().st_dev != HERE.stat().st_dev else None


def move_here(python: Path, home: Path) -> None:
    """Whoever puts this program on another disk wants the files there too, not on the system's disk."""
    try:
        if json.loads(SETTINGS.read_text("utf-8")).get("stay"):
            return
    except (OSError, ValueError):
        pass
    if home.exists():
        there, here = (shutil.disk_usage(p).free / 1e9 for p in (home, HERE))
        say(f"\nYour cloud keeps its files on another disk than this program:\n  {home} ({there:.0f} GB free)\n  {HERE} ({here:.0f} GB free)")
        if not ask("Move everything into this folder?", True):
            remember(stay=True)
            say("Nothing was moved. You can still do it later with: server --move-home")
            return
    port = port_of([])
    if run([str(python), "-m", "strontium.server", "--move-home", "--port", str(port), "--funnel-port", str(port + 1)]):
        say("It wasn't moved, so your cloud goes on with the old folder. The lines above say why.")


def port_of(args: list[str]) -> int:
    """What was given at the start, or was chosen with the port command."""
    given = re.search(r"--port[= ](\d+)", " ".join(args))
    if given:
        return int(given[1])
    try:
        return int(os.environ.get("STRONTIUM_PORT") or json.loads(SETTINGS.read_text("utf-8"))["port"])
    except (OSError, ValueError, KeyError, TypeError):
        return 8765


def is_free(port: int) -> bool:
    with socket.socket() as s:
        if os.name != "nt":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("0.0.0.0", port))
            return True
        except OSError:
            return False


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


def same_disk() -> dict[str, str]:
    """The packages need over a GB while they are unpacked, which the system's disk may not have."""
    if Path(tempfile.gettempdir()).stat().st_dev == HERE.stat().st_dev:
        return {}
    folder = HERE / "strontium-data" / "temp"
    folder.mkdir(parents=True, exist_ok=True)
    return {"TMP": str(folder), "TEMP": str(folder), "TMPDIR": str(folder), "PIP_NO_CACHE_DIR": "1"}


def install(python: Path, mode: str, done: dict) -> None:
    """Runs again after an update, and when the app is used for the first time after the server."""
    wanted = hashlib.sha256((HERE / "pyproject.toml").read_bytes()).hexdigest()
    if done.get(mode) == wanted and has(python, NEEDS[mode]):
        return
    say("Installing what Strontium Cloud needs. The first time takes a few minutes.")
    package = f"{HERE}{EXTRAS[mode]}"
    # Not quiet, so that everyone can see that it's still busy.
    if run([str(python), "-m", "pip", "install", "--disable-pip-version-check", "-e", package], PYTHONWARNINGS="ignore", **same_disk()):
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
        return run([str(python), "build_client.py", *args], STRONTIUM_PORT=str(port_of([])))
    if mode == "client":
        args = ["--client", *args]
    asks = mode != "client" and sys.stdin and sys.stdin.isatty() and not ONCE & {a.split("=")[0] for a in args} and "--data" not in " ".join(args)
    if asks and (home := home_elsewhere()):
        move_here(python, home)
    say(f"Starting Strontium Cloud. What it prints is also saved in {LOG.relative_to(HERE)}")
    if mode != "server" and os.name == "nt" and "--hidden" in args:  # as when Windows starts, so without a window
        with LOG.open("ab") as log:
            env = {**os.environ, "STRONTIUM_PORT": str(port_of(args))}
            subprocess.Popen([str(python.with_name("pythonw.exe")), "-m", "strontium", *args], cwd=HERE, env=env, stdout=log, stderr=log)
        return 0
    talks = mode != "client" and sys.stdin and sys.stdin.isatty() and not ONCE & {a.split("=")[0] for a in args}
    while True:
        port = port_of(args)
        ports = ["--port", str(port), "--funnel-port", str(port + 1)] if mode == "server" and "--port" not in " ".join(args) else []
        command = [str(python), "-m", "strontium.server" if mode == "server" else "strontium", *ports, *args]
        console = Console(python, done, args) if talks else None
        if console:
            say("Type help to see what you can do here, or stop to stop the cloud.")
        code = run(command + ["--follow-stdin"] * bool(console), console, STRONTIUM_PORT=str(port))
        if not (console and console.again):
            break
    if code < 0:
        say(f"Strontium Cloud stopped because of a crash ({signal.Signals(-code).name}).")
        return 1
    say("Strontium Cloud stopped." if code == 0 else f"Strontium Cloud stopped with error {code}. The lines above say why.")
    return code


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if stream:
            stream.reconfigure(errors="replace")  # an older Windows terminal can't show every letter
    try:
        code = main(sys.argv[1:])
        os._exit(code)  # the console may still wait for a line, and Python would wait for that
    except (KeyboardInterrupt, EOFError):
        stop("\nStopped.")
