"""The apps people can install, and the newest version for apps that look for updates."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import FileResponse

from strontium import apps

from .context import User, authenticate, cloud_of, current_user, via_funnel
from .files import CloudError

router = APIRouter(prefix="/api/apps")


def newest(request: Request, system: str):
    """At home an app may look before anyone has signed in. From outside it has to be signed in."""
    if via_funnel(request):
        authenticate(request)
    found = apps.published(cloud_of(request).data / "apps", system)
    if found is None:
        raise CloudError(404, "There is no app for this system yet.", "no_app")
    return found


@router.get("")
def list_apps(request: Request, _: User = Depends(current_user)) -> list[dict]:
    folder, listed = cloud_of(request).data / "apps", []
    for system, name in apps.SYSTEMS.items():
        found = apps.published(folder, system)
        listed.append({
            "system": system, "name": name, "version": found[1]["version"] if found else None, "size": found[1]["size"] if found else 0,
            "file": f"Strontium Cloud {found[1]['version']} ({name}).zip" if found else "",
        })  # fmt: skip
    return listed


@router.get("/{system}")
def newest_app(system: str, request: Request) -> dict:
    return newest(request, system)[0]


@router.get("/{system}/download")
def download_app(system: str, request: Request) -> Response:
    _, manifest, path = newest(request, system)
    name = quote(f"Strontium Cloud {manifest['version']} ({apps.SYSTEMS[system]}).zip", safe="")
    headers = {
        "ETag": f'"{manifest["sha256"]}"', "X-Content-Sha256": manifest["sha256"], "Cache-Control": "private, no-cache",
        "Content-Disposition": f"attachment; filename*=UTF-8''{name}",
    }  # fmt: skip
    return FileResponse(path, media_type="application/octet-stream", headers=headers)
