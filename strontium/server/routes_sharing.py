"""Sharing with people and groups, share keys, and public links."""

from __future__ import annotations

import hashlib
import hmac
import sqlite3
import time
from typing import Literal

from fastapi import APIRouter, Body, Depends, Request, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from . import security
from .context import Cloud, User, client_ip, cloud_of, current_user, need_open, via_funnel
from .db import new_id, now
from .files import ROLES, CloudError, not_found
from .routes_files import one, preview_response, serve, thumb_response, video_of, video_response, zip_response
from .routes_people import find_person

router = APIRouter(prefix="/api")
Role = Literal["viewer", "commenter", "editor"]


def touch(cloud: Cloud, node: sqlite3.Row) -> None:
    cloud.db.conn.execute("UPDATE drives SET rev=rev+1 WHERE id=?", (node["drive_id"],))


@router.get("/nodes/{node_id}/sharing")
def sharing(node_id: str, request: Request, me: User = Depends(current_user)) -> dict:
    """Everyone who can reach this item, including through a folder above it."""
    cloud = cloud_of(request)
    node = cloud.files.need(me.id, node_id, "manager")
    chain = [n["id"] for n in cloud.files.path_to(me.id, node_id)]
    marks = ",".join("?" * len(chain))
    shares = cloud.db.all(
        f"""SELECT s.id, s.node_id, s.role, s.user_id, s.group_id, s.key_id, u.display_name,
                   g.name AS group_name, n.name AS node_name, k.expires_at,
                   s.user_id IN (SELECT other_id FROM contacts WHERE user_id=? AND kind='blocked') AS blocked
            FROM shares s JOIN nodes n ON n.id=s.node_id LEFT JOIN users u ON u.id=s.user_id
            LEFT JOIN groups g ON g.id=s.group_id LEFT JOIN share_keys k ON k.id=s.key_id
            WHERE s.node_id IN ({marks}) ORDER BY s.created_at""",
        me.id, *chain,
    )
    drive = cloud.db.one("SELECT * FROM drives WHERE id=?", node["drive_id"])
    owner = cloud.db.one("SELECT display_name FROM users WHERE id=?", drive["owner_id"])
    links = cloud.db.all("SELECT * FROM links WHERE node_id=? ORDER BY created_at", node_id)
    return {
        "owner": owner["display_name"] if owner else f"Members of {drive['name']}",
        "shares": [
            {"id": s["id"], "role": s["role"], "kind": "group" if s["group_id"] else "user",
             "name": s["group_name"] or s["display_name"], "blocked": bool(s["blocked"]), "via_key": s["key_id"] is not None,
             "expires_at": s["expires_at"], "inherited_from": None if s["node_id"] == node_id else s["node_name"]}
            for s in shares
        ],
        "keys": [dict(k) for k in cloud.db.all("SELECT * FROM share_keys WHERE node_id=? ORDER BY created_at", node_id)],
        "links": [
            {"id": k["id"], "path": f"/s/{k['token']}", "has_password": k["password_hash"] is not None,
             "expires_at": k["expires_at"], "views": k["views"], "created_at": k["created_at"]}
            for k in links
        ],
        "links_work_outside": cloud.funnel.access == "anyone",
    }  # fmt: skip


def find_group(cloud: Cloud, me: User, name: str) -> str:
    key = f"name {me.id}"
    cloud.throttle_check(key)
    found = cloud.db.one("SELECT id FROM groups WHERE name=?", name.strip())
    if found is None:
        cloud.throttle.fail(key)
        raise CloudError(404, "There is no group with that name. Check the spelling.", "no_group")
    return found["id"]


