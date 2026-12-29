"""Drives, folders, uploads, downloads, search, comments and versions."""

from __future__ import annotations

import errno
import re
import sqlite3
import threading
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Body, Depends, Request, Response, WebSocket
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from strontium.common import is_text_name

from . import previews
from .context import Cloud, User, authenticate, cloud_of, current_user, describe
from .db import new_id, now
from .files import ROLES, CloudError, clean_name, not_found
from .routes_people import Username, find_person

router = APIRouter(prefix="/api")
CHUNK = 8 * 1024 * 1024  # small enough for the request limits of every tunnel

# Types a browser can show without running anything inside them. All others are
# sent as plain text or as a download, so an uploaded page can't act as this site.
INERT = {"application/pdf"}


def serve(path, name: str, mime: str | None, sha: str, download: bool) -> FileResponse:
    mime = mime or "application/octet-stream"
    headers = {"ETag": f'"{sha}"', "Cache-Control": "private, no-cache", "X-Content-Sha256": sha}
    inert = mime in INERT or (mime.split("/")[0] in ("image", "video", "audio") and "svg" not in mime)
    if not inert:
        headers["Content-Security-Policy"] = "sandbox; default-src 'none'"
        if is_text_name(name) or mime.startswith("text/"):
            mime = "text/plain; charset=utf-8"
        else:
            download = True
    else:
        headers["Content-Security-Policy"] = "frame-ancestors 'self'"  # the browser's PDF viewer needs the rest open
    kind = "attachment" if download else "inline"
    headers["Content-Disposition"] = f"{kind}; filename*=UTF-8''{quote(name, safe='')}"
    if not path.exists():
        raise not_found()
    return FileResponse(path, media_type=mime, headers=headers)


def one(cloud: Cloud, me: User, node_id: str) -> dict:
    return describe(cloud, me.id, [cloud.db.one("SELECT * FROM nodes WHERE id=?", node_id)])[0]


# ---- drives -----------------------------------------------------------------


@router.get("/drives")
def drives(request: Request, me: User = Depends(current_user)) -> list[dict]:
    cloud = cloud_of(request)
    rows = cloud.db.all(
        """SELECT d.*, m.role AS my_role FROM drives d LEFT JOIN drive_members m ON m.drive_id=d.id AND m.user_id=?
           WHERE d.owner_id=? OR m.role IS NOT NULL ORDER BY d.kind, d.name""",
        me.id, me.id,
    )  # fmt: skip
    return [
        {"id": d["id"], "name": d["name"], "kind": d["kind"], "role": d["my_role"] or "manager", "rev": d["rev"],
         "quota": d["quota"], "used": cloud.files.drive_used(d["id"]), "root_id": cloud.files.root_of(d["id"])}
        for d in rows
    ]  # fmt: skip


@router.get("/revision")
def revision(request: Request, me: User = Depends(current_user)) -> dict:
    """One number that changes when anything the person can see may have changed."""
    db = cloud_of(request).db
    row = db.one(
        """SELECT (SELECT COALESCE(SUM(rev),0) FROM drives) AS r, (SELECT COUNT(*) FROM drives) AS d,
                  (SELECT COALESCE(MAX(rowid),0) FROM shares) + (SELECT COUNT(*) FROM shares) AS s"""
    )
    waiting = f"-{db.one('SELECT COUNT(*) AS n FROM signups')['n']}" if me.is_owner else ""
    return {"revision": f"{row['r']}-{row['d']}-{row['s']}{waiting}"}


