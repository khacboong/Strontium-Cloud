"""Finding people to share with, groups, and who may share with whom.

Nobody gets a list of the accounts here, and no answer tells whether a username exists: it reads the same for an
unknown name, a blocked account, and someone who only takes files from trusted accounts.
"""

from __future__ import annotations

import re
import sqlite3
from typing import Literal

from fastapi import APIRouter, Body, Depends, Request
from pydantic import BaseModel, Field

from .context import Cloud, User, cloud_of, current_user
from .db import new_id, now
from .files import CloudError, not_found

router = APIRouter(prefix="/api")
Username = Body(embed=True, max_length=100)
MAX_CONTACTS = 500


def find_person(cloud: Cloud, me: User, username: str, manages: bool = False) -> str:
    """The id of the person with exactly this username, if they take files from me. manages is for the owner of the
    cloud, who sees every account anyway and may put anyone in a group or a shared drive."""
    username, key = username.strip(), f"name {me.id}"
    if not username:
        raise CloudError(400, "Enter a username.", "bad_username")
    cloud.throttle_check(key)
    found = cloud.db.one("SELECT id, EXISTS (SELECT 1 FROM trusted_only WHERE user_id=users.id) AS trusted_only FROM users WHERE username=? AND disabled=0", username)
    if found and not (manages and me.is_owner) and found["id"] != me.id:
        contacts = cloud.db.all("SELECT user_id, kind FROM contacts WHERE (user_id=? AND other_id=?) OR (user_id=? AND other_id=?)",
                                me.id, found["id"], found["id"], me.id)  # fmt: skip
        if any(c["kind"] == "blocked" and c["user_id"] == me.id for c in contacts):
            raise CloudError(403, "You blocked this account. Unblock it first, under Settings > Sharing.", "you_blocked")
        theirs = next((c["kind"] for c in contacts if c["user_id"] == found["id"]), "")
        if theirs == "blocked" or (found["trusted_only"] and theirs != "trusted"):
            found = None
    if found is None:
        cloud.throttle.fail(key)
        raise CloudError(404, "Nobody with that username takes files from you. Check the spelling, or ask them for it.", "no_person")
    return found["id"]


def changed(cloud: Cloud, me: User) -> None:
    """Makes open apps look again, and closes documents that someone may not see any more."""
    with cloud.db.tx() as c:
        c.execute("UPDATE drives SET rev=rev+1 WHERE owner_id=?", (me.id,))
    cloud.live.access_changed()


# ---- groups -------------------------------------------------------------------


@router.get("/groups")
def list_groups(request: Request, me: User = Depends(current_user)) -> list[dict]:
    """The groups that this person is in or manages. Only those who manage a group see who is in it."""
    db, out = cloud_of(request).db, []
    for g in db.all("SELECT * FROM groups ORDER BY name"):
        members = db.all("SELECT u.id, u.display_name FROM group_members m JOIN users u ON u.id=m.user_id WHERE m.group_id=? ORDER BY u.display_name", g["id"])
        manages, member = me.is_owner or g["created_by"] == me.id, any(m["id"] == me.id for m in members)
        if manages or member:
            out.append({"id": g["id"], "name": g["name"], "manages": manages, "member": member, "count": len(members),
                        "members": [dict(m) for m in members] if manages else []})  # fmt: skip
    return out


def need_group(cloud: Cloud, me: User, group_id: str) -> None:
    group = cloud.db.one("SELECT * FROM groups WHERE id=?", group_id)
    if group is None:
        raise not_found()
    if not me.is_owner and group["created_by"] != me.id:
        raise CloudError(403, "Only the person who made the group can change it.", "forbidden")


GroupName = Body(embed=True, min_length=1, max_length=60)


def group_name(name: str) -> str:
    if not name.strip():
        raise CloudError(400, "Enter a name for the group.", "bad_name")
    return name.strip()


@router.post("/groups")
def create_group(request: Request, name: str = GroupName, me: User = Depends(current_user)) -> dict:
    group_id = new_id()
    try:
        with cloud_of(request).db.tx() as c:
            c.execute("INSERT INTO groups VALUES (?,?,?)", (group_id, group_name(name), me.id))
    except sqlite3.IntegrityError as e:
        raise CloudError(409, "That group name is taken.", "exists") from e
    return {"id": group_id}


@router.put("/groups/{group_id}")
def rename_group(group_id: str, request: Request, name: str = GroupName, me: User = Depends(current_user)) -> dict:
    cloud = cloud_of(request)
    need_group(cloud, me, group_id)
    try:
        with cloud.db.tx() as c:
            c.execute("UPDATE groups SET name=? WHERE id=?", (group_name(name), group_id))
    except sqlite3.IntegrityError as e:
        raise CloudError(409, "That group name is taken.", "exists") from e
    return {"ok": True}


