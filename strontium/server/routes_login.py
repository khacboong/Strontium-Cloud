"""Signing in with Google or Microsoft.

The browser goes to the provider and comes back to this server with a code, which the server itself
exchanges for the person's identity. The device that started gets a ticket through a redirect to its
own address, and can only use it together with a secret that never left it. So nobody can send someone
else a sign-in link and end up in their account.

Someone is recognised by the provider's own id for them. A matching email address opens nothing.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import re
import sqlite3
from html import escape
from urllib.parse import urlencode, urlsplit

import httpx
from fastapi import APIRouter, Body, Depends, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field

from . import security
from .context import (
    Cloud,
    User,
    authenticate,
    client_ip,
    cloud_of,
    current_user,
    need_open,
    owner_only,
    via_funnel,
)
from .db import new_id, now
from .files import CloudError, not_found
from .logins import Flow
from .routes_accounts import (
    MAX_WAITING,
    NO_PASSWORD,
    add_user,
    ask_code,
    check_second_factor,
    need_code,
    signed_in,
    signup_mode,
    start_session,
)

router = APIRouter(prefix="/api")
log = logging.getLogger("strontium")
MINUTES = 10  # for one sign-in, from the click to the end
PROVIDERS = {
    "google": {
        "name": "Google", "authorize": "https://accounts.google.com/o/oauth2/v2/auth", "token": "https://oauth2.googleapis.com/token",
    },
    "microsoft": {
        "name": "Microsoft", "authorize": "https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
        "token": "https://login.microsoftonline.com/common/oauth2/v2.0/token",
    },
}  # fmt: skip


def settings_of(cloud: Cloud, provider: str) -> dict | None:
    saved = cloud.db.get_setting("providers", {}).get(provider)
    return saved if saved and provider in PROVIDERS else None


def base_url(request: Request) -> str | None:
    """Where the provider may send people back to. Both accept only localhost and names with real HTTPS, not a home address."""
    cloud = cloud_of(request)
    if not via_funnel(request) and client_ip(request) in ("127.0.0.1", "::1"):
        return f"http://localhost:{cloud.port}"
    return cloud.funnel.url


def offered(request: Request) -> list[str]:
    """The buttons on the sign-in page. None until the owner has set them up."""
    if base_url(request) is None:
        return []
    return [p for p in PROVIDERS if settings_of(cloud_of(request), p)]


def check_return(request: Request, address: str) -> str:
    """Only this cloud's own pages, or an app on the same computer as the browser. Anywhere else could steal the ticket."""
    cloud, parts = cloud_of(request), urlsplit(address)
    if parts.scheme == "http" and parts.hostname == "127.0.0.1" and parts.port and parts.path == "/" and not (parts.query or parts.fragment or parts.username):
        return address
    own = [cloud.lan_url, cloud.funnel.url] + [f"{s}://{h}:{cloud.port}" for s in ("http", "https") for h in ("localhost", "127.0.0.1")]
    if address.rstrip("/") not in [o.rstrip("/") for o in own if o]:
        raise CloudError(400, f"Open your cloud at {cloud.funnel.url or cloud.lan_url} to sign in this way.", "bad_address")
    return address.rstrip("/") + "/"


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


class StartBody(BaseModel):
    return_to: str = Field(max_length=300)
    challenge: str = Field(pattern=r"^[0-9a-f]{64}$")
    invite: str = Field("", max_length=100)
    link: bool = False


@router.post("/auth/{provider}/start")
def start(provider: str, body: StartBody, request: Request) -> dict:
    """Returns the provider's page that the browser has to open."""
    cloud = cloud_of(request)
    saved, base = settings_of(cloud, provider), base_url(request)
    if saved is None:
        raise not_found()
    if base is None:
        raise CloudError(409, "This needs a Funnel address, because Google and Microsoft don't accept a home network address.", "no_address")
    me = authenticate(request) if body.link else None
    if me is None:
        need_open(request)
    else:
        need_code(cloud, me)
    key = f"provider {client_ip(request)}"
    cloud.throttle_check(key)
    cloud.wide_throttle.fail(key)
    verifier, nonce = security.new_token(), security.new_token()
    flow = Flow(
        provider, check_return(request, body.return_to), body.challenge, f"{base.rstrip('/')}/api/auth/{provider}/callback",
        verifier, nonce, me.id if me else None, body.invite, now() + MINUTES * 60,
    )  # fmt: skip
    query = {
        "client_id": saved["id"], "response_type": "code", "redirect_uri": flow.callback, "scope": "openid email profile",
        "state": cloud.logins.put(flow), "nonce": nonce, "prompt": "select_account",
        "code_challenge": b64(hashlib.sha256(verifier.encode()).digest()), "code_challenge_method": "S256",
    }  # fmt: skip
    return {"url": f"{PROVIDERS[provider]['authorize']}?{urlencode(query)}"}