class DriveBody(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    quota: int | None = Field(None, ge=0)


@router.post("/drives")
def create_drive(body: DriveBody, request: Request, me: User = Depends(current_user)) -> dict:
    cloud = cloud_of(request)
    if not me.is_owner:
        raise CloudError(403, "Ask the owner of this cloud to make a shared drive.", "forbidden")
    with cloud.db.tx() as c:
        drive_id = cloud.files.create_drive(clean_name(body.name), "shared", None, body.quota)
        c.execute("INSERT INTO drive_members VALUES (?,?,'manager')", (drive_id, me.id))
    return {"id": drive_id, "root_id": cloud.files.root_of(drive_id)}


def need_drive(cloud: Cloud, me: User, drive_id: str, role: str) -> sqlite3.Row:
    drive = cloud.db.one("SELECT * FROM drives WHERE id=? AND kind='shared'", drive_id)
    have = cloud.files.drive_role(me.id, drive_id)
    if drive is None or not have:
        raise not_found()
    if have < ROLES[role]:
        raise CloudError(403, "Only a manager of the drive can do that.", "forbidden")
    return drive


@router.patch("/drives/{drive_id}")
def edit_drive(drive_id: str, body: DriveBody, request: Request, me: User = Depends(current_user)) -> dict:
    cloud = cloud_of(request)
    drive = need_drive(cloud, me, drive_id, "manager")
    name = clean_name(body.name)
    quota = body.quota if me.is_owner else drive["quota"]
    with cloud.db.tx() as c:
        c.execute("UPDATE drives SET name=?, quota=?, rev=rev+1 WHERE id=?", (name, quota, drive_id))
        c.execute("UPDATE nodes SET name=? WHERE drive_id=? AND parent_id IS NULL", (name, drive_id))
    return {"ok": True}


@router.delete("/drives/{drive_id}")
def remove_drive(drive_id: str, request: Request, me: User = Depends(current_user)) -> dict:
    cloud = cloud_of(request)
    need_drive(cloud, me, drive_id, "manager")
    if cloud.files.children(cloud.files.root_of(drive_id)):
        raise CloudError(409, "Empty the drive before deleting it.", "not_empty")
    cloud.files.delete_drive(drive_id)
    return {"ok": True}


@router.get("/drives/{drive_id}/members")
def drive_members(drive_id: str, request: Request, me: User = Depends(current_user)) -> list[dict]:
    cloud = cloud_of(request)
    need_drive(cloud, me, drive_id, "viewer")
    return [
        dict(r)
        for r in cloud.db.all(
            """SELECT u.id, u.display_name, u.avatar IS NOT NULL AS has_avatar, m.role FROM drive_members m JOIN users u ON u.id=m.user_id
               WHERE m.drive_id=? ORDER BY u.display_name""",
            drive_id,
        )
    ]


@router.put("/drives/{drive_id}/members/{user_id}")
def set_drive_member(
    drive_id: str, user_id: str, request: Request,
    role: Literal["viewer", "commenter", "editor", "manager", "none"] = Body(embed=True), me: User = Depends(current_user),
) -> dict:  # fmt: skip
    cloud = cloud_of(request)
    need_drive(cloud, me, drive_id, "viewer" if user_id == me.id and role == "none" else "manager")
    if cloud.db.one("SELECT 1 FROM drive_members WHERE drive_id=? AND user_id=?", drive_id, user_id) is None:
        raise not_found()
    with cloud.db.tx() as c:
        c.execute("DELETE FROM drive_members WHERE drive_id=? AND user_id=?", (drive_id, user_id))
        if role != "none":
            c.execute("INSERT INTO drive_members VALUES (?,?,?)", (drive_id, user_id, role))
        if not cloud.db.one("SELECT 1 FROM drive_members WHERE drive_id=? AND role='manager'", drive_id):
            raise CloudError(400, "A shared drive needs at least one manager.", "last_manager")
        c.execute("UPDATE drives SET rev=rev+1 WHERE id=?", (drive_id,))
    cloud.live.access_changed()
    return {"ok": True}


@router.post("/drives/{drive_id}/members")
def add_drive_member(drive_id: str, request: Request, username: str = Username, me: User = Depends(current_user)) -> dict:
    cloud = cloud_of(request)
    need_drive(cloud, me, drive_id, "manager")
    person = find_person(cloud, me, username, manages=True)
    with cloud.db.tx() as c:
        c.execute("INSERT OR IGNORE INTO drive_members VALUES (?,?,'editor')", (drive_id, person))
        c.execute("UPDATE drives SET rev=rev+1 WHERE id=?", (drive_id,))
    return {"ok": True}


# ---- pages ------------------------------------------------------------------


def visible(cloud: Cloud, me: User, rows: list[sqlite3.Row], trashed: bool = False) -> list[dict]:
    keep = [r for r in rows if (a := cloud.files.access(me.id, r["id"]))[0] and a[1] == trashed]
    return describe(cloud, me.id, keep)


@router.get("/shared")
def shared_with_me(request: Request, me: User = Depends(current_user)) -> list[dict]:
    cloud = cloud_of(request)
    rows = cloud.db.all(
        """SELECT n.*, MAX(r.created_at) AS shared_at, u.display_name AS sharer
           FROM reaches r JOIN nodes n ON n.id=r.node_id JOIN drives d ON d.id=n.drive_id
           LEFT JOIN users u ON u.id=COALESCE(d.owner_id, r.created_by)
           WHERE r.user_id=? AND d.owner_id IS NOT ?
           GROUP BY n.id ORDER BY shared_at DESC""",
        me.id, me.id,
    )  # fmt: skip
    extra = {r["id"]: r for r in rows}
    return [{**n, "shared_by": extra[n["id"]]["sharer"], "shared_at": extra[n["id"]]["shared_at"]} for n in visible(cloud, me, rows)]


@router.get("/recent")
def recent(request: Request, me: User = Depends(current_user)) -> list[dict]:
    cloud = cloud_of(request)
    rows = cloud.db.all(
        """SELECT n.*, MAX(a.at) AS touched FROM activity a JOIN nodes n ON n.id=a.node_id
           WHERE n.kind='file' GROUP BY n.id ORDER BY touched DESC LIMIT 400"""
    )
    return visible(cloud, me, rows)[:100]


@router.get("/starred")
def starred(request: Request, me: User = Depends(current_user)) -> list[dict]:
    cloud = cloud_of(request)
    return visible(cloud, me, cloud.db.all("SELECT n.* FROM stars s JOIN nodes n ON n.id=s.node_id WHERE s.user_id=? ORDER BY n.name_key", me.id))


@router.get("/photos")
def photos(request: Request, before: float = 1e18, me: User = Depends(current_user)) -> list[dict]:
    """The person's own photos and videos, newest first."""
    cloud = cloud_of(request)
    rows = cloud.db.all(
        """SELECT n.* FROM nodes n JOIN drives d ON d.id=n.drive_id
           WHERE d.owner_id=? AND n.kind='file' AND (n.mime LIKE 'image/%' OR n.mime LIKE 'video/%') AND n.modified_at < ?
           ORDER BY n.modified_at DESC LIMIT 500""",
        me.id, before,
    )  # fmt: skip
    return visible(cloud, me, rows)


@router.get("/trash")
def trash(request: Request, me: User = Depends(current_user)) -> list[dict]:
    cloud = cloud_of(request)
    return visible(cloud, me, cloud.db.all("SELECT * FROM nodes WHERE trashed_at IS NOT NULL ORDER BY trashed_at DESC"), True)


@router.post("/trash/empty")
def empty_trash(request: Request, me: User = Depends(current_user)) -> dict:
    """Empties the trash of the person's own drive. Shared drives are left alone."""
    cloud = cloud_of(request)
    rows = cloud.db.all(
        "SELECT n.id FROM nodes n JOIN drives d ON d.id=n.drive_id WHERE d.owner_id=? AND n.trashed_at IS NOT NULL", me.id
    )
    for row in rows:
        cloud.files._purge(row["id"])
    return {"deleted": len(rows)}


@router.get("/search")
def search(request: Request, q: str, me: User = Depends(current_user)) -> list[dict]:
    cloud = cloud_of(request)
    return describe(cloud, me.id, cloud.files.search(me.id, q)) if q.strip() else []


# ---- files and folders --------------------------------------------------------


@router.get("/nodes/{node_id}")
def get_node(node_id: str, request: Request, me: User = Depends(current_user)) -> dict:
    cloud = cloud_of(request)
    cloud.files.need(me.id, node_id, trashed=True)
    path = [{"id": n["id"], "name": n["name"]} for n in cloud.files.path_to(me.id, node_id)]
    return {**one(cloud, me, node_id), "path": path}


@router.get("/nodes/{node_id}/children")
def get_children(node_id: str, request: Request, me: User = Depends(current_user)) -> list[dict]:
    cloud = cloud_of(request)
    cloud.files.need(me.id, node_id)
    return describe(cloud, me.id, cloud.files.children(node_id), cloud.files.access(me.id, node_id)[0])


@router.get("/nodes/{node_id}/tree")
def get_tree(node_id: str, request: Request, me: User = Depends(current_user)) -> list[dict]:
    """Everything below a folder in one flat list, for sync."""
    cloud = cloud_of(request)
    cloud.files.need(me.id, node_id)
    keys = ("id", "parent_id", "kind", "name", "size", "sha256", "version", "modified_at")
    return [{k: n[k] for k in keys} for n in cloud.files.tree(node_id)]


class FolderBody(BaseModel):
    parent_id: str
    name: str
    exist_ok: bool = False


@router.post("/folders")
def create_folder(body: FolderBody, request: Request, me: User = Depends(current_user)) -> dict:
    cloud = cloud_of(request)
    return one(cloud, me, cloud.files.make_folder(me.id, body.parent_id, body.name, body.exist_ok))


class TextBody(BaseModel):
    parent_id: str
    name: str
    text: str = Field("", max_length=2_000_000)


@router.post("/files")
def create_text_file(body: TextBody, request: Request, me: User = Depends(current_user)) -> dict:
    cloud = cloud_of(request)
    parent = cloud.files.need(me.id, body.parent_id, "editor")
    node_id = cloud.files.add_bytes(me.id, body.text.encode(), parent_id=parent["id"], name=body.name, on_conflict="fail")
    return one(cloud, me, node_id)


class NodePatch(BaseModel):
    name: str | None = None
    parent_id: str | None = None


@router.patch("/nodes/{node_id}")
def edit_node(node_id: str, body: NodePatch, request: Request, me: User = Depends(current_user)) -> dict:
    cloud = cloud_of(request)
    if body.parent_id:
        cloud.files.move(me.id, node_id, body.parent_id, body.name)
    elif body.name:
        cloud.files.rename(me.id, node_id, body.name)
    return one(cloud, me, node_id)


@router.post("/nodes/{node_id}/copy")
def copy_node(node_id: str, request: Request, parent_id: str = Body(embed=True), me: User = Depends(current_user)) -> dict:
    cloud = cloud_of(request)
    return one(cloud, me, cloud.files.copy(me.id, node_id, parent_id))


@router.delete("/nodes/{node_id}")
def delete_node(node_id: str, request: Request, forever: bool = False, me: User = Depends(current_user)) -> dict:
    files = cloud_of(request).files
    (files.delete_forever if forever else files.trash)(me.id, node_id)
    return {"ok": True}


@router.post("/nodes/{node_id}/restore")
def restore_node(node_id: str, request: Request, me: User = Depends(current_user)) -> dict:
    cloud_of(request).files.untrash(me.id, node_id)
    return {"ok": True}


@router.put("/nodes/{node_id}/star")
def star(node_id: str, request: Request, on: bool = Body(embed=True), me: User = Depends(current_user)) -> dict:
    cloud = cloud_of(request)
    cloud.files.need(me.id, node_id)
    with cloud.db.tx() as c:
        c.execute("DELETE FROM stars WHERE user_id=? AND node_id=?", (me.id, node_id))
        if on:
            c.execute("INSERT INTO stars VALUES (?,?)", (me.id, node_id))
    return {"ok": True}


# ---- uploads ------------------------------------------------------------------


class UploadBody(BaseModel):
    parent_id: str | None = None
    node_id: str | None = None
    name: str = ""
    size: int = Field(ge=0)
    modified_at: float | None = Field(None, ge=0, le=1e11)
    on_conflict: Literal["version", "rename", "fail"] = "version"
    if_version: int | None = None
    unpack: bool = False


@router.post("/uploads")
def start_upload(body: UploadBody, request: Request, me: User = Depends(current_user)) -> dict:
    if body.unpack and body.node_id:
        raise CloudError(400, "A folder can't replace a file.", "bad_upload")
    upload_id = cloud_of(request).files.start_upload(
        me.id, parent_id=body.parent_id, node_id=body.node_id, name=body.name, size=body.size,
        modified=body.modified_at, on_conflict=body.on_conflict, if_version=body.if_version, unpack=body.unpack,
    )  # fmt: skip
    return {"id": upload_id, "offset": 0, "chunk": CHUNK}


@router.get("/uploads/{upload_id}")
def upload_status(upload_id: str, request: Request, me: User = Depends(current_user)) -> dict:
    _, path = cloud_of(request).files.upload(me.id, upload_id)
    return {"id": upload_id, "offset": path.stat().st_size, "chunk": CHUNK}


@router.put("/uploads/{upload_id}")
async def upload_chunk(upload_id: str, offset: int, request: Request) -> dict:
    me = await run_in_threadpool(authenticate, request)
    row, path = await run_in_threadpool(cloud_of(request).files.upload, me.id, upload_id)
    with path.open("r+b") as f:
        end = f.seek(0, 2)
        if offset != end:
            raise CloudError(409, "The upload continued somewhere else.", "wrong_offset")
        try:
            async for part in request.stream():
                if end + len(part) > row["size"] or end + len(part) - offset > CHUNK * 2:
                    f.truncate(offset)
                    raise CloudError(413, "The upload is larger than announced.", "too_large")
                await run_in_threadpool(f.write, part)
                end += len(part)
        except ClientDisconnect:
            pass  # keep what arrived, the client asks for the offset and goes on
        except OSError as e:
            if e.errno != errno.ENOSPC:
                raise
            f.truncate(offset)
            raise CloudError(507, "The disk of the home cloud is full.", "disk_full") from e
    return {"offset": end}


@router.post("/uploads/{upload_id}/finish")
def finish_upload(
    upload_id: str, request: Request, sha256: str = Body(embed=True, pattern="^[0-9a-fA-F]{64}$"),
    parent_id: str | None = Body(None, embed=True), me: User = Depends(current_user),
) -> dict:  # fmt: skip
    """Compares the SHA-256 of what arrived with the original's. Folders are unpacked in the background.

    parent_id is where it goes when the person chose another folder during the upload.
    """
    cloud = cloud_of(request)
    row, _ = cloud.files.upload(me.id, upload_id)
    if row["unpack"]:
        job_id = new_id()
        job = {"user": me.id, "state": "working", "at": now()}
        with cloud.jobs_lock:
            for old in [k for k, j in cloud.jobs.items() if now() - j["at"] > 86400]:
                del cloud.jobs[old]
            cloud.jobs[job_id] = job

        def progress(done: int, total: int) -> None:
            job.update(done=done, total=total)

        def work() -> None:
            try:
                job["node"] = one(cloud, me, cloud.files.finish_upload(me.id, upload_id, sha256, parent_id, progress))
                job["state"] = "done"
            except CloudError as e:
                job.update(state="error", message=e.message, code=e.code)
            except Exception:
                job.update(state="error", message="The folder couldn't be unpacked.", code="error")
                raise

        threading.Thread(target=work, daemon=True).start()
        return {"job": job_id}
    node_id = cloud.files.finish_upload(me.id, upload_id, sha256, parent_id)
    cloud.live.file_changed(node_id)
    return one(cloud, me, node_id)


@router.get("/jobs/{job_id}")
def job_status(job_id: str, request: Request, me: User = Depends(current_user)) -> dict:
    job = cloud_of(request).jobs.get(job_id)
    if job is None or job["user"] != me.id:
        raise not_found()
    return {k: v for k, v in job.items() if k not in ("user", "at")}


# ---- downloads and previews -----------------------------------------------------


@router.get("/nodes/{node_id}/content")
def content(node_id: str, request: Request, version: int | None = None, download: bool = False, me: User = Depends(current_user)) -> Response:
    cloud = cloud_of(request)
    node = cloud.files.need(me.id, node_id)
    if node["kind"] != "file":
        raise CloudError(400, "That is a folder.", "not_file")
    sha = node["sha256"]
    if version is not None:
        row = cloud.db.one("SELECT sha256 FROM versions WHERE node_id=? AND number=?", node_id, version)
        if row is None:
            raise not_found()
        sha = row["sha256"]
    return serve(cloud.files.blob(sha), node["name"], node["mime"], sha, download)


@router.get("/nodes/{node_id}/thumb")
def thumb(node_id: str, request: Request, size: int = 400, me: User = Depends(current_user)) -> Response:
    cloud = cloud_of(request)
    node = cloud.files.need(me.id, node_id)
    return thumb_response(cloud, node, size)


def thumb_response(cloud: Cloud, node: sqlite3.Row, size: int) -> Response:
    if not (node["mime"] or "").startswith("image/"):
        raise CloudError(415, "There is no picture to show for this file.", "no_preview")
    path = previews.thumbnail(cloud.files, node["sha256"], size)
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


@router.get("/nodes/{node_id}/preview")
def preview(node_id: str, request: Request, me: User = Depends(current_user)) -> Response:
    cloud = cloud_of(request)
    return preview_response(cloud, cloud.files.need(me.id, node_id))


def preview_response(cloud: Cloud, node: sqlite3.Row) -> Response:
    if node["kind"] != "file":
        raise CloudError(415, "This kind of file has no preview.", "no_preview")
    path, mime = previews.document(cloud.files, node["name"], node["sha256"])
    headers = {"Cache-Control": "private, max-age=600", "Content-Security-Policy": "frame-ancestors 'self'"}
    if mime == "text/html":
        headers["Content-Security-Policy"] = "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:"
    return FileResponse(path, media_type=mime, headers=headers)


@router.get("/nodes/{node_id}/video")
def video(node_id: str, request: Request, me: User = Depends(current_user)) -> dict:
    cloud = cloud_of(request)
    return cloud.videos.describe(video_of(cloud.files.need(me.id, node_id)))


@router.get("/nodes/{node_id}/video/{name}")
async def video_part(node_id: str, name: str, request: Request, me: User = Depends(current_user)) -> Response:
    cloud = cloud_of(request)
    return await video_response(cloud, request, await run_in_threadpool(cloud.files.need, me.id, node_id), name)


def video_of(node: sqlite3.Row) -> str:
    if not (node["mime"] or "").startswith("video/"):
        raise CloudError(415, "This isn't a video.", "no_video")
    return node["sha256"]


async def video_response(cloud: Cloud, request: Request, node: sqlite3.Row, name: str, query: str = "") -> Response:
    """all.m3u8 lists the qualities, 720.m3u8 the pieces of one, and 720-0.ts is the first piece."""
    sha = video_of(node)
    wanted = re.fullmatch(r"(all|\d{2,4})\.m3u8|(\d{2,4})-(\d{1,6})\.ts", name, re.ASCII)
    if not wanted:
        raise not_found()
    if wanted[3]:
        path = await cloud.videos.piece(sha, int(wanted[2]), int(wanted[3]), request.is_disconnected)
        return FileResponse(path, media_type="video/mp2t")
    if wanted[1] == "all":
        text = await run_in_threadpool(cloud.videos.playlist, sha, query)
    else:
        text = await run_in_threadpool(cloud.videos.pieces, sha, int(wanted[1]), query)
    return Response(text, media_type="application/vnd.apple.mpegurl")


def zip_response(cloud: Cloud, request: Request, node_ids: list[str], name: str) -> Response:
    plan, start = cloud.files.zip_plan(node_ids), 0
    headers = {
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name + '.zip', safe='')}",
        "ETag": f'"{plan.etag}"', "Accept-Ranges": "bytes", "Cache-Control": "private, no-cache",
    }  # fmt: skip
    wanted = re.fullmatch(r"bytes=(\d{1,18})-", request.headers.get("range", ""))  # what continues a download asks for
    if wanted and request.headers.get("if-range", headers["ETag"]) == headers["ETag"]:
        start = int(wanted[1])
        if start >= plan.size:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{plan.size}"})
        headers["Content-Range"] = f"bytes {start}-{plan.size - 1}/{plan.size}"
    headers["Content-Length"] = str(plan.size - start)
    status = 206 if "Content-Range" in headers else 200
    return StreamingResponse(plan.stream(start), status_code=status, media_type="application/zip", headers=headers)


