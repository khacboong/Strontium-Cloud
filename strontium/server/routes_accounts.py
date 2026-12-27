"""Signing in, profiles, and everything the owner manages."""

from __future__ import annotations

import io
import re
import sqlite3
import time
from typing import Literal

import pyotp
import qrcode
from fastapi import APIRouter, Body, Depends, File, Request, Response, UploadFile
from PIL import Image, ImageOps
from pydantic import BaseModel, Field

from strontium import __version__

from . import security
from .context import (
    COOKIE,
    SESSION_DAYS,
    Cloud,
    User,
    client_ip,
    cloud_of,
    current_user,
    need_open,
    owner_only,
    via_funnel,
)  # fmt: skip
from .db import new_id, now
from .files import CloudError, not_found
from .mail import check_address, send

router = APIRouter(prefix="/api")
WEAK = {"password", "passwort", "strontium", "qwertyuiop", "1234567890", "0123456789", "iloveyou12", "letmein123"}
NO_PASSWORD = "!"  # signs in with Google or Microsoft only. No password matches it.
MAX_WAITING = 50  # people who wait for approval, so that nobody can fill the list without end


def check_password_rules(password: str, username: str = "") -> None:
    if len(password) < 10:
        raise CloudError(400, "Use a password with at least 10 characters.", "weak_password")
    low = password.lower()
    if low in WEAK or len(set(low)) < 5 or (username and low.startswith(username.lower()) and len(low) < len(username) + 6):
        raise CloudError(400, "That password is too easy to guess.", "weak_password")
    if len(password) > 1000:
        raise CloudError(400, "That password is too long.", "weak_password")


def check_new_account(username: str, password: str) -> str:
    username = username.strip()
    if not re.fullmatch(r"[A-Za-z0-9._-]{2,32}", username):
        raise CloudError(400, "Usernames have 2 to 32 letters, digits, dots, dashes or underscores.", "bad_username")
    check_password_rules(password, username)
    return username


def create_user(cloud: Cloud, username: str, password: str, display_name: str, role: str, quota: int | None) -> str:
    username = check_new_account(username, password)
    return add_user(cloud, username, security.hash_password(password), display_name, role, quota)


def add_user(cloud: Cloud, username: str, password_hash: str, display_name: str, role: str, quota: int | None) -> str:
    with cloud.db.tx() as c:
        user_id = new_id()
        try:
            c.execute(
                "INSERT INTO users(id,username,display_name,password_hash,role,created_at) VALUES (?,?,?,?,?,?)",
                (user_id, username, display_name.strip()[:80] or username, password_hash, role, now()),
            )
        except sqlite3.IntegrityError as e:
            raise CloudError(409, "That username is taken.", "exists") from e
        cloud.files.create_drive("My files", "personal", user_id, quota)
    return user_id


def start_session(
    cloud: Cloud, user_id: str, device: str, trusted: bool, kind: str = "login", token: str | None = None
) -> str:
    token = token or security.new_token()
    expires = now() + SESSION_DAYS * 86400 if kind == "login" else None
    with cloud.db.tx() as c:
        c.execute(
            "INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?)",
            (new_id(), security.digest(token), user_id, kind, device.strip()[:80] or "Unknown device", trusted, now(), now(), expires),
        )
    return token


def signed_in(request: Request, response: Response, token: str) -> dict:
    """Browsers get an HttpOnly cookie, so page scripts never see the token."""
    if request.headers.get("x-strontium") == "1":
        response.set_cookie(
            COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True, samesite="strict",
            secure=via_funnel(request) or request.url.scheme == "https",
        )  # fmt: skip
        return {"ok": True}
    return {"token": token}


def profile(cloud: Cloud, user_id: str) -> dict:
    u = cloud.db.one("SELECT * FROM users WHERE id=?", user_id)
    drive = cloud.db.one("SELECT * FROM drives WHERE owner_id=? AND kind='personal'", user_id)
    return {
        "id": u["id"], "username": u["username"], "display_name": u["display_name"], "role": u["role"],
        "disabled": bool(u["disabled"]), "two_factor": bool(u["totp_on"]), "has_avatar": u["avatar"] is not None,
        "created_at": u["created_at"], "drive_id": drive["id"], "root_id": cloud.files.root_of(drive["id"]),
        "quota": drive["quota"], "used": cloud.files.drive_used(drive["id"]),
    }  # fmt: skip


# ---- signing in -------------------------------------------------------------


@router.get("/info")
def info(request: Request) -> dict:
    from .routes_login import offered

    cloud = cloud_of(request)
    return {
        "app": "strontium-cloud", "version": __version__, "name": cloud.db.get_setting("name", "Strontium Cloud"),
        "needs_setup": cloud.db.one("SELECT 1 FROM users LIMIT 1") is None, "signup": signup_mode(request),
        "providers": offered(request),
    }  # fmt: skip