def ask_provider(provider: str, saved: dict, **body) -> dict:
    form = {"client_id": saved["id"], "client_secret": saved["secret"], "grant_type": "authorization_code", **body}
    return httpx.post(PROVIDERS[provider]["token"], data=form, timeout=15, headers={"Accept": "application/json"}).json()


def read_identity(flow: Flow, client_id: str, token: str) -> None:
    """The token came straight from the provider over HTTPS in answer to our own request, which proves where it is from.

    OpenID Connect allows leaving out the signature check for that reason (Core 1.0, 3.1.3.7). The rest is checked.
    """
    part = token.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    audience = claims["aud"] if isinstance(claims["aud"], list) else [claims["aud"]]
    if audience != [client_id] or claims["nonce"] != flow.nonce or float(claims["exp"]) < now() - 60:
        raise ValueError("the token is for something else")
    if flow.provider == "google":
        if claims["iss"] not in ("https://accounts.google.com", "accounts.google.com"):
            raise ValueError("wrong issuer")
        flow.subject = str(claims["sub"])
    else:
        tenant = str(claims["tid"])
        if not re.fullmatch(r"[0-9a-fA-F-]{36}", tenant) or claims["iss"] != f"https://login.microsoftonline.com/{tenant}/v2.0":
            raise ValueError("wrong issuer")
        flow.subject = f"{tenant}/{claims['oid']}"
    flow.email = str(claims.get("email") or claims.get("preferred_username") or "")[:200]
    flow.name = str(claims.get("name") or "")[:80]


@router.get("/auth/{provider}/callback")
def callback(provider: str, request: Request, state: str = "", code: str = "", error: str = "") -> Response:
    """The provider sends the browser here. The address holds a code that works once and only for this server."""
    cloud = cloud_of(request)
    flow = cloud.logins.take(state)
    if flow is None or flow.provider != provider:
        return HTMLResponse(page("This took too long", "Close this page and try to sign in again."), 400)
    name, saved = PROVIDERS[provider]["name"], settings_of(cloud, provider)
    if not code or saved is None:
        flow.problem = f"Signing in with {name} was cancelled."
        if error and error != "access_denied":
            log.warning("%s refused a sign-in: %s", name, re.sub(r"\W+", " ", error)[:80])
            flow.problem = f"{name} didn't allow this sign-in."
    else:
        try:
            answer = ask_provider(provider, saved, code=code, redirect_uri=flow.callback, code_verifier=flow.verifier)
            if "id_token" not in answer:
                log.warning("%s refused a sign-in: %s", name, re.sub(r"\W+", " ", str(answer.get("error")))[:80])
                wrong = answer.get("error") in ("invalid_client", "unauthorized_client")
                flow.problem = f"The {name} sign-in of this cloud isn't set up correctly. Tell its owner." if wrong else f"{name} didn't confirm who you are. Try again."
            else:
                read_identity(flow, saved["id"], answer["id_token"])
        except httpx.HTTPError:
            flow.problem = f"This cloud can't reach {name} right now. Try again later."
        except (ValueError, KeyError, IndexError, TypeError, AttributeError, binascii.Error):
            log.warning("%s gave an answer that can't be used", name)
            flow.problem = f"{name} didn't confirm who you are. Try again."
    flow.until = now() + 300
    ticket = cloud.logins.put(flow)
    app = urlsplit(flow.return_to).port != cloud.port and urlsplit(flow.return_to).hostname == "127.0.0.1"
    return RedirectResponse(f"{flow.return_to}{'?' if app else '#'}login={ticket}", 303)


def page(title: str, text: str) -> str:
    return f'<!doctype html><meta charset="utf-8"><title>{escape(title)}</title><h1>{escape(title)}</h1><p>{escape(text)}</p>'


class FinishBody(BaseModel):
    ticket: str = Field(max_length=200)
    secret: str = Field(max_length=200)
    code: str = Field("", max_length=100)
    device: str = Field("", max_length=200)


