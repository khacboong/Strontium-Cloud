"""Builds the client for real, starts it against a real server, and lets it update itself. Not part of pytest, because it takes minutes.

    python tests/check_build.py
"""

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from conftest import PASSWORD, free_port  # noqa: E402

import build_client  # noqa: E402
from strontium import apps  # noqa: E402
from strontium.client.api import ApiError, CloudClient, probe  # noqa: E402


def wait(check, seconds=60):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            if found := check():
                return found
        except (ApiError, OSError, ValueError, KeyError):
            pass
        time.sleep(0.2)
    raise SystemExit("It didn't happen in time.")


# Linux file managers and unzip behave the same, and unzip restores links and permissions.
UNPACK = {"darwin": ["ditto", "-x", "-k"], "linux": ["unzip", "-q", "-d", "unpacked"], "win32": ["tar", "-xf"]}


class Client:
    """The built app in a folder of its own, as if someone had installed it."""

    def __init__(self, tmp: Path, made: Path, address: str, config: dict):
        self.app, self.address = tmp / "Đức's apps" / made.name, address
        shutil.copytree(made, self.app, symlinks=True)
        self.settings = tmp / "settings"
        self.settings.mkdir()
        (self.settings / "settings.json").write_text(json.dumps(config), "utf-8")
        self.log, self.process = self.settings / "client.log", None

    def start(self) -> None:
        self.log.unlink(missing_ok=True)
        self.process = subprocess.Popen([str(apps.program(self.app))], env={**os.environ, "STRONTIUM_CONFIG": str(self.settings)})

    def opened(self, version: str) -> None:
        """Signed in already, so a finished start means that it reached the server and opened its window."""
        try:
            wait(lambda: f"Strontium Cloud {version}," in self.text() and f"Signed in at {self.address}" in self.text(), 200)  # Windows shows a message about a broken program, until the time is up
            time.sleep(3)
            assert "Traceback" not in self.text(), "an error in the app"
            assert apps.read_build(self.app)["version"] == version
        finally:
            print(self.text(), flush=True)

    def text(self) -> str:
        return self.log.read_text("utf-8")

    def config(self) -> dict:
        return json.loads((self.settings / "settings.json").read_text("utf-8"))

    def workplace(self) -> Path:
        return self.app.with_name(f".{self.app.name}.update")

    def kill(self) -> None:
        """Also after an update, when another process has taken over."""
        if os.name == "nt":
            subprocess.run(["taskkill", "/f", "/im", f"{build_client.NAME}.exe"], capture_output=True)
        else:
            subprocess.run(["pkill", "-9", "-f", str(self.app)])
        self.process.wait(20)
        time.sleep(1)


