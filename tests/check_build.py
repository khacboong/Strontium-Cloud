"""Builds the client for real and starts it against a real server. Not part of pytest, because it takes minutes.

    python tests/check_build.py
"""

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from conftest import PASSWORD, free_port  # noqa: E402

import build_client  # noqa: E402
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


def program(made: Path) -> Path:
    if sys.platform == "darwin":
        return made / "Contents" / "MacOS" / build_client.NAME
    return made / (build_client.NAME + (".exe" if os.name == "nt" else ""))


def main() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp, port = Path(tmp), free_port()
        address = f"https://localhost:{port}"
        server = subprocess.Popen([
            sys.executable, "-m", "strontium.server", "--data", str(tmp / "server"), "--host", "127.0.0.1",
            "--port", str(port), "--funnel-port", str(free_port()),
        ])  # fmt: skip
        try:
            found = wait(lambda: probe(address))
            client = CloudClient(address, found["cert"])
            token = client.post("/setup", cloud_name="Bond Local Cloud", username="ada", password=PASSWORD)["token"]
            user = CloudClient(address, found["cert"], token).get("/me")["id"]
            for change in (False, True):
                subprocess.run(
                    [sys.executable, str(ROOT / "build_client.py"), "--address", address, "--change" if change else "--no-change", "--yes"], check=True
                )
                made = build_client.OUT / (build_client.NAME + (".app" if sys.platform == "darwin" else ""))
                inside = [p for p in made.rglob("*") if p.name in ("fastapi", "uvicorn")]
                assert not inside, inside
                settings = tmp / f"settings-{change}"
                settings.mkdir()
                # Signed in already, so a finished start means that the built app reached the server and opened its window.
                saved = {"token": token, "user": user, "home_url": address, "cert": found["cert"]}
                (settings / "settings.json").write_text(json.dumps(saved), "utf-8")
                log = settings / "client.log"
                app = subprocess.Popen([str(program(made))], env={**os.environ, "STRONTIUM_CONFIG": str(settings)})
                try:
                    wait(lambda: f"Signed in at {address}" in log.read_text("utf-8"))  # noqa: B023
                    time.sleep(3)
                    assert app.poll() is None, "the client stopped"
                    print(f"The client {'with' if change else 'without'} Change server works.", flush=True)
                finally:
                    print(log.read_text("utf-8") if log.exists() else "no log", flush=True)
                    app.kill()
                    app.wait()
        finally:
            server.terminate()
            server.wait(15)


if __name__ == "__main__":
    main()