@router.post("/nodes/{node_id}/shares")
def share(
    node_id: str, request: Request, role: Role = Body(embed=True), username: str = Body("", embed=True, max_length=100),
    group: str = Body("", embed=True, max_length=100), me: User = Depends(current_user),
) -> dict:  # fmt: skip
    cloud = cloud_of(request)
    node = cloud.files.need(me.id, node_id, "manager")
    if node["parent_id"] is None:
        raise CloudError(400, "Share a folder inside the drive, or add people as members of a shared drive.", "is_root")
    if bool(username.strip()) == bool(group.strip()):
        raise CloudError(400, "Enter a username or the name of a group.", "bad_share")
    user_id = find_person(cloud, me, username) if username.strip() else None
    group_id = None if user_id else find_group(cloud, me, group)
    if user_id == me.id:
        raise CloudError(400, "You already have access.", "own_account")
    with cloud.db.tx() as c:
        c.execute(
            "DELETE FROM shares WHERE node_id=? AND key_id IS NULL AND (user_id=? OR group_id=?)", (node_id, user_id, group_id)
        )
        c.execute("INSERT INTO shares VALUES (?,?,?,?,NULL,?,?,?)", (new_id(), node_id, user_id, group_id, role, me.id, now()))
        touch(cloud, node)
        cloud.files.log(node_id, me.id, "shared")
    return {"ok": True}


@router.delete("/shares/{share_id}")
def unshare(share_id: str, request: Request, me: User = Depends(current_user)) -> dict:
    """The owner removes someone, or someone removes a share from their own list."""
    cloud = cloud_of(request)
    row = cloud.db.one("SELECT * FROM shares WHERE id=?", share_id)
    if row is None:
        raise not_found()
    if row["user_id"] != me.id:
        cloud.files.need(me.id, row["node_id"], "manager", trashed=True)
    with cloud.db.tx() as c:
        c.execute("DELETE FROM shares WHERE id=?", (share_id,))
        touch(cloud, cloud.db.one("SELECT * FROM nodes WHERE id=?", row["node_id"]))
    cloud.live.access_changed()
    return {"ok": True}


# ---- share keys ---------------------------------------------------------------


class KeyBody(BaseModel):
    role: Role = "viewer"
    max_uses: int | None = Field(None, ge=1, le=10_000)
    days: float | None = Field(None, gt=0, le=3650)


@router.post("/nodes/{node_id}/keys")
def create_key(node_id: str, body: KeyBody, request: Request, me: User = Depends(current_user)) -> dict:
    cloud = cloud_of(request)
    node = cloud.files.need(me.id, node_id, "manager")
    if node["parent_id"] is None:
        raise CloudError(400, "Choose a file or folder inside the drive.", "is_root")
    key_id, code = new_id(), security.new_code()
    expires = time.time() + body.days * 86400 if body.days else None
    with cloud.db.tx() as c:
        c.execute(
            "INSERT INTO share_keys VALUES (?,?,?,?,?,0,?,?,?)",
            (key_id, node_id, code, body.role, body.max_uses, expires, me.id, now()),
        )
        cloud.files.log(node_id, me.id, "made a share key")
    return {"id": key_id, "code": code, "expires_at": expires}


@router.delete("/keys/{key_id}")
def cancel_key(key_id: str, request: Request, me: User = Depends(current_user)) -> dict:
    """Cancelling also ends the access of everyone who used the key."""
    cloud = cloud_of(request)
    row = cloud.db.one("SELECT * FROM share_keys WHERE id=?", key_id)
    if row is None:
        raise not_found()
    node = cloud.files.need(me.id, row["node_id"], "manager", trashed=True)
    with cloud.db.tx() as c:
        c.execute("DELETE FROM share_keys WHERE id=?", (key_id,))
        touch(cloud, node)
    cloud.live.access_changed()
    return {"ok": True}


def blocked(cloud: Cloud, user_id: str, key: sqlite3.Row) -> bool:
    """Whether one of the two blocked the other: this person, and who made the key or owns the drive."""
    return cloud.db.one(
        """SELECT 1 FROM contacts c, nodes n JOIN drives d ON d.id=n.drive_id WHERE n.id=? AND c.kind='blocked'
             AND ((c.user_id=? AND c.other_id IN (?, d.owner_id)) OR (c.other_id=? AND c.user_id IN (?, d.owner_id)))""",
        key["node_id"], user_id, key["created_by"], user_id, key["created_by"],
    ) is not None  # fmt: skip


