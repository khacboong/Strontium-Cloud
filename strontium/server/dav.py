"""A small WebDAV server, so phones and other apps can sync and back up photos.

Many existing apps speak WebDAV. They sign in with an app password made in the
profile, because they can't do two-factor login.
"""

from __future__ import annotations

import base64
import binascii
import re
import sqlite3
from email.utils import formatdate
from urllib.parse import quote, unquote, urlsplit
from xml.sax.saxutils import escape

from fastapi import APIRouter, Request, Response
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool

from . import security
from .context import Cloud, client_ip, cloud_of, find_session, need_open, via_funnel
from .db import new_id
from .files import CloudError

router = APIRouter()
METHODS = ["OPTIONS", "GET", "HEAD", "PUT", "DELETE", "PROPFIND", "PROPPATCH", "MKCOL", "MOVE", "COPY", "LOCK", "UNLOCK"]


def sign_in(request: Request) -> str:
    cloud = cloud_of(request)
    key = f"dav {client_ip(request)}"
    cloud.throttle_check(key)
    scheme, _, encoded = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "basic":
        raise CloudError(401, "Sign in first.", "signed_out")
    try:
        username, _, password = base64.b64decode(encoded).decode().partition(":")
    except (binascii.Error, UnicodeDecodeError) as e:
        raise CloudError(401, "Sign in first.", "signed_out") from e
    found = find_session(cloud, security.clean_code(password), "app")
    if found is None or found[1]["username"].lower() != username.strip().lower():
        cloud.throttle.fail(key)
        raise CloudError(401, "Wrong username or app password.", "wrong_login")
    if via_funnel(request) and not found[0]["trusted"]:
        need_open(request)
    return found[1]["id"]


def drives_of(cloud: Cloud, user_id: str) -> dict[str, str]:
    """Top-level folder name -> root node id."""
    rows = cloud.db.all(
        """SELECT d.id, d.name, d.kind FROM drives d LEFT JOIN drive_members m ON m.drive_id=d.id AND m.user_id=?
           WHERE d.owner_id=? OR m.role IS NOT NULL ORDER BY d.kind, d.created_at""",
        user_id, user_id,
    )  # fmt: skip
    out: dict[str, str] = {}
    for d in rows:
        name, n = d["name"], 1
        while name in out:
            n += 1
            name = f"{d['name']} ({n})"
        out[name] = cloud.files.root_of(d["id"])
    return out


def split(path: str) -> list[str]:
    return [p for p in path.split("/") if p]


def find(cloud: Cloud, user_id: str, parts: list[str]) -> sqlite3.Row:
    root = drives_of(cloud, user_id).get(parts[0]) if parts else None
    if root is None:
        raise CloudError(404, "Not found.", "not_found")
    node = cloud.db.one("SELECT * FROM nodes WHERE id=?", root)
    for part in parts[1:]:
        node = cloud.files.child(node["id"], part)
        if node is None:
            raise CloudError(404, "Not found.", "not_found")
    return node


def find_parent(cloud: Cloud, user_id: str, parts: list[str]) -> sqlite3.Row:
    if len(parts) < 2:
        raise CloudError(403, "Choose a folder inside a drive.", "is_root")
    try:
        parent = find(cloud, user_id, parts[:-1])
    except CloudError as e:
        raise CloudError(409, "The folder doesn't exist.", "no_parent") from e
    if parent["kind"] != "folder":
        raise CloudError(409, "That isn't a folder.", "not_folder")
    return cloud.files.need(user_id, parent["id"], "editor")


def entry(href: str, node: sqlite3.Row | None, name: str) -> str:
    folder = node is None or node["kind"] == "folder"
    props = [f"<D:displayname>{escape(name)}</D:displayname>"]
    if folder:
        props.append("<D:resourcetype><D:collection/></D:resourcetype>")
    else:
        props.append("<D:resourcetype/>")
        props.append(f"<D:getcontentlength>{node['size']}</D:getcontentlength>")
        props.append(f"<D:getcontenttype>{escape(node['mime'] or 'application/octet-stream')}</D:getcontenttype>")
        props.append(f'<D:getetag>"{node["sha256"]}"</D:getetag>')
    if node is not None:
        props.append(f"<D:getlastmodified>{formatdate(node['modified_at'], usegmt=True)}</D:getlastmodified>")
        props.append(f"<D:creationdate>{formatdate(node['created_at'], usegmt=True)}</D:creationdate>")
    href = quote(href) + ("/" if folder and not href.endswith("/") else "")
    return (
        f"<D:response><D:href>{escape(href)}</D:href><D:propstat><D:prop>{''.join(props)}</D:prop>"
        "<D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>"
    )


def propfind(cloud: Cloud, user_id: str, parts: list[str], depth: str) -> Response:
    base = "/dav/" + "/".join(parts)
    out = []
    if not parts:
        out.append(entry(base, None, "Strontium Cloud"))
        if depth != "0":
            for name, root in drives_of(cloud, user_id).items():
                out.append(entry(base + name, cloud.db.one("SELECT * FROM nodes WHERE id=?", root), name))
    else:
        node = find(cloud, user_id, parts)
        cloud.files.need(user_id, node["id"])
        out.append(entry(base, node, parts[-1]))
        if depth != "0" and node["kind"] == "folder":
            out += [entry(f"{base}/{n['name']}", n, n["name"]) for n in cloud.files.children(node["id"])]
    xml = f'<?xml version="1.0" encoding="utf-8"?><D:multistatus xmlns:D="DAV:">{"".join(out)}</D:multistatus>'
    return Response(xml, status_code=207, media_type="application/xml; charset=utf-8")


