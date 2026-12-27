"""Sign-ins with Google or Microsoft that are under way."""

from __future__ import annotations

import threading
from dataclasses import dataclass

from . import security
from .db import now
from .files import CloudError

MAX_FLOWS = 500


@dataclass
class Flow:
    provider: str
    return_to: str
    challenge: str  # the SHA-256 of the secret that the device keeps
    callback: str
    verifier: str  # the same idea between this server and the provider
    nonce: str
    link_user: str | None
    invite: str
    until: float
    subject: str = ""
    email: str = ""
    name: str = ""
    problem: str = ""


class Flows:
    """Sign-ins that are under way. They are forgotten when the server stops."""

    def __init__(self):
        self.lock = threading.Lock()
        self.items: dict[str, Flow] = {}  # by the hash of the state, and after the provider's answer by that of the ticket

    def put(self, flow: Flow) -> str:
        secret = security.new_token()
        with self.lock:
            self.items = {k: f for k, f in self.items.items() if f.until > now()}
            if len(self.items) >= MAX_FLOWS:
                raise CloudError(429, "Too many people are signing in right now. Try again in a few minutes.", "throttled")
            self.items[security.digest(secret)] = flow
        return secret

    def take(self, secret: str) -> Flow | None:
        with self.lock:
            flow = self.items.pop(security.digest(secret), None)
        return flow if flow and flow.until > now() else None

    def back(self, secret: str, flow: Flow) -> None:
        with self.lock:
            self.items[security.digest(secret)] = flow