@router.post("/keys/redeem")
def redeem_key(request: Request, code: str = Body(embed=True, max_length=60), me: User = Depends(current_user)) -> dict:
    cloud, throttle_key = cloud_of(request), f"key {me.id}"
    cloud.throttle_check(throttle_key)
    bad = CloudError(404, "That key is wrong, expired, used up or cancelled.", "bad_key")
    with cloud.db.tx() as c:
        key = cloud.db.one(
            "SELECT * FROM share_keys WHERE code=? AND (expires_at IS NULL OR expires_at>?)", security.clean_code(code), now()
        )
        if key is None or blocked(cloud, me.id, key):
            cloud.throttle.fail(throttle_key)
            raise bad
        if cloud.files.access(me.id, key["node_id"])[1]:
            raise CloudError(404, "The shared item is in the trash.", "trashed")
        if cloud.files.access(me.id, key["node_id"])[0] >= ROLES[key["role"]]:
            return one(cloud, me, key["node_id"])  # nothing to add, so it doesn't use up the key
        if cloud.db.one("SELECT 1 FROM key_redemptions WHERE key_id=? AND user_id=?", key["id"], me.id):
            raise CloudError(403, "Your access was removed. Ask for a new key.", "removed")
        if key["max_uses"] is not None and key["uses"] >= key["max_uses"]:
            raise bad
        c.execute("UPDATE share_keys SET uses=uses+1 WHERE id=?", (key["id"],))
        c.execute("INSERT INTO key_redemptions VALUES (?,?)", (key["id"], me.id))
        c.execute(
            "INSERT INTO shares VALUES (?,?,?,NULL,?,?,?,?)",
            (new_id(), key["node_id"], me.id, key["id"], key["role"], key["created_by"], now()),
        )
        touch(cloud, cloud.db.one("SELECT * FROM nodes WHERE id=?", key["node_id"]))
        cloud.files.log(key["node_id"], me.id, "joined with a key")
    return one(cloud, me, key["node_id"])


# ---- public links ---------------------------------------------------------------


class LinkBody(BaseModel):
    password: str = Field("", max_length=200)
    days: float | None = Field(None, gt=0, le=3650)


@router.post("/nodes/{node_id}/links")
def create_link(node_id: str, body: LinkBody, request: Request, me: User = Depends(current_user)) -> dict:
    cloud = cloud_of(request)
    node = cloud.files.need(me.id, node_id, "manager")
    if node["parent_id"] is None:
        raise CloudError(400, "Choose a file or folder inside the drive.", "is_root")
    link_id, token = new_id(), security.new_token()[:24]
    hashed = security.hash_password(body.password) if body.password else None
    expires = time.time() + body.days * 86400 if body.days else None
    with cloud.db.tx() as c:
        c.execute("INSERT INTO links VALUES (?,?,?,?,?,0,?,?)", (link_id, node_id, token, hashed, expires, me.id, now()))
        cloud.files.log(node_id, me.id, "made a public link")
    return {"id": link_id, "path": f"/s/{token}"}


@router.delete("/links/{link_id}")
def delete_link(link_id: str, request: Request, me: User = Depends(current_user)) -> dict:
    cloud = cloud_of(request)
    row = cloud.db.one("SELECT * FROM links WHERE id=?", link_id)
    if row is None:
        raise not_found()
    cloud.files.need(me.id, row["node_id"], "manager", trashed=True)
    with cloud.db.tx() as c:
        c.execute("DELETE FROM links WHERE id=?", (link_id,))
    return {"ok": True}


def pass_for(cloud: Cloud, link: sqlite3.Row) -> str:
    """Proof that the password of a link was entered. Changes with the link and its password."""
    secret = cloud.db.get_setting("link_secret")
    if secret is None:
        secret = security.new_token()
        cloud.db.set_setting("link_secret", secret)
    return hmac.new(secret.encode(), f"{link['id']} {link['password_hash']}".encode(), hashlib.sha256).hexdigest()


def open_link(request: Request, token: str) -> sqlite3.Row:
    need_open(request)
    cloud = cloud_of(request)
    link = cloud.db.one("SELECT * FROM links WHERE token=? AND (expires_at IS NULL OR expires_at>?)", token, now())
    # The person who made the link must still be allowed to share the item.
    if link is None or cloud.files.access(link["created_by"], link["node_id"]) != (4, False):
        raise CloudError(404, "This link has expired or was removed.", "bad_link")
    if cloud.db.one("SELECT disabled FROM users WHERE id=?", link["created_by"])["disabled"]:
        raise CloudError(404, "This link has expired or was removed.", "bad_link")
    if link["password_hash"]:
        given = request.cookies.get(f"link_{link['id']}", "")
        if not hmac.compare_digest(given.encode(), pass_for(cloud, link).encode()):
            raise CloudError(401, "This link needs a password.", "need_password")
    return link