def signup_mode(request: Request) -> str:
    """Whether someone without an invite can make an account here: "approve" (the owner has to agree), "open" or "off"."""
    cloud = cloud_of(request)
    if via_funnel(request) and (cloud.funnel.access != "anyone" or cloud.db.get_setting("outside_needs_2fa", False)):
        return "off"  # they couldn't sign in from there anyway
    return cloud.db.get_setting("signup", "approve")


class SetupBody(BaseModel):
    username: str
    password: str
    display_name: str = ""
    cloud_name: str = "Strontium Cloud"
    device: str = ""
    setup_code: str = ""


@router.post("/setup")
def setup(body: SetupBody, request: Request, response: Response) -> dict:
    """Create the owner account. Works once, on the home computer or with the printed setup code."""
    cloud = cloud_of(request)
    if via_funnel(request):
        raise CloudError(403, "Set up the cloud from home first.", "home_only")
    ip = client_ip(request)
    cloud.throttle_check(f"guess {ip}")
    if ip not in ("127.0.0.1", "::1") and security.clean_code(body.setup_code) != cloud.setup_code:
        cloud.throttle.fail(f"guess {ip}")
        raise CloudError(403, "Enter the setup code shown on the home computer.", "setup_code")
    with cloud.db.tx():
        if cloud.db.one("SELECT 1 FROM users LIMIT 1"):
            raise CloudError(409, "This cloud is already set up.", "exists")
        user_id = create_user(cloud, body.username, body.password, body.display_name, "owner", cloud.db.get_setting("standard_quota"))
        cloud.db.set_setting("name", body.cloud_name.strip()[:60] or "Strontium Cloud")
    return signed_in(request, response, start_session(cloud, user_id, body.device, True))


class LoginBody(BaseModel):
    username: str
    password: str = Field(max_length=1000)
    code: str = ""
    device: str = ""


@router.post("/login")
def login(body: LoginBody, request: Request, response: Response) -> dict:
    need_open(request)
    cloud = cloud_of(request)
    ip, name = client_ip(request), body.username.strip().lower()[:80]
    pair = f"login {ip} {name}"
    cloud.throttle_check(pair)
    if cloud.wide_throttle.blocked(f"login {ip}", f"login {name}"):
        cloud.throttle_check(f"login {ip}", f"login {name}")

    def wrong(message: str, code: str) -> CloudError:
        cloud.throttle.fail(pair)
        cloud.wide_throttle.fail(f"login {ip}", f"login {name}")
        return CloudError(401, message, code)

    user = cloud.db.one("SELECT * FROM users WHERE username=?", name)
    waiting = None if user else cloud.db.one("SELECT password_hash FROM signups WHERE username=?", name)
    known = user or waiting
    if not security.verify_password(known["password_hash"] if known else None, body.password):
        raise wrong("Wrong username or password.", "wrong_login")
    if waiting:
        raise CloudError(403, "The owner hasn't approved your account yet. Try again later.", "waiting")
    if user["disabled"]:
        raise CloudError(403, "The owner has turned off this account.", "disabled")
    if user["totp_on"]:
        if not body.code.strip():
            raise ask_code(cloud, user["id"])
        if not check_second_factor(cloud, user["id"], body.code):
            raise wrong("That code is wrong or was already used.", "wrong_code")
    elif via_funnel(request) and cloud.db.get_setting("outside_needs_2fa", False):
        raise CloudError(403, "Turn on two-factor login from home before signing in from outside.", "need_2fa")
    cloud.throttle.clear(pair)
    trusted = not via_funnel(request)
    return signed_in(request, response, start_session(cloud, user["id"], body.device, trusted))


def ask_code(cloud: Cloud, user_id: str) -> CloudError:
    """The answer to the right password without a code. Sends the code if it goes by email."""
    email = cloud.mail.address(user_id)
    if email is None:
        return CloudError(401, "Enter the code from your authenticator app.", "need_code", by="app")
    try:
        said = cloud.mail.new(user_id, email)
    except CloudError as e:
        said = f"{e.message} A backup code works too." if e.code == "throttled" else "The code couldn't be sent. Try again later, or use a backup code."
    return CloudError(401, said, "need_code", by="email")