@router.post("/auth/finish")
def finish(body: FinishBody, request: Request, response: Response) -> dict:
    """The device that started trades its ticket and its secret for a sign-in."""
    cloud, key = cloud_of(request), f"guess {client_ip(request)}"
    cloud.throttle_check(key)
    flow = cloud.logins.take(body.ticket)
    if flow is None or hashlib.sha256(body.secret.encode()).hexdigest() != flow.challenge:
        cloud.throttle.fail(key)
        raise CloudError(400, "This sign-in took too long, or was started on another device. Try again.", "bad_ticket")
    if flow.problem:
        raise CloudError(400, flow.problem, "provider")
    if flow.link_user:
        return link(cloud, flow, authenticate(request))
    need_open(request)
    known = cloud.db.one("SELECT * FROM identities WHERE provider=? AND subject=?", flow.provider, flow.subject)
    if known is None:
        return newcomer(cloud, flow, body, request, response)
    if known["user_id"] is None:
        raise CloudError(403, "The owner hasn't approved your account yet. Try again later.", "waiting")
    user = cloud.db.one("SELECT * FROM users WHERE id=?", known["user_id"])
    if user["disabled"]:
        raise CloudError(403, "The owner has turned off this account.", "disabled")
    # The provider doesn't reliably say if it asked for a second factor, so our own rules stay as they are.
    if user["totp_on"]:
        guess = f"code {user['id']}"
        cloud.throttle_check(guess)
        if not body.code.strip():
            asked = ask_code(cloud, user["id"])
            flow.until = now() + MINUTES * 60  # an email can take a while
            cloud.logins.back(body.ticket, flow)
            raise asked
        if not check_second_factor(cloud, user["id"], body.code):
            cloud.throttle.fail(guess)
            cloud.logins.back(body.ticket, flow)
            raise CloudError(401, "That code is wrong or was already used.", "wrong_code")
        cloud.throttle.clear(guess)
    elif via_funnel(request) and cloud.db.get_setting("outside_needs_2fa", False):
        raise CloudError(403, "Turn on two-factor login from home before signing in from outside.", "need_2fa")
    return enter(cloud, user["id"], body, request, response)


def enter(cloud: Cloud, user_id: str, body: FinishBody, request: Request, response: Response) -> dict:
    token = start_session(cloud, user_id, body.device, not via_funnel(request))
    session = cloud.db.one("SELECT id FROM sessions WHERE token_hash=?", security.digest(token))
    cloud.confirmed[session["id"]] = now()
    return signed_in(request, response, token)


def free_username(cloud: Cloud, email: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9._-]", "", email.split("@")[0])[:24]
    stem = stem if len(stem) > 1 else "user"
    taken = "SELECT 1 FROM users WHERE username=? UNION SELECT 1 FROM signups WHERE username=?"
    name, number = stem, 1
    while cloud.db.one(taken, name, name):
        number += 1
        name = f"{stem}{number}"
    return name


def remember(c: sqlite3.Connection, flow: Flow, user_id: str | None, signup_id: str | None) -> None:
    c.execute("INSERT INTO identities VALUES (?,?,?,?,?,?)", (flow.provider, flow.subject, user_id, signup_id, flow.email, now()))


def newcomer(cloud: Cloud, flow: Flow, body: FinishBody, request: Request, response: Response) -> dict:
    """Nobody here has connected this Google or Microsoft account. The same rules as for any new account."""
    mode, name = signup_mode(request), PROVIDERS[flow.provider]["name"]
    if flow.invite:
        with cloud.db.tx() as c:
            invite = cloud.db.one("SELECT * FROM invites WHERE code=?", security.clean_code(flow.invite))
            if invite is None or invite["uses"] >= invite["max_uses"] or (invite["expires_at"] or 1e18) < now():
                cloud.throttle.fail(f"guess {client_ip(request)}")
                raise CloudError(404, "That invite code is wrong, used up or expired.", "bad_invite")
            user_id = add_user(cloud, free_username(cloud, flow.email), NO_PASSWORD, flow.name, "member", invite["quota"])
            c.execute("UPDATE invites SET uses=uses+1 WHERE id=?", (invite["id"],))
            remember(c, flow, user_id, None)
        return enter(cloud, user_id, body, request, response)
    if mode == "off":
        raise CloudError(
            403, f"No account here is connected to this {name} account. If you have one, sign in with your password and connect "
            f"{name} in Settings. Otherwise ask the owner for an invite.", "signup_off",
        )  # fmt: skip
    if cloud.wide_throttle.blocked("signup"):
        raise CloudError(429, "Too many new accounts at once. Wait five minutes and try again.", "throttled")
    cloud.wide_throttle.fail("signup")
    with cloud.db.tx() as c:
        username = free_username(cloud, flow.email)
        if mode == "open":
            user_id = add_user(cloud, username, NO_PASSWORD, flow.name, "member", cloud.db.get_setting("standard_quota"))
            remember(c, flow, user_id, None)
        else:
            if cloud.db.one("SELECT COUNT(*) AS n FROM signups")["n"] >= MAX_WAITING:
                raise CloudError(429, "Too many people are waiting for approval. Ask the owner for an invite.", "full")
            signup_id = new_id()
            c.execute("INSERT INTO signups VALUES (?,?,?,?,?,?)", (signup_id, username, flow.name.strip() or username, NO_PASSWORD, via_funnel(request), now()))
            remember(c, flow, None, signup_id)
            return {"waiting": True}
    return enter(cloud, user_id, body, request, response)


# ---- connecting an account that exists -------------------------------------------------