def linked_node(cloud: Cloud, link: sqlite3.Row, node_id: str | None) -> sqlite3.Row:
    """The node, if it's the linked item or inside it and not in the trash."""
    node_id = node_id or link["node_id"]
    node = cloud.db.one("SELECT * FROM nodes WHERE id=?", node_id)
    if node is None or not cloud.files.is_inside(node_id, link["node_id"]):
        raise not_found()
    if cloud.files.access(link["created_by"], node_id)[1]:
        raise not_found()
    return node


def public_view(node: sqlite3.Row) -> dict:
    return {k: node[k] for k in ("id", "kind", "name", "size", "mime", "modified_at")}


@router.post("/public/{token}/unlock")
def unlock(token: str, request: Request, response: Response, password: str = Body(embed=True, max_length=200)) -> dict:
    need_open(request)
    cloud, key = cloud_of(request), f"link {client_ip(request)} {token[:40]}"
    cloud.throttle_check(key)
    if cloud.wide_throttle.blocked(f"link {token[:40]}"):
        cloud.throttle_check(f"link {token[:40]}")
    link = cloud.db.one("SELECT * FROM links WHERE token=?", token)
    if not security.verify_password(link["password_hash"] if link else None, password):
        cloud.throttle.fail(key)
        cloud.wide_throttle.fail(f"link {token[:40]}")
        raise CloudError(403, "Wrong password.", "wrong_password")
    response.set_cookie(
        f"link_{link['id']}", pass_for(cloud, link), max_age=86400, httponly=True, samesite="strict",
        secure=via_funnel(request) or request.url.scheme == "https", path=f"/api/public/{token}",
    )  # fmt: skip
    return {"ok": True}


@router.get("/public/{token}")
def public_item(token: str, request: Request, node: str | None = None) -> dict:
    cloud = cloud_of(request)
    link = open_link(request, token)
    item = linked_node(cloud, link, node)
    if node is None:
        with cloud.db.tx() as c:
            c.execute("UPDATE links SET views=views+1 WHERE id=?", (link["id"],))
    path, current = [], item
    while True:
        path.insert(0, {"id": current["id"], "name": current["name"]})
        if current["id"] == link["node_id"]:
            break
        current = cloud.db.one("SELECT * FROM nodes WHERE id=?", current["parent_id"])
    children = [public_view(n) for n in cloud.files.children(item["id"])] if item["kind"] == "folder" else []
    owner = cloud.db.one("SELECT display_name FROM users WHERE id=?", link["created_by"])["display_name"]
    return {"item": public_view(item), "path": path, "children": children, "shared_by": owner}


@router.get("/public/{token}/content")
def public_content(token: str, request: Request, node: str | None = None, download: bool = False) -> Response:
    cloud = cloud_of(request)
    item = linked_node(cloud, open_link(request, token), node)
    if item["kind"] == "folder":
        return zip_response(cloud, request, [item["id"]], item["name"])
    return serve(cloud.files.blob(item["sha256"]), item["name"], item["mime"], item["sha256"], download)


@router.get("/public/{token}/thumb")
def public_thumb(token: str, request: Request, node: str | None = None, size: int = 400) -> Response:
    cloud = cloud_of(request)
    return thumb_response(cloud, linked_node(cloud, open_link(request, token), node), size)


@router.get("/public/{token}/preview")
def public_preview(token: str, request: Request, node: str | None = None) -> Response:
    cloud = cloud_of(request)
    return preview_response(cloud, linked_node(cloud, open_link(request, token), node))


@router.get("/public/{token}/video")
def public_video(token: str, request: Request, node: str | None = None) -> dict:
    cloud = cloud_of(request)
    return cloud.videos.describe(video_of(linked_node(cloud, open_link(request, token), node)))


@router.get("/public/{token}/video/{name}")
async def public_video_part(token: str, name: str, request: Request, node: str | None = None) -> Response:
    cloud = cloud_of(request)
    item = await run_in_threadpool(lambda: linked_node(cloud, open_link(request, token), node))
    return await video_response(cloud, request, item, name, f"?node={item['id']}")