@router.get("/zip")
def download_zip(request: Request, ids: str, me: User = Depends(current_user)) -> Response:
    cloud, node_ids = cloud_of(request), ids.split(",")[:500]
    names = [cloud.files.need(me.id, i)["name"] for i in node_ids]
    return zip_response(cloud, request, node_ids, names[0] if len(names) == 1 else "Strontium Cloud")


# ---- versions, comments, activity ---------------------------------------------


@router.get("/nodes/{node_id}/versions")
def versions(node_id: str, request: Request, me: User = Depends(current_user)) -> list[dict]:
    cloud = cloud_of(request)
    cloud.files.need(me.id, node_id)
    rows = cloud.db.all(
        """SELECT v.number, v.size, v.sha256, v.created_at, v.note, u.display_name AS by FROM versions v
           LEFT JOIN users u ON u.id=v.created_by WHERE v.node_id=? ORDER BY v.number DESC""",
        node_id,
    )
    return [{**dict(r), "note": "Live edit" if r["note"].startswith("Live edit") else r["note"]} for r in rows]


@router.post("/nodes/{node_id}/versions/{number}/restore")
def restore_version(node_id: str, number: int, request: Request, me: User = Depends(current_user)) -> dict:
    cloud = cloud_of(request)
    cloud.files.restore_version(me.id, node_id, number)
    cloud.live.file_changed(node_id)
    return one(cloud, me, node_id)