@router.delete("/groups/{group_id}")
def delete_group(group_id: str, request: Request, me: User = Depends(current_user)) -> dict:
    cloud = cloud_of(request)
    need_group(cloud, me, group_id)
    with cloud.db.tx() as c:
        c.execute("DELETE FROM groups WHERE id=?", (group_id,))
    changed(cloud, me)
    return {"ok": True}


@router.post("/groups/{group_id}/members")
def add_to_group(group_id: str, request: Request, username: str = Username, me: User = Depends(current_user)) -> dict:
    cloud = cloud_of(request)
    need_group(cloud, me, group_id)
    person = find_person(cloud, me, username, manages=True)
    with cloud.db.tx() as c:
        c.execute("INSERT OR IGNORE INTO group_members VALUES (?,?)", (group_id, person))
    changed(cloud, me)
    return {"ok": True}


@router.delete("/groups/{group_id}/members/{user_id}")
def remove_from_group(group_id: str, user_id: str, request: Request, me: User = Depends(current_user)) -> dict:
    """Also how someone leaves a group."""
    cloud = cloud_of(request)
    if user_id != me.id:
        need_group(cloud, me, group_id)
    with cloud.db.tx() as c:
        c.execute("DELETE FROM group_members WHERE group_id=? AND user_id=?", (group_id, user_id))
    changed(cloud, me)
    return {"ok": True}


# ---- who may share with me ------------------------------------------------------


@router.get("/me/sharing")
def my_sharing(request: Request, me: User = Depends(current_user)) -> dict:
    db = cloud_of(request).db
    rows = db.all("SELECT id, name, kind FROM contacts WHERE user_id=? ORDER BY name COLLATE NOCASE", me.id)
    lists = {kind: [{"id": r["id"], "name": r["name"]} for r in rows if r["kind"] == kind] for kind in ("trusted", "blocked")}
    return {"trusted_only": db.one("SELECT 1 FROM trusted_only WHERE user_id=?", me.id) is not None, **lists}


@router.put("/me/sharing")
def set_my_sharing(request: Request, trusted_only: bool = Body(embed=True), me: User = Depends(current_user)) -> dict:
    cloud = cloud_of(request)
    with cloud.db.tx() as c:
        c.execute("DELETE FROM trusted_only WHERE user_id=?", (me.id,))
        if trusted_only:
            c.execute("INSERT INTO trusted_only VALUES (?)", (me.id,))
    changed(cloud, me)
    return {"ok": True}


class ContactBody(BaseModel):
    kind: Literal["trusted", "blocked"]
    username: str = Field("", max_length=100)
    node_id: str = Field("", max_length=40)  # instead of a username: whoever shared this item with me


@router.post("/me/contacts")
def add_contact(body: ContactBody, request: Request, me: User = Depends(current_user)) -> dict:
    """An unknown username is kept like any other, so that nobody can test names here. It has no effect, also not
    when somebody takes that name later."""
    cloud, name = cloud_of(request), body.username.strip()
    if body.node_id:
        row = cloud.db.one(
            """SELECT u.id, u.display_name FROM reaches r JOIN nodes n ON n.id=r.node_id JOIN drives d ON d.id=n.drive_id
               JOIN users u ON u.id=COALESCE(d.owner_id, r.created_by) WHERE r.user_id=? AND r.node_id=? AND u.id<>?
               ORDER BY r.created_at DESC""",
            me.id, body.node_id, me.id,
        )  # fmt: skip
        if row is None:
            raise not_found()
        other, name = row["id"], row["display_name"]
    else:
        if not re.fullmatch(r"[A-Za-z0-9._-]{2,32}", name):
            raise CloudError(400, "Usernames have 2 to 32 letters, digits, dots, dashes or underscores.", "bad_username")
        row = cloud.db.one("SELECT id FROM users WHERE username=?", name)
        other = row["id"] if row else None
    if name.lower() == me.row["username"].lower() or other == me.id:
        raise CloudError(400, "That's your own account.", "own_account")
    with cloud.db.tx() as c:
        c.execute("DELETE FROM contacts WHERE user_id=? AND (other_id=? OR (other_id IS NULL AND name=? COLLATE NOCASE))", (me.id, other, name))
        if cloud.db.one("SELECT COUNT(*) AS n FROM contacts WHERE user_id=?", me.id)["n"] >= MAX_CONTACTS:
            raise CloudError(400, "That list is full. Remove someone first.", "full")
        c.execute("INSERT INTO contacts VALUES (?,?,?,?,?,?)", (new_id(), me.id, other, name, body.kind, now()))
    changed(cloud, me)
    return {"ok": True}


@router.delete("/me/contacts/{contact_id}")
def remove_contact(contact_id: str, request: Request, me: User = Depends(current_user)) -> dict:
    cloud = cloud_of(request)
    with cloud.db.tx() as c:
        c.execute("DELETE FROM contacts WHERE id=? AND user_id=?", (contact_id, me.id))
    changed(cloud, me)
    return {"ok": True}