def check_second_factor(cloud: Cloud, user_id: str, code: str) -> bool:
    with cloud.db.tx() as c:
        user = cloud.db.one("SELECT * FROM users WHERE id=?", user_id)
        if cloud.mail.address(user_id):
            if cloud.mail.check(user_id, code):
                return True
        elif step := security.check_totp(user["totp_secret"], code, user["totp_last"]):
            c.execute("UPDATE users SET totp_last=? WHERE id=?", (step, user_id))
            return True
        used = c.execute(
            "DELETE FROM recovery_codes WHERE user_id=? AND code_hash=?",
            (user_id, security.digest(security.clean_code(code))),
        )
        return used.rowcount > 0


@router.post("/logout")
def logout(request: Request, response: Response, me: User = Depends(current_user)) -> dict:
    with cloud_of(request).db.tx() as c:
        c.execute("DELETE FROM sessions WHERE id=?", (me.session_id,))
    response.delete_cookie(COOKIE)
    return {"ok": True}


class JoinBody(BaseModel):
    invite: str
    username: str
    password: str
    display_name: str = ""
    device: str = ""


@router.post("/join")
def join(body: JoinBody, request: Request, response: Response) -> dict:
    need_open(request)
    cloud, key = cloud_of(request), f"guess {client_ip(request)}"
    cloud.throttle_check(key)
    with cloud.db.tx() as c:
        invite = cloud.db.one("SELECT * FROM invites WHERE code=?", security.clean_code(body.invite))
        if invite is None or invite["uses"] >= invite["max_uses"] or (invite["expires_at"] or 1e18) < now():
            cloud.throttle.fail(key)
            raise CloudError(404, "That invite code is wrong, used up or expired.", "bad_invite")
        user_id = create_user(cloud, body.username, body.password, body.display_name, "member", invite["quota"])
        c.execute("UPDATE invites SET uses=uses+1 WHERE id=?", (invite["id"],))
    return signed_in(request, response, start_session(cloud, user_id, body.device, not via_funnel(request)))


class SignupBody(BaseModel):
    username: str = Field(max_length=100)
    password: str = Field(max_length=1000)
    display_name: str = Field("", max_length=200)
    device: str = ""


@router.post("/signup")
def signup(body: SignupBody, request: Request, response: Response) -> dict:
    """Make an account without an invite. Unless the owner opened the cloud to everyone, it waits for approval."""
    cloud, mode, ip = cloud_of(request), signup_mode(request), client_ip(request)
    if mode == "off" or cloud.db.one("SELECT 1 FROM users LIMIT 1") is None:
        raise CloudError(403, "This cloud doesn't take new accounts here. Ask the owner for an invite.", "signup_off")
    if cloud.throttle.blocked(f"signup {ip}") or cloud.wide_throttle.blocked("signup"):
        raise CloudError(429, "Too many new accounts at once. Wait five minutes and try again.", "throttled")
    cloud.throttle.fail(f"signup {ip}")  # every try counts, not only wrong ones
    cloud.wide_throttle.fail("signup")
    username = check_new_account(body.username, body.password)
    password_hash = security.hash_password(body.password)
    if mode == "open":
        quota = cloud.db.get_setting("standard_quota")
        user_id = add_user(cloud, username, password_hash, body.display_name, "member", quota)
        return signed_in(request, response, start_session(cloud, user_id, body.device, not via_funnel(request)))
    with cloud.db.tx() as c:
        if cloud.db.one("SELECT 1 FROM users WHERE username=?", username):
            raise CloudError(409, "That username is taken.", "exists")
        if cloud.db.one("SELECT COUNT(*) AS n FROM signups")["n"] >= MAX_WAITING:
            raise CloudError(429, "Too many people are waiting for approval. Ask the owner for an invite.", "full")
        try:
            c.execute(
                "INSERT INTO signups VALUES (?,?,?,?,?,?)",
                (new_id(), username, body.display_name.strip()[:80] or username, password_hash, via_funnel(request), now()),
            )
        except sqlite3.IntegrityError as e:
            raise CloudError(409, "That username is taken.", "exists") from e
    return {"waiting": True}


@router.post("/me/pair")
def make_pairing(request: Request, me: User = Depends(current_user)) -> dict:
    """A one-time code that signs in another device of the same person for ten minutes."""
    cloud, code = cloud_of(request), security.new_code(4)
    need_code(cloud, me)  # the other device isn't asked for one
    with cloud.db.tx() as c:
        c.execute("INSERT INTO pairings VALUES (?,?,?,?)", (security.digest(code), me.id, me.trusted, now() + 600))
    return {"code": code, "path": f"/#pair={code}", "minutes": 10}