def link(cloud: Cloud, flow: Flow, me: User) -> dict:
    if me.id != flow.link_user:
        raise CloudError(403, "Someone else is signed in now. Try again.", "bad_ticket")
    name = PROVIDERS[flow.provider]["name"]
    with cloud.db.tx() as c:
        known = cloud.db.one("SELECT * FROM identities WHERE provider=? AND subject=?", flow.provider, flow.subject)
        if known and known["user_id"] is None:  # they had asked for a new account with it by mistake
            c.execute("DELETE FROM signups WHERE id=?", (known["signup_id"],))
        elif known and known["user_id"] != me.id:
            raise CloudError(409, f"This {name} account already belongs to someone else here.", "exists")
        c.execute("DELETE FROM identities WHERE provider=? AND user_id=?", (flow.provider, me.id))
        remember(c, flow, me.id, None)
    cloud.confirmed[me.session_id] = now()
    return {"linked": flow.provider}


@router.get("/me/providers")
def my_providers(request: Request, me: User = Depends(current_user)) -> dict:
    cloud = cloud_of(request)
    mine = {r["provider"]: r["email"] for r in cloud.db.all("SELECT provider, email FROM identities WHERE user_id=?", me.id)}
    ready, here = [p for p in PROVIDERS if settings_of(cloud, p)], offered(request)
    return {
        "has_password": me.row["password_hash"] != NO_PASSWORD,
        "providers": [{"id": p, "name": PROVIDERS[p]["name"], "email": mine.get(p), "here": p in here} for p in PROVIDERS if p in ready or p in mine],
    }  # fmt: skip


@router.delete("/me/providers/{provider}")
def unlink(provider: str, request: Request, me: User = Depends(current_user)) -> dict:
    cloud = cloud_of(request)
    need_code(cloud, me)
    with cloud.db.tx() as c:
        count = cloud.db.one("SELECT COUNT(*) AS n FROM identities WHERE user_id=? AND provider<>?", me.id, provider)["n"]
        if me.row["password_hash"] == NO_PASSWORD and not count:
            raise CloudError(409, "Set a password first, or you couldn't sign in any more.", "last_way")
        c.execute("DELETE FROM identities WHERE user_id=? AND provider=?", (me.id, provider))
    return {"ok": True}


# ---- the owner's setup -------------------------------------------------------------------


@router.get("/admin/providers")
def get_providers(request: Request, me: User = Depends(owner_only)) -> dict:
    """The secrets stay here. The page only learns that there is one."""
    cloud = cloud_of(request)
    bases = [f"http://localhost:{cloud.port}"] + ([cloud.funnel.url.rstrip("/")] if cloud.funnel.url else [])
    listed = []
    for provider, about in PROVIDERS.items():
        saved = settings_of(cloud, provider)
        listed.append({
            "id": provider, "name": about["name"], "on": saved is not None, "client_id": saved["id"] if saved else "",
            "addresses": [f"{b}/api/auth/{provider}/callback" for b in bases],
        })  # fmt: skip
    return {"providers": listed, "outside": cloud.funnel.url}


@router.put("/admin/providers/{provider}")
def set_provider(
    provider: str, request: Request, client_id: str = Body(embed=True, max_length=300),
    secret: str = Body("", embed=True, max_length=300), me: User = Depends(owner_only),
) -> dict:  # fmt: skip
    """Turn the button on, after asking the provider if the ID and the secret belong together."""
    if provider not in PROVIDERS:
        raise not_found()
    cloud, name = cloud_of(request), PROVIDERS[provider]["name"]
    old = settings_of(cloud, provider)
    secret = secret.strip() or (old["secret"] if old and old["id"] == client_id.strip() else "")
    new = {"id": client_id.strip(), "secret": secret}
    if not new["id"] or not secret:
        raise CloudError(400, "Paste both the ID and the secret.", "bad_request")
    try:
        answer = ask_provider(provider, new, code="check", redirect_uri=f"http://localhost:{cloud.port}/api/auth/{provider}/callback", code_verifier="x" * 43)
    except (httpx.HTTPError, ValueError) as e:
        raise CloudError(502, f"This computer can't reach {name} right now, so the ID and secret couldn't be checked.", "offline") from e
    if answer.get("error") in ("invalid_client", "unauthorized_client"):
        raise CloudError(400, f"{name} doesn't accept this ID and secret. Copy both again.", "bad_client")
    with cloud.db.tx():
        cloud.db.set_setting("providers", {**cloud.db.get_setting("providers", {}), provider: new})
    return {"ok": True}


@router.delete("/admin/providers/{provider}")
def remove_provider(provider: str, request: Request, me: User = Depends(owner_only)) -> dict:
    cloud = cloud_of(request)
    with cloud.db.tx():
        cloud.db.set_setting("providers", {k: v for k, v in cloud.db.get_setting("providers", {}).items() if k != provider})
    return {"ok": True}