def handle(request: Request, user_id: str, parts: list[str]) -> Response:
    cloud, method = cloud_of(request), request.method
    files = cloud.files
    if method == "PROPFIND":
        return propfind(cloud, user_id, parts, request.headers.get("depth", "1"))
    if method in ("GET", "HEAD"):
        node = files.need(user_id, find(cloud, user_id, parts)["id"])
        if node["kind"] == "folder":
            return Response("This is a WebDAV folder. Open it in a WebDAV app.", media_type="text/plain")
        return FileResponse(
            files.blob(node["sha256"]), media_type="application/octet-stream",
            headers={"ETag": f'"{node["sha256"]}"', "Content-Disposition": "attachment", "Content-Security-Policy": "sandbox"},
        )  # fmt: skip
    if method == "MKCOL":
        parent = find_parent(cloud, user_id, parts)
        if files.child(parent["id"], parts[-1]):
            return Response(status_code=405)
        files.make_folder(user_id, parent["id"], parts[-1])
        return Response(status_code=201)
    if method == "DELETE":
        files.trash(user_id, find(cloud, user_id, parts)["id"])
        return Response(status_code=204)
    if method in ("MOVE", "COPY"):
        destination = split(unquote(urlsplit(request.headers.get("destination", "")).path))
        if destination[:1] != ["dav"]:
            raise CloudError(400, "Bad destination.", "bad_destination")
        destination = destination[1:]
        node = find(cloud, user_id, parts)
        parent = find_parent(cloud, user_id, destination)
        existing = files.child(parent["id"], destination[-1])
        replace = existing is not None and existing["id"] != node["id"]
        if replace:
            if request.headers.get("overwrite", "T").upper() == "F":
                return Response(status_code=412)
            files.trash(user_id, existing["id"])
        if method == "MOVE":
            files.move(user_id, node["id"], parent["id"], destination[-1])
        else:
            files.copy(user_id, node["id"], parent["id"], destination[-1])
        return Response(status_code=204 if replace else 201)
    if method == "LOCK":
        # Windows and macOS refuse to write without a lock. Versions protect against overwrites here.
        token = f"opaquelocktoken:{new_id()}"
        xml = (
            '<?xml version="1.0" encoding="utf-8"?><D:prop xmlns:D="DAV:"><D:lockdiscovery><D:activelock>'
            "<D:locktype><D:write/></D:locktype><D:lockscope><D:exclusive/></D:lockscope><D:depth>infinity</D:depth>"
            f"<D:timeout>Second-3600</D:timeout><D:locktoken><D:href>{token}</D:href></D:locktoken>"
            "</D:activelock></D:lockdiscovery></D:prop>"
        )
        return Response(xml, media_type="application/xml", headers={"Lock-Token": f"<{token}>"})
    if method == "UNLOCK":
        return Response(status_code=204)
    if method == "PROPPATCH":
        body = '<?xml version="1.0"?><D:multistatus xmlns:D="DAV:"></D:multistatus>'
        return Response(body, status_code=207, media_type="application/xml")
    return Response(status_code=405)


def modified_header(request: Request) -> float | None:
    """Sync apps send the original date of a photo in this ownCloud header."""
    value = request.headers.get("x-oc-mtime", "")
    return float(value) if re.fullmatch(r"\d{1,11}(\.\d+)?", value) else None


@router.api_route("/dav/{path:path}", methods=METHODS, include_in_schema=False)
@router.api_route("/dav", methods=METHODS, include_in_schema=False)
async def dav(request: Request, path: str = "") -> Response:
    if request.method == "OPTIONS":
        return Response(headers={"DAV": "1, 2", "Allow": ", ".join(METHODS), "MS-Author-Via": "DAV"})
    cloud, parts = cloud_of(request), split(path)
    try:
        user_id = await run_in_threadpool(sign_in, request)
        if request.method != "PUT":
            return await run_in_threadpool(handle, request, user_id, parts)
        parent = await run_in_threadpool(find_parent, cloud, user_id, parts)
        existed = await run_in_threadpool(cloud.files.child, parent["id"], parts[-1])
        if existed and existed["kind"] == "folder":
            return Response(status_code=405)
        announced = request.headers.get("content-length", "0")
        await run_in_threadpool(cloud.files.check_quota, parent["drive_id"], int(announced) if announced.isdigit() else 0)
        tmp = cloud.files.incoming / f"{new_id()}.tmp"
        try:
            size = 0
            with tmp.open("wb") as f:
                async for chunk in request.stream():
                    size += len(chunk)
                    await run_in_threadpool(f.write, chunk)
                    if size % (64 << 20) < len(chunk):  # also stops uploads that hide their size
                        await run_in_threadpool(cloud.files.check_quota, parent["drive_id"], size, True)
            if announced.isdigit() and "content-length" in request.headers and size != int(announced):
                raise CloudError(400, "The upload was cut off.", "incomplete")
            node_id = await run_in_threadpool(
                lambda: cloud.files.add_content(
                    user_id, tmp, parent_id=parent["id"], name=parts[-1], modified=modified_header(request)
                )
            )
            await run_in_threadpool(cloud.live.file_changed, node_id)
        finally:
            tmp.unlink(missing_ok=True)
        return Response(status_code=204 if existed else 201)
    except CloudError as e:
        headers = {"WWW-Authenticate": 'Basic realm="Strontium Cloud"'} if e.status == 401 else {}
        return Response(e.message, status_code=e.status, headers=headers, media_type="text/plain")
