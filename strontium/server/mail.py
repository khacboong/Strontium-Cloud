"""Sending email through the owner's mail account, and the sign-in codes that go out with it."""

from __future__ import annotations

import logging
import re
import secrets
import smtplib
import ssl
import threading
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

import certifi

from . import security
from .db import Database, now
from .files import CloudError

log = logging.getLogger("strontium")
MINUTES = 10  # that a code works
TRIES = 5  # wrong codes before all codes of that person stop working
PAUSE = 30  # seconds before another code is sent
ADDRESS = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+")


def check_address(text: str) -> str:
    text = text.strip()
    if len(text) > 254 or not ADDRESS.fullmatch(text):
        raise CloudError(400, "That isn't a full email address.", "bad_email")
    return text


def tls_context() -> ssl.SSLContext:
    context = ssl.create_default_context()
    context.load_verify_locations(certifi.where())  # Python on a Mac often comes without any
    return context


def send(account: dict, to: str, name: str, subject: str, text: str) -> None:
    """Always encrypted, and only to a mail server with a valid certificate. Errors never contain the password or the address."""
    message = EmailMessage()
    message["From"] = formataddr((" ".join(name.split()), account["sender"]))
    message["To"] = to
    message["Subject"] = " ".join(subject.split())
    message["Date"] = formatdate()
    message["Message-ID"] = make_msgid(domain=account["sender"].split("@")[1])
    message["Auto-Submitted"] = "auto-generated"
    message.set_content(text)
    host, port = account["host"], account["port"]
    # The name given here would otherwise be the one of this computer.
    common = {"timeout": 15, "local_hostname": "localhost"}
    try:
        if port == 465:
            server = smtplib.SMTP_SSL(host, port, context=tls_context(), **common)
        else:
            server = smtplib.SMTP(host, port, **common)
        with server:
            if port != 465:
                server.starttls(context=tls_context())
            server.login(account["username"], account["password"])
            server.send_message(message)
    except smtplib.SMTPAuthenticationError:
        problem = "The mail server doesn't accept this username and password. Gmail needs an app password, not your normal one."
    except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError):
        problem = "The mail server refused this email. Check the sender address."
    except smtplib.SMTPNotSupportedError:
        problem = "This mail server doesn't offer an encrypted sign-in on this port. Try 587 or 465."
    except ssl.SSLError:
        problem = "There is no safe connection to this mail server. Check its name, and try port 587 or 465."
    except (OSError, smtplib.SMTPException, UnicodeError):
        problem = "The mail server can't be reached. Check its name and the port."
    else:
        return
    log.warning("An email couldn't be sent. %s", problem)
    raise CloudError(400, problem, "mail")


@dataclass
class Sent:
    code_hash: str
    until: float


class MailCodes:
    """Codes that were sent and not used yet. They are forgotten when the server stops."""

    def __init__(self, db: Database):
        self.db = db
        self.lock = threading.Lock()
        self.sent: dict[str, list[Sent]] = {}  # by person
        self.wrong: dict[str, int] = {}
        self.each = security.Throttle(limit=10, window=3600)
        self.all = security.Throttle(limit=100, window=3600)

    @property
    def account(self) -> dict | None:
        return self.db.get_setting("mail")

    def address(self, user_id: str) -> str | None:
        """Where someone gets their codes, if they chose email over an authenticator app."""
        row = self.db.one("SELECT email FROM mail_codes WHERE user_id=?", user_id)
        return row["email"] if row else None

    def new(self, user_id: str, to: str, setup: bool = False) -> str:
        """Email a code. Returns what to tell the person. A setup code only proves that the address is theirs."""
        person, user_id = user_id, f"{user_id} setup" if setup else user_id
        account, name = self.account, self.db.get_setting("name", "Strontium Cloud")
        if account is None:
            raise CloudError(409, "This cloud can't send email right now. Tell its owner.", "mail")
        with self.lock:
            latest = max((s.until for s in self.sent.get(user_id, ())), default=0) - MINUTES * 60
            if latest > now() - PAUSE:
                return f"A code was just sent to {hidden(to)}. If it doesn't arrive, wait half a minute and ask for a new one."
            if self.each.blocked(person) or self.all.blocked("all"):
                raise CloudError(429, "Too many codes were sent. Use the last one, or wait an hour.", "throttled")
            self.each.fail(person)
            self.all.fail("all")
            code = f"{secrets.randbelow(10**6):06}"
            entry = Sent(security.digest(f"{user_id} {code}"), now() + MINUTES * 60)
            if not self._valid(user_id):
                self.wrong.pop(user_id, None)
            self.sent[user_id] = [*self._valid(user_id), entry]  # an email can be slow, so older codes still work
        text = (
            f"Your code for {name} is:\n\n{code}\n\nIt works once, for {MINUTES} minutes. Don't give it to anyone.\n\n"
            "If you didn't ask for it, someone else may know your password or use one of your devices. Change your password."
        )
        try:
            send(account, to, name, f"Your code for {name}", text)
        except CloudError:
            with self.lock:
                self.sent[user_id] = [s for s in self.sent.get(user_id, []) if s is not entry]
            raise
        return f"We sent a code to {hidden(to)}. Look in the spam folder too."

    def _valid(self, user_id: str) -> list[Sent]:
        return [s for s in self.sent.get(user_id, ()) if s.until > now()]

    def check(self, user_id: str, code: str, setup: bool = False) -> bool:
        user_id = f"{user_id} setup" if setup else user_id
        wanted = security.digest(f"{user_id} {''.join(code.split())}")
        with self.lock:
            if any(secrets.compare_digest(s.code_hash, wanted) for s in self._valid(user_id)):
                self._forget(user_id)
                return True
            self.wrong[user_id] = self.wrong.get(user_id, 0) + 1
            if self.wrong[user_id] >= TRIES:
                self._forget(user_id)
            return False

    def _forget(self, user_id: str) -> None:
        self.sent.pop(user_id, None)
        self.wrong.pop(user_id, None)

    def drop(self, user_id: str, setup: bool = False) -> None:
        with self.lock:
            self._forget(f"{user_id} setup")
            if not setup:
                self._forget(user_id)


def hidden(address: str) -> str:
    """b•••@example.com. Someone who only knows the password shouldn't learn the address."""
    name, _, domain = address.partition("@")
    return f"{name[0]}•••@{domain}"