@router.get("/nodes/{node_id}/comments")
def comments(node_id: str, request: Request, me: User = Depends(current_user)) -> list[dict]:
    cloud = cloud_of(request)
    cloud.files.need(me.id, node_id)
    rows = cloud.db.all(
        """SELECT c.id, c.body, c.created_at, c.user_id, u.display_name AS by FROM comments c
           LEFT JOIN users u ON u.id=c.user_id WHERE c.node_id=? ORDER BY c.created_at""",
        node_id,
    )
    return [{**dict(r), "mine": r["user_id"] == me.id} for r in rows]


@router.post("/nodes/{node_id}/comments")
def add_comment(
    node_id: str, request: Request, body: str = Body(embed=True, min_length=1, max_length=5000), me: User = Depends(current_user)
) -> dict:
    cloud = cloud_of(request)
    cloud.files.need(me.id, node_id, "commenter")
    comment_id = new_id()
    with cloud.db.tx() as c:
        c.execute("INSERT INTO comments VALUES (?,?,?,?,?)", (comment_id, node_id, me.id, body.strip(), now()))
        cloud.files.log(node_id, me.id, "commented")
    return {"id": comment_id}


@router.delete("/nodes/{node_id}/comments/{comment_id}")
def delete_comment(node_id: str, comment_id: str, request: Request, me: User = Depends(current_user)) -> dict:
    cloud = cloud_of(request)
    cloud.files.need(me.id, node_id)
    manager = cloud.files.access(me.id, node_id)[0] >= ROLES["manager"]
    with cloud.db.tx() as c:
        c.execute(
            "DELETE FROM comments WHERE id=? AND node_id=? AND (user_id=? OR ?)", (comment_id, node_id, me.id, manager)
        )
    return {"ok": True}


@router.get("/nodes/{node_id}/activity")
def activity(node_id: str, request: Request, me: User = Depends(current_user)) -> list[dict]:
    cloud = cloud_of(request)
    cloud.files.need(me.id, node_id)
    rows = cloud.db.all(
        """SELECT a.action, a.detail, a.at, u.display_name AS by FROM activity a LEFT JOIN users u ON u.id=a.user_id
           WHERE a.node_id=? ORDER BY a.at DESC, a.id DESC LIMIT 100""",
        node_id,
    )
    return [dict(r) for r in rows]


@router.websocket("/live/{node_id}")
async def live(ws: WebSocket, node_id: str) -> None:
    cloud = cloud_of(ws)
    try:
        me = await run_in_threadpool(authenticate, ws)
        await run_in_threadpool(cloud.files.need, me.id, node_id)
    except CloudError as e:
        await ws.close(4401 if e.status == 401 else 4403)
        return
    await ws.accept()
    try:
        await cloud.live.run(ws, me, node_id)
    except CloudError as e:
        await ws.send_json({"t": "fatal", "message": e.message})
        await ws.close(4415)


