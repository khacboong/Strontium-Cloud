"""Funnel: reach the home cloud from anywhere through a tunnel the owner picks.

Tunnels point at a separate port that only listens on this computer. Everything
that arrives there is known to come from outside, whatever its headers say.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from collections import deque
from urllib.parse import urlsplit

from .db import Database
from .files import CloudError

ACCESS = ("home", "devices", "anyone")
PROVIDERS = {
    "tailscale": {
        "name": "Tailscale",
        "about": "Steady address and free for personal use. “My devices” stays inside your private Tailscale network.",
        "install": "https://tailscale.com/download",
        "program": "tailscale",
    },
    "cloudflare-quick": {
        "name": "Cloudflare quick tunnel",
        "about": "No account needed. The address changes every time the tunnel starts, so it suits trying things out.",
        "install": "https://developers.cloudflare.com/tunnel/downloads/",
        "program": "cloudflared",
    },
    "cloudflare": {
        "name": "Cloudflare Tunnel (your domain)",
        "about": "A steady address on a domain you manage at Cloudflare. Needs a tunnel token.",
        "install": "https://developers.cloudflare.com/tunnel/downloads/",
        "program": "cloudflared",
    },
    "ngrok": {
        "name": "ngrok",
        "about": "Quick to set up with a free account. The free plan has a small monthly data limit.",
        "install": "https://ngrok.com/download",
        "program": "ngrok",
    },
    "custom": {
        "name": "My own tunnel or proxy",
        "about": "You run the tunnel yourself and point it at the local Funnel port.",
        "install": "",
        "program": "",
    },
}
EXTRA_PATHS = [
    r"C:\Program Files\Tailscale", r"C:\Program Files (x86)\cloudflared", r"C:\Program Files\cloudflared",
    "/usr/local/bin", "/opt/homebrew/bin", "/usr/sbin", "/Applications/Tailscale.app/Contents/MacOS",
]  # fmt: skip
log = logging.getLogger("strontium")
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def find_program(name: str) -> str | None:
    return shutil.which(name) or shutil.which(name, path=os.pathsep.join(EXTRA_PATHS))


def clean_url(url: str) -> str:
    """Only a plain https origin is accepted."""
    parts = urlsplit(url.strip() if "://" in url else "https://" + url.strip())
    if parts.scheme != "https" or not re.fullmatch(r"[A-Za-z0-9.-]+(:\d{1,5})?", parts.netloc) or parts.path.strip("/"):
        raise CloudError(400, "The address must look like https://cloud.example.com", "bad_url")
    return f"https://{parts.netloc.lower()}"


class Funnel:
    def __init__(self, db: Database, port: int):
        self.db, self.port = db, port
        self.state = "off"  # off | starting | on | error
        self.message = ""
        self.url: str | None = None
        self._process: subprocess.Popen | None = None
        self._lock = threading.RLock()
        self._run = 0  # goes up on every start and stop, so old watcher threads know to quit
        self._undo: list[str] | None = None
        self._starting: threading.Thread | None = None  # Tailscale, while it is being asked

    @property
    def config(self) -> dict:
        saved = self.db.get_setting("funnel", {})
        return {"provider": "tailscale", "access": "home", "url": "", "token": "", **saved}

    @property
    def access(self) -> str:
        return self.config["access"]

    def describe(self) -> dict:
        config = self.config
        return {
            "provider": config["provider"], "access": config["access"], "custom_url": config["url"],
            "has_token": bool(config["token"]), "state": self.state, "message": self.message, "url": self.url,
            "local_port": self.port,
            "providers": [
                {"id": key, "name": p["name"], "about": p["about"], "install": p["install"],
                 "installed": not p["program"] or find_program(p["program"]) is not None}
                for key, p in PROVIDERS.items()
            ],
        }  # fmt: skip

    def configure(self, provider: str, access: str, url: str, token: str | None) -> None:
        if provider not in PROVIDERS or access not in ACCESS:
            raise CloudError(400, "Unknown Funnel setting.", "bad_funnel")
        old = self.config
        url = clean_url(url) if url.strip() else ""
        if token is None:
            token = old["token"] if old["provider"] == provider else ""
        token = token.strip()
        if token and not re.fullmatch(r"[A-Za-z0-9_=.+/-]{8,4096}", token):
            raise CloudError(400, "That token doesn't look right. Copy it again.", "bad_token")
        if access != "home":
            if provider in ("cloudflare", "custom") and not url:
                raise CloudError(400, "Enter the public address of the tunnel.", "need_url")
            if provider == "cloudflare" and not token:
                raise CloudError(400, "Enter the tunnel token from Cloudflare.", "need_token")
        self.stop()
        self.db.set_setting("funnel", {"provider": provider, "access": access, "url": url, "token": token})
        self.start()

    def start(self) -> None:
        with self._lock:
            config = self.config
            self._run += 1
            on = config["access"] != "home"
            self.state, self.message, self.url = "starting" if on else "off", "", None
            if on or self.db.get_setting("funnel_undo"):
                worker = threading.Thread(target=self._work, args=(config, self._run), daemon=True)
                if config["provider"] == "tailscale":
                    self._starting = worker
                worker.start()

    def stop(self, wait: bool = False) -> None:
        """Tailscale goes on by itself, so it has to be told. wait: also for a start that is still on its way."""
        with self._lock:
            was_on = self.state == "on"
            self._run += 1
            process, self._process = self._process, None
            undo, self._undo = self._undo, None
            self.state, self.message, self.url = "off", "", None
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(5)
            except subprocess.TimeoutExpired:
                process.kill()
        if undo:
            self._turn_off(undo)
        if wait and self._starting:
            self._starting.join(60)  # it notices that it isn't wanted any more, and turns itself off
        if was_on:
            log.info("Funnel is off.")

    def _turn_off(self, undo: list[str]) -> None:
        code, out = self._quick(undo)
        if code and "not exist" not in out:
            log.warning("Tailscale couldn't turn the tunnel off, so it is tried again at the next start. %s", out.strip()[-300:])
        else:
            self.db.set_setting("funnel_undo", None)

    # ---- the rest runs in a watcher thread ----------------------------------

    def _set(self, run: int, state: str, message: str = "", url: str | None = None) -> None:
        with self._lock:
            if run != self._run:
                return
            new = (state, url) != (self.state, self.url)
            self.state, self.message, self.url = state, message, url
        if new:
            log.info("Funnel is on: %s", url) if state == "on" else log.info("Funnel isn't working: %s", message)

    def _quick(self, command: list[str], timeout: float = 20) -> tuple[int, str]:
        try:
            done = subprocess.run(
                command, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL,
                creationflags=_NO_WINDOW, encoding="utf-8", errors="replace",
            )  # fmt: skip
            return done.returncode, done.stdout + done.stderr
        except subprocess.TimeoutExpired as e:
            parts = [p.decode("utf-8", "replace") if isinstance(p, bytes) else p or "" for p in (e.stdout, e.stderr)]
            return 1, "".join(parts)
        except OSError as e:
            return 1, str(e)

    def _work(self, config: dict, run: int) -> None:
        provider = config["provider"]
        left = self.db.get_setting("funnel_undo")  # the program was stopped by force, so the tunnel is still there
        if left:
            self._turn_off(left)
        if config["access"] == "home":
            return
        if provider == "custom":
            self._set(run, "on", url=config["url"])
            return
        info = PROVIDERS[provider]
        program = find_program(info["program"])
        if program is None:
            self._set(run, "error", f"{info['name']} isn't installed on the home computer. Get it from {info['install']}")
            return
        if provider == "tailscale":
            self._tailscale(program, config, run)
            return
        delay = 2.0
        while run == self._run:
            began = time.monotonic()
            self._watch_process(program, config, run)
            if run != self._run:
                return
            delay = 2.0 if time.monotonic() - began > 120 else min(delay * 2, 300)
            time.sleep(delay)

    def _tailscale(self, program: str, config: dict, run: int) -> None:
        code, out = self._quick([program, "status", "--json"])
        try:
            status = json.loads(out[out.index("{") : out.rindex("}") + 1])
            host = status["Self"]["DNSName"].rstrip(".")
        except (ValueError, KeyError, TypeError):
            status, host = {}, ""
        if code or status.get("BackendState") != "Running" or not host:
            self._set(run, "error", "Tailscale isn't signed in on the home computer. Open Tailscale, sign in and try again.")
            return
        verb = "serve" if config["access"] == "devices" else "funnel"
        port = self._free_tailscale_port(program)
        if port is None:
            self._set(run, "error", "Tailscale is already sharing something else on ports 443, 8443 and 10000.")
            return
        flags = ["--yes", f"--https={port}"]
        target = f"http://127.0.0.1:{self.port}"
        undo = [program, verb, *flags, "off"]
        self.db.set_setting("funnel_undo", undo)
        code, out = self._quick([program, verb, "--bg", *flags, target], timeout=40)
        if code:
            link = re.search(r"https://login\.tailscale\.com/\S+", out)
            hint = f"Turn it on for your Tailscale network first: {link[0]}" if link else out.strip()[-300:]
            self._set(run, "error", hint or "Tailscale couldn't start the tunnel.")
            return
        with self._lock:
            current = run == self._run
            if current:
                self._undo = undo
        if current:
            self._set(run, "on", url=f"https://{host}" + ("" if port == 443 else f":{port}"))
        else:
            self._turn_off(undo)

    def _free_tailscale_port(self, program: str) -> int | None:
        """Don't take over a port the owner already uses for something else."""
        _, out = self._quick([program, "serve", "status", "--json"])
        try:
            web = json.loads(out).get("Web") or {}
        except (ValueError, AttributeError):
            web = {}
        ours = f"http://127.0.0.1:{self.port}"
        for port in (443, 8443, 10000):
            targets = [
                h.get("Proxy") for key, site in web.items() if key.endswith(f":{port}")
                for h in (site.get("Handlers") or {}).values()
            ]  # fmt: skip
            if all(t == ours for t in targets):
                return port
        return None

    def _watch_process(self, program: str, config: dict, run: int) -> None:
        env, target = dict(os.environ), f"http://127.0.0.1:{self.port}"
        # Tokens go in the environment, because other users can read command lines.
        if config["provider"] == "cloudflare-quick":
            command = [program, "tunnel", "--no-autoupdate", "--url", target]
        elif config["provider"] == "cloudflare":
            command = [program, "tunnel", "--no-autoupdate", "run"]
            env["TUNNEL_TOKEN"] = config["token"]
        else:
            command = [program, "http", str(self.port), "--log=stdout", "--log-format=json"]
            if config["url"]:
                command.append(f"--url={config['url']}")
            if config["token"]:
                env["NGROK_AUTHTOKEN"] = config["token"]
        try:
            process = subprocess.Popen(
                command, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace", creationflags=_NO_WINDOW,
            )  # fmt: skip
        except OSError as e:
            self._set(run, "error", str(e))
            return
        with self._lock:
            if run != self._run:
                process.kill()
                return
            self._process = process
        tail: deque[str] = deque(maxlen=5)
        for line in process.stdout:
            tail.append(line.strip())
            url = self._url_from(config, line)
            if url:
                self._set(run, "on", url=url)
        process.wait()
        self._set(run, "error", "The tunnel stopped and will be tried again. " + " ".join(tail)[-300:])

    @staticmethod
    def _url_from(config: dict, line: str) -> str | None:
        if config["provider"] == "cloudflare-quick":
            found = re.search(r"https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com", line)
            return found[0] if found else None
        if config["provider"] == "cloudflare":
            return config["url"] if "Registered tunnel connection" in line else None
        try:
            entry = json.loads(line)
        except ValueError:
            return None
        if isinstance(entry, dict) and entry.get("msg") == "started tunnel":
            return entry.get("url")
        return None