@router.post("/pair")
def pair(request: Request, response: Response, code: str = Body(embed=True), device: str = Body("", embed=True)) -> dict:
    cloud, key = cloud_of(request), f"guess {client_ip(request)}"
    cloud.throttle_check(key)
    with cloud.db.tx() as c:
        row = c.execute(
            "DELETE FROM pairings WHERE code_hash=? AND expires_at>? RETURNING *",
            (security.digest(security.clean_code(code)), now()),
        ).fetchone()
    if row is None or cloud.db.one("SELECT 1 FROM users WHERE id=? AND disabled=0", row["user_id"]) is None:
        cloud.throttle.fail(key)
        raise CloudError(404, "That code is wrong or expired. Make a new one.", "bad_code")
    if not row["trusted"]:
        need_open(request)
    return signed_in(request, response, start_session(cloud, row["user_id"], device, bool(row["trusted"])))


# ---- my account -------------------------------------------------------------


@router.get("/me")
def get_me(request: Request, me: User = Depends(current_user)) -> dict:
    cloud = cloud_of(request)
    funnel = cloud.funnel
    return {
        **profile(cloud, me.id), "cloud_name": cloud.db.get_setting("name", "Strontium Cloud"),
        "funnel_url": funnel.url, "funnel_access": funnel.access, "home_url": cloud.lan_url,
        "fingerprint": cloud.fingerprint,
        "link": funnel.url or cloud.lan_url or str(request.base_url).rstrip("/"),
        "session_id": me.session_id,
        "waiting": cloud.db.one("SELECT COUNT(*) AS n FROM signups")["n"] if me.is_owner else 0,
        "codes_to": cloud.mail.address(me.id), "can_mail": cloud.mail.account is not None,
    }  # fmt: skip


@router.patch("/me")
def edit_me(request: Request, display_name: str = Body(embed=True, max_length=80), me: User = Depends(current_user)) -> dict:
    cloud = cloud_of(request)
    if not display_name.strip():
        raise CloudError(400, "Enter a name.", "bad_name")
    with cloud.db.tx() as c:
        c.execute("UPDATE users SET display_name=? WHERE id=?", (display_name.strip(), me.id))
    return profile(cloud, me.id)


@router.put("/me/avatar")
def set_avatar(request: Request, file: UploadFile = File(), me: User = Depends(current_user)) -> dict:
    try:
        with Image.open(io.BytesIO(file.file.read(8_000_000))) as image:
            image = ImageOps.fit(ImageOps.exif_transpose(image).convert("RGB"), (256, 256))
            out = io.BytesIO()
            image.save(out, "JPEG", quality=85)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as e:
        raise CloudError(400, "That picture couldn't be read.", "bad_image") from e
    with cloud_of(request).db.tx() as c:
        c.execute("UPDATE users SET avatar=? WHERE id=?", (out.getvalue(), me.id))
    return {"ok": True}


@router.get("/users/{user_id}/avatar")
def get_avatar(user_id: str, request: Request, me: User = Depends(current_user)) -> Response:
    row = cloud_of(request).db.one("SELECT avatar FROM users WHERE id=?", user_id)
    if row is None or row["avatar"] is None:
        raise not_found()
    return Response(row["avatar"], media_type="image/jpeg", headers={"Cache-Control": "private, max-age=300"})


VERIFIED = 300  # seconds that a code lasts for changes on the same device


def need_code(cloud: Cloud, me: User) -> None:
    """Whoever finds an open device, or steals a sign-in, can't take over an account that has two-factor login."""
    if me.row["totp_on"] and cloud.verified.get(me.session_id, 0) < now() - VERIFIED:
        raise CloudError(403, "This needs your two-factor code first.", "verify")


@router.get("/me/verified")
def is_verified(request: Request, me: User = Depends(current_user)) -> dict:
    need_code(cloud_of(request), me)
    return {"ok": True}


@router.post("/me/verify")
def verify(request: Request, code: str = Body("", embed=True, max_length=100), me: User = Depends(current_user)) -> dict:
    """Give a two-factor or backup code before a change to the account. Without one, says where to find it."""
    cloud, key = cloud_of(request), f"code {me.id}"
    if not me.row["totp_on"]:
        return {"ok": True}
    cloud.throttle_check(key)
    if not code.strip():
        raise ask_code(cloud, me.id)
    if not check_second_factor(cloud, me.id, code):
        cloud.throttle.fail(key)
        raise CloudError(400, "That code is wrong or was already used.", "wrong_code")
    cloud.throttle.clear(key)
    cloud.verified[me.session_id] = now()
    return {"ok": True}


def recheck_password(cloud: Cloud, me: User, password: str) -> None:
    if me.row["password_hash"] == NO_PASSWORD:
        if cloud.confirmed.get(me.session_id, 0) < now() - 600:
            raise CloudError(403, "Sign out and in again with Google or Microsoft, then do this within ten minutes.", "sign_in_again")
        return
    key = f"recheck {me.id}"
    cloud.throttle_check(key)
    if not security.verify_password(me.row["password_hash"], password):
        cloud.throttle.fail(key)
        raise CloudError(403, "That isn't your current password.", "wrong_password")