def check_updates(tmp: Path, client: Client, made: Path, folder: Path) -> None:
    system, key, ours = apps.system_id(), apps.signing_key(), apps.read_build(client.app)

    def put(version: str, change=lambda app: None, signer=key, after=lambda package: None) -> None:
        shutil.rmtree(tmp / "next", ignore_errors=True)
        app = tmp / "next" / made.name
        shutil.copytree(made, app, symlinks=True)
        # Built for another server, which must not change the server of an app that updates.
        apps.write_build(app, {**ours, "url": "https://other.example.com", "cert": None, "fixed": False, "version": version})
        change(app)
        package = tmp / "next.zip"
        apps.pack(app, package)
        apps.publish(folder, package, system, apps.sign(package, system, version, signer))
        after(folder / f"{system}-{version}.zip")

    def stays(what: str) -> None:
        client.start()
        client.opened("0.0.1")
        client.kill()
        print(f"OK: {what}\n", flush=True)

    def forge() -> None:
        entry = folder / f"{system}.json"
        signed = json.loads(entry.read_text("utf-8"))
        signed["signature"] = base64.b64encode(bytes(64)).decode()
        entry.write_text(json.dumps(signed), "utf-8")

    def damage(package: Path) -> None:
        with package.open("r+b") as f:
            f.seek(package.stat().st_size // 2)
            f.write(bytes(64))

    def break_program(app: Path) -> None:
        path = apps.program(app)
        if os.name == "nt":
            path.write_bytes(path.read_bytes()[: path.stat().st_size // 2])
        else:  # it can be started, but it fails
            path.write_text("#!/bin/sh\nexit 1\n", "ascii")

    put("0.0.2")
    forge()
    stays("an update without the right signature isn't installed")
    put("0.0.2", after=damage)
    stays("a damaged update isn't installed")
    put("0.0.2", change=break_program)
    stays("an update that doesn't start isn't installed")
    assert client.config()["update_failed"] == "0.0.2"

    put("0.0.10")
    for moment in ("update.zip", "new"):
        client.start()
        wait(lambda: (client.workplace() / moment).exists() or list(client.workplace().glob(".strontium-*.part")))  # noqa: B023
        client.kill()
        assert apps.read_build(client.app) == ours, "an interrupted update changed the app"
        print(f"OK: interrupted while it was updating ({moment})\n", flush=True)

    client.start()
    client.opened("0.0.10")
    now, config = apps.read_build(client.app), client.config()
    assert [now[k] for k in ("url", "cert", "fixed")] == [ours[k] for k in ("url", "cert", "fixed")], now
    assert config["token"]
    wait(lambda: client.config()["version"] == "0.0.10")  # saved once the window is there, which can take a slow Mac some seconds
    wait(lambda: not client.workplace().exists())
    if sys.platform == "darwin":
        subprocess.run(["codesign", "--verify", "--deep", "--strict", str(client.app)], check=True)
    client.kill()
    client.start()
    client.opened("0.0.10")
    client.kill()
    print("OK: updated, restarted, and still signed in at the same server\n", flush=True)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # the folder's name has letters that a Windows terminal may not know
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp, port = Path(tmp).resolve(), free_port()
        os.environ.update(STRONTIUM_HOME=str(tmp / "home"), STRONTIUM_DATA=str(tmp / "server"))
        address = f"https://localhost:{port}"
        server = subprocess.Popen([
            sys.executable, "-m", "strontium.server", "--host", "127.0.0.1", "--port", str(port), "--funnel-port", str(free_port()),
        ])  # fmt: skip
        try:
            found = wait(lambda: probe(address))
            client = CloudClient(address, found["cert"])
            token = client.post("/setup", cloud_name="Bond Local Cloud", username="ada", password=PASSWORD)["token"]
            client = CloudClient(address, found["cert"], token)
            saved = {"token": token, "user": client.get("/me")["id"], "home_url": address, "cert": found["cert"], "version": "0.0.1"}
            command = [sys.executable, str(ROOT / "build_client.py"), "--address", address, "--no-change", "--version", "0.0.1", "--yes"]
            subprocess.run([*command, "--publish"], check=True)
            assert [a["version"] for a in client.get("/apps") if a["system"] == apps.system_id()] == ["0.0.1"]
            made = build_client.OUT / (build_client.NAME + (".app" if sys.platform == "darwin" else ""))
            inside = [p for p in made.rglob("*") if p.name in ("fastapi", "uvicorn")]
            assert not inside, inside
            # The file that people install, unpacked by the system and not by our own code.
            for change in (False, True):
                folder = tmp / f"change-{change}"
                folder.mkdir()
                package = folder / "app.zip"
                client.download(f"/apps/{apps.system_id()}/download", package)
                (folder / "unpacked").mkdir()
                subprocess.run([*UNPACK[sys.platform], "app.zip", *([] if sys.platform == "linux" else ["-C", "unpacked"] if os.name == "nt" else ["unpacked"])], cwd=folder, check=True)
                app = folder / "unpacked" / made.name
                if sys.platform == "darwin":
                    subprocess.run(["codesign", "--verify", "--deep", "--strict", str(app)], check=True)
                if change:
                    apps.write_build(app, {**apps.read_build(app), "cert": None, "fixed": False})
                built = Client(folder, app, address, saved)
                try:
                    built.start()
                    built.opened("0.0.1")
                    print(f"The client {'with' if change else 'without'} Change server works.\n", flush=True)
                    built.kill()
                    if not change:
                        check_updates(folder, built, made, tmp / "server" / "apps")
                        apps.publish(tmp / "server" / "apps", package, apps.system_id(), apps.sign(package, apps.system_id(), "0.0.1", apps.signing_key()))
                finally:
                    built.kill()
        finally:
            server.terminate()
            server.wait(15)


if __name__ == "__main__":
    main()
