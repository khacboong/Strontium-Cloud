"""Runs the server on this computer for people who host their cloud here."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from collections import deque

from strontium.client.api import ApiError, probe
from strontium.server.__main__ import default_data

PORT = int(os.environ.get("STRONTIUM_PORT", "8765"))
ADDRESS = f"https://localhost:{PORT}"


class Host:
    def __init__(self):
        self.process: subprocess.Popen | None = None
        self.lines: deque[str] = deque(maxlen=50)

    def start(self) -> dict:
        """Start the server if it isn't running yet, and wait until it answers. Call from a background thread."""
        try:
            return probe(ADDRESS)
        except ApiError:
            pass
        command = [sys.executable, "-m", "strontium.server", "--port", str(PORT), "--funnel-port", str(PORT + 1), "--follow-stdin"]
        self.process = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
            env={**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )  # fmt: skip
        reader = threading.Thread(target=self._show, args=(self.process,), daemon=True)
        reader.start()
        for _ in range(150):
            if self.process.poll() is not None:
                break
            try:
                return probe(ADDRESS)
            except ApiError:
                time.sleep(0.1)
        reader.join(1)
        raise ApiError(0, "The server couldn't start. " + (self.lines[-1] if self.lines else ""), "no_server")

    def _show(self, process: subprocess.Popen) -> None:
        """Pass on what the server prints. It has to be read, or the server would stop when the pipe is full."""
        for line in process.stdout:
            self.lines.append(line.strip())
            if sys.stdout:  # there is none without a terminal on Windows
                print(f"[server] {line}", end="", flush=True)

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
