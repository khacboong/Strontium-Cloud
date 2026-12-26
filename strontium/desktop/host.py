"""Runs the server on this computer for people who host their cloud here."""

from __future__ import annotations

import os
import subprocess
import sys
import time

from strontium.client.api import ApiError, probe
from strontium.server.__main__ import default_data

from .config import config_dir

PORT = int(os.environ.get("STRONTIUM_PORT", "8765"))
ADDRESS = f"https://localhost:{PORT}"


class Host:
    def __init__(self):
        self.process: subprocess.Popen | None = None

    def start(self) -> dict:
        """Start the server if it isn't running yet, and wait until it answers. Call from a background thread."""
        try:
            return probe(ADDRESS)
        except ApiError:
            pass
        log = config_dir() / "server.log"
        command = [sys.executable, "-m", "strontium.server", "--port", str(PORT), "--funnel-port", str(PORT + 1), "--follow-stdin"]
        with log.open("wb") as out:
            self.process = subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=out, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )  # fmt: skip
        for _ in range(150):
            if self.process.poll() is not None:
                break
            try:
                return probe(ADDRESS)
            except ApiError:
                time.sleep(0.1)
        text = log.read_text("utf-8", "replace").strip()
        raise ApiError(0, "The server couldn't start. " + (text.splitlines()[-1] if text else ""), "no_server")

    def stop(self) -> None:
        if self.process and self.process.poll() is None:
            self.process.stdin.close()  # the server notices this and saves open documents before it stops
            try:
                self.process.wait(10)
            except subprocess.TimeoutExpired:
                self.process.kill()
        self.process = None

    @staticmethod
    def data_folder() -> str:
        return str(default_data())