@router.post("/me/password")
def change_password(
    request: Request, old: str = Body("", embed=True), new: str = Body(embed=True), me: User = Depends(current_user)
) -> dict:
    cloud = cloud_of(request)
    recheck_password(cloud, me, old)
    need_code(cloud, me)
    check_password_rules(new, me.row["username"])
    hashed = security.hash_password(new)
    with cloud.db.tx() as c:
        c.execute("UPDATE users SET password_hash=? WHERE id=?", (hashed, me.id))
        c.execute("DELETE FROM sessions WHERE user_id=? AND id<>?", (me.id, me.session_id))
        c.execute("DELETE FROM pairings WHERE user_id=?", (me.id,))
    return {"ok": True}


@router.post("/me/2fa/start")
def start_2fa(
    request: Request, password: str = Body("", embed=True), email: str = Body("", embed=True, max_length=300), me: User = Depends(current_user)
) -> dict:
    """With an email address the codes go there, otherwise they come from an authenticator app.

    If it is on already, the old way stays until the new one is confirmed."""
    cloud = cloud_of(request)
    recheck_password(cloud, me, password)
    need_code(cloud, me)
    if email:
        email = check_address(email)
        if cloud.new_factor.get(me.id) != ("email", email):
            cloud.mail.drop(me.id, setup=True)  # a code proves only the address it went to
        said = cloud.mail.new(me.id, email, setup=True)
        cloud.new_factor[me.id] = ("email", email)
        return {"sent": said}
    cloud.mail.drop(me.id, setup=True)
    secret = pyotp.random_base32()
    cloud.new_factor[me.id] = ("app", secret)
    uri = pyotp.TOTP(secret).provisioning_uri(me.row["username"], issuer_name=cloud.db.get_setting("name", "Strontium Cloud"))
    return {"secret": secret, "uri": uri}


@router.post("/me/2fa/confirm")
def confirm_2fa(request: Request, code: str = Body(embed=True), me: User = Depends(current_user)) -> dict:
    cloud = cloud_of(request)
    kind, value = cloud.new_factor.get(me.id, ("", ""))
    if not kind:
        raise CloudError(409, "Start the setup again.", "bad_state")
    if kind == "email":
        step = 0
        if not cloud.mail.check(me.id, code, setup=True):
            raise CloudError(400, "That code is wrong or too old. After a few wrong ones you need a new code.", "wrong_code")
    else:
        step = security.check_totp(value, code, 0)
        if step is None:
            raise CloudError(400, "That code is wrong. Check the clock on your phone and try again.", "wrong_code")
    codes = [security.new_code() for _ in range(8)]
    with cloud.db.tx() as c:
        secret = value if kind == "app" else None
        c.execute("UPDATE users SET totp_on=1, totp_secret=?, totp_last=? WHERE id=?", (secret, step, me.id))
        c.execute("DELETE FROM mail_codes WHERE user_id=?", (me.id,))
        if kind == "email":
            c.execute("INSERT INTO mail_codes VALUES (?,?)", (me.id, value))
        c.execute("DELETE FROM recovery_codes WHERE user_id=?", (me.id,))
        c.executemany("INSERT INTO recovery_codes VALUES (?,?)", [(me.id, security.digest(code)) for code in codes])
    cloud.mail.drop(me.id)
    cloud.new_factor.pop(me.id, None)
    return {"recovery_codes": codes}


@router.post("/me/2fa/off")
def stop_2fa(request: Request, password: str = Body("", embed=True), me: User = Depends(current_user)) -> dict:
    cloud = cloud_of(request)
    recheck_password(cloud, me, password)
    need_code(cloud, me)
    clear_2fa(cloud, me.id)
    return {"ok": True}


def clear_2fa(cloud: Cloud, user_id: str) -> None:
    with cloud.db.tx() as c:
        c.execute("UPDATE users SET totp_on=0, totp_secret=NULL, totp_last=0 WHERE id=?", (user_id,))
        c.execute("DELETE FROM recovery_codes WHERE user_id=?", (user_id,))
        c.execute("DELETE FROM mail_codes WHERE user_id=?", (user_id,))
    cloud.mail.drop(user_id)
    cloud.new_factor.pop(user_id, None)


@router.post("/qr")
def qr(text: str = Body(embed=True, min_length=1, max_length=1000), me: User = Depends(current_user)) -> Response:
    out = io.BytesIO()
    qrcode.make(text, box_size=6, border=3).save(out, "PNG")
    return Response(out.getvalue(), media_type="image/png")


@router.get("/me/sessions")
def list_sessions(request: Request, me: User = Depends(current_user)) -> list[dict]:
    rows = cloud_of(request).db.all("SELECT * FROM sessions WHERE user_id=? ORDER BY seen_at DESC", me.id)
    keys = ("id", "kind", "device", "trusted", "created_at", "seen_at")
    return [{**{k: r[k] for k in keys}, "current": r["id"] == me.session_id} for r in rows]


@router.delete("/me/sessions/{session_id}")
def end_session(session_id: str, request: Request, me: User = Depends(current_user)) -> dict:
    with cloud_of(request).db.tx() as c:
        c.execute("DELETE FROM sessions WHERE id=? AND user_id=?", (session_id, me.id))
    return {"ok": True}


@router.post("/me/app-passwords")
def make_app_password(request: Request, name: str = Body(embed=True), me: User = Depends(current_user)) -> dict:
    """For WebDAV apps, which can't do two-factor login."""
    cloud, token = cloud_of(request), security.new_code(6)
    need_code(cloud, me)
    start_session(cloud, me.id, name, me.trusted, kind="app", token=token)
    return {"username": me.row["username"], "password": token, "path": "/dav/"}


# ---- people and groups --------------------------------------------------------


@router.get("/people")
def people(request: Request, me: User = Depends(current_user)) -> dict:
    """Who files can be shared with."""
    db = cloud_of(request).db
    users = db.all("SELECT id, username, display_name, avatar IS NOT NULL AS has_avatar FROM users WHERE disabled=0 ORDER BY display_name")
    return {"users": [{**dict(u), "has_avatar": bool(u["has_avatar"])} for u in users], "groups": list_groups(db)}


def list_groups(db) -> list[dict]:
    members = db.all("SELECT * FROM group_members")
    return [
        {"id": g["id"], "name": g["name"], "created_by": g["created_by"],
         "members": [m["user_id"] for m in members if m["group_id"] == g["id"]]}
        for g in db.all("SELECT * FROM groups ORDER BY name")
    ]  # fmt: skip


class GroupBody(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    members: list[str] = []


def save_group(cloud: Cloud, me: User, group_id: str | None, body: GroupBody) -> dict:
    with cloud.db.tx() as c:
        try:
            if group_id is None:
                group_id = new_id()
                c.execute("INSERT INTO groups VALUES (?,?,?)", (group_id, body.name.strip(), me.id))
            else:
                need_group(cloud, me, group_id)
                c.execute("UPDATE groups SET name=? WHERE id=?", (body.name.strip(), group_id))
            c.execute("DELETE FROM group_members WHERE group_id=?", (group_id,))
            c.executemany("INSERT INTO group_members VALUES (?,?)", [(group_id, u) for u in set(body.members)])
        except sqlite3.IntegrityError as e:
            raise CloudError(409, "That group name is taken, or a member no longer exists.", "exists") from e
    return {"id": group_id}


def need_group(cloud: Cloud, me: User, group_id: str) -> None:
    group = cloud.db.one("SELECT * FROM groups WHERE id=?", group_id)
    if group is None:
        raise not_found()
    if not me.is_owner and group["created_by"] != me.id:
        raise CloudError(403, "Only the person who made the group can change it.", "forbidden")


@router.post("/groups")
def create_group(body: GroupBody, request: Request, me: User = Depends(current_user)) -> dict:
    return save_group(cloud_of(request), me, None, body)


@router.put("/groups/{group_id}")
def edit_group(group_id: str, body: GroupBody, request: Request, me: User = Depends(current_user)) -> dict:
    return save_group(cloud_of(request), me, group_id, body)


@router.delete("/groups/{group_id}")
def delete_group(group_id: str, request: Request, me: User = Depends(current_user)) -> dict:
    cloud = cloud_of(request)
    need_group(cloud, me, group_id)
    with cloud.db.tx() as c:
        c.execute("DELETE FROM groups WHERE id=?", (group_id,))
    return {"ok": True}


# ---- owner ------------------------------------------------------------------


@router.get("/admin/users")
def admin_users(request: Request, me: User = Depends(owner_only)) -> list[dict]:
    cloud = cloud_of(request)
    seen = {r["user_id"]: r["t"] for r in cloud.db.all("SELECT user_id, MAX(seen_at) AS t FROM sessions GROUP BY user_id")}
    return [{**profile(cloud, u["id"]), "seen_at": seen.get(u["id"])} for u in cloud.db.all("SELECT id FROM users ORDER BY created_at")]


@router.get("/admin/signups")
def list_signups(request: Request, me: User = Depends(owner_only)) -> dict:
    db = cloud_of(request).db
    rows = db.all(
        "SELECT s.id, username, display_name, outside, s.created_at, provider, email "
        "FROM signups s LEFT JOIN identities i ON i.signup_id=s.id ORDER BY s.created_at"
    )
    return {
        "mode": db.get_setting("signup", "approve"), "quota": db.get_setting("standard_quota"),
        "waiting": [{**dict(r), "outside": bool(r["outside"])} for r in rows],
    }  # fmt: skip


class SignupSettings(BaseModel):
    mode: Literal["approve", "open", "off"]
    quota: int | None = Field(None, ge=0)


@router.put("/admin/signups")
def set_signups(body: SignupSettings, request: Request, me: User = Depends(owner_only)) -> dict:
    db = cloud_of(request).db
    with db.tx():
        db.set_setting("signup", body.mode)
        db.set_setting("standard_quota", body.quota)
    return {"ok": True}


@router.post("/admin/signups/{signup_id}/approve")
def approve_signup(signup_id: str, request: Request, me: User = Depends(owner_only)) -> dict:
    cloud = cloud_of(request)
    with cloud.db.tx() as c:
        row = cloud.db.one("SELECT * FROM signups WHERE id=?", signup_id)
        if row is None:
            raise not_found()
        quota = cloud.db.get_setting("standard_quota")
        user_id = add_user(cloud, row["username"], row["password_hash"], row["display_name"], "member", quota)
        c.execute("UPDATE identities SET user_id=?, signup_id=NULL WHERE signup_id=?", (user_id, signup_id))
        c.execute("DELETE FROM signups WHERE id=?", (signup_id,))
        return {"id": user_id}


@router.delete("/admin/signups/{signup_id}")
def decline_signup(signup_id: str, request: Request, me: User = Depends(owner_only)) -> dict:
    with cloud_of(request).db.tx() as c:
        c.execute("DELETE FROM signups WHERE id=?", (signup_id,))
    return {"ok": True}


@router.delete("/admin/signups")
def decline_all(request: Request, me: User = Depends(owner_only)) -> dict:
    with cloud_of(request).db.tx() as c:
        c.execute("DELETE FROM signups")
    return {"ok": True}


class UserPatch(BaseModel):
    quota: int | None = Field(None, ge=0)
    set_quota: bool = False
    disabled: bool | None = None
    reset_password: bool = False
    reset_2fa: bool = False


@router.patch("/admin/users/{user_id}")
def admin_edit_user(user_id: str, body: UserPatch, request: Request, me: User = Depends(owner_only)) -> dict:
    cloud = cloud_of(request)
    if cloud.db.one("SELECT 1 FROM users WHERE id=?", user_id) is None:
        raise not_found()
    if user_id == me.id and (body.disabled or body.reset_password or body.reset_2fa):
        raise CloudError(400, "Change your own account in your profile.", "own_account")
    result: dict = {}
    temporary = security.new_code(4) if body.reset_password else ""
    hashed = security.hash_password(temporary) if temporary else ""
    with cloud.db.tx() as c:
        if body.set_quota:
            c.execute("UPDATE drives SET quota=? WHERE owner_id=? AND kind='personal'", (body.quota, user_id))
        if body.disabled is not None:
            c.execute("UPDATE users SET disabled=? WHERE id=?", (body.disabled, user_id))
        if temporary:
            c.execute("UPDATE users SET password_hash=? WHERE id=?", (hashed, user_id))
            result["temporary_password"] = temporary
        if body.disabled or temporary:
            c.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
            c.execute("DELETE FROM pairings WHERE user_id=?", (user_id,))
        if body.reset_2fa:
            clear_2fa(cloud, user_id)
    return result


@router.delete("/admin/users/{user_id}")
def admin_delete_user(user_id: str, request: Request, me: User = Depends(owner_only)) -> dict:
    """Deletes the account and everything in its private drive."""
    cloud = cloud_of(request)
    if user_id == me.id:
        raise CloudError(400, "The owner account can't be deleted.", "own_account")
    with cloud.db.tx() as c:
        for drive in cloud.db.all("SELECT id FROM drives WHERE owner_id=?", user_id):
            cloud.files.delete_drive(drive["id"])
        c.execute("DELETE FROM users WHERE id=?", (user_id,))
    return {"ok": True}


class InviteBody(BaseModel):
    note: str = Field("", max_length=80)
    quota: int | None = Field(None, ge=0)
    max_uses: int = Field(1, ge=1, le=100)
    days: float | None = Field(7, gt=0, le=3650)


@router.get("/admin/invites")
def list_invites(request: Request, me: User = Depends(owner_only)) -> list[dict]:
    return [dict(r) for r in cloud_of(request).db.all("SELECT * FROM invites ORDER BY created_at DESC")]


@router.post("/admin/invites")
def create_invite(body: InviteBody, request: Request, me: User = Depends(owner_only)) -> dict:
    cloud, invite_id, code = cloud_of(request), new_id(), security.new_code()
    expires = time.time() + body.days * 86400 if body.days else None
    quota = body.quota if "quota" in body.model_fields_set else cloud.db.get_setting("standard_quota")
    with cloud.db.tx() as c:
        c.execute(
            "INSERT INTO invites(id,code,note,quota,max_uses,expires_at,created_at) VALUES (?,?,?,?,?,?,?)",
            (invite_id, code, body.note, quota, body.max_uses, expires, now()),
        )
    return {"id": invite_id, "code": code, "path": f"/#join={code}"}


@router.delete("/admin/invites/{invite_id}")
def delete_invite(invite_id: str, request: Request, me: User = Depends(owner_only)) -> dict:
    with cloud_of(request).db.tx() as c:
        c.execute("DELETE FROM invites WHERE id=?", (invite_id,))
    return {"ok": True}


@router.get("/admin/funnel")
def get_funnel(request: Request, me: User = Depends(owner_only)) -> dict:
    cloud = cloud_of(request)
    return {**cloud.funnel.describe(), "outside_needs_2fa": cloud.db.get_setting("outside_needs_2fa", False)}


class FunnelBody(BaseModel):
    provider: str
    access: str
    url: str = ""
    token: str | None = None
    outside_needs_2fa: bool = False


@router.put("/admin/funnel")
def set_funnel(body: FunnelBody, request: Request, me: User = Depends(owner_only)) -> dict:
    cloud = cloud_of(request)
    cloud.db.set_setting("outside_needs_2fa", body.outside_needs_2fa)
    cloud.funnel.configure(body.provider, body.access, body.url, body.token)
    return get_funnel(request, me)


@router.patch("/admin/settings")
def set_settings(request: Request, name: str = Body(embed=True, min_length=1, max_length=60), me: User = Depends(owner_only)) -> dict:
    cloud_of(request).db.set_setting("name", name.strip())
    return {"ok": True}


# ---- the mail account that sends the codes ------------------------------------


@router.get("/admin/mail")
def get_mail(request: Request, me: User = Depends(owner_only)) -> dict:
    """The password stays here. The page only learns that there is one."""
    cloud = cloud_of(request)
    saved = cloud.mail.account
    users = cloud.db.all("SELECT u.display_name FROM mail_codes m JOIN users u ON u.id=m.user_id ORDER BY u.display_name")
    shown = {k: v for k, v in (saved or {}).items() if k != "password"}
    return {"on": saved is not None, "used_by": [u["display_name"] for u in users], **shown}


class MailBody(BaseModel):
    host: str = Field(max_length=253, pattern=r"^\s*[A-Za-z0-9.-]+\s*$")
    port: int = Field(587, ge=1, le=65535)
    username: str = Field(max_length=300)
    password: str = Field("", max_length=1000)
    sender: str = Field("", max_length=300)


@router.put("/admin/mail")
def set_mail(body: MailBody, request: Request, me: User = Depends(owner_only)) -> dict:
    """Saved only after a test email really went out."""
    cloud = cloud_of(request)
    old, host, username = cloud.mail.account, body.host.strip().lower(), body.username.strip()
    same = old and (old["host"], old["port"], old["username"]) == (host, body.port, username)
    # The saved password only ever goes to the server it was entered for.
    password = body.password or (old["password"] if same else "")
    if host == "smtp.gmail.com":
        password = "".join(password.split())  # Google shows app passwords with spaces
    if not username or not password:
        raise CloudError(400, "Enter the username and the password.", "bad_request")
    sender = check_address(body.sender or username)
    account = {"host": host, "port": body.port, "username": username, "password": password, "sender": sender}
    name = cloud.db.get_setting("name", "Strontium Cloud")
    send(account, sender, name, f"{name} can send email now", "This is a test. People can now get their two-factor codes by email.")
    cloud.db.set_setting("mail", account)
    return get_mail(request, me)


@router.delete("/admin/mail")
def remove_mail(request: Request, me: User = Depends(owner_only)) -> dict:
    cloud = cloud_of(request)
    users = get_mail(request, me)["used_by"]
    if users:
        raise CloudError(409, f"These people get their codes by email and couldn't sign in any more: {', '.join(users[:10])}. Turn off their two-factor login first.", "in_use")
    with cloud.db.tx() as c:
        c.execute("DELETE FROM settings WHERE key='mail'")
    return {"ok": True}
