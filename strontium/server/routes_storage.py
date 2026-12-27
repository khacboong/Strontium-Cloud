"""Where everything is stored. Only on the server's own computer, because the folders are there."""

from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Request

from .context import Cloud, client_ip, cloud_of, owner_only, via_funnel
from .files import CloudError
from .storage import Mover

router = APIRouter(prefix="/api/storage")


def on_server(request: Request) -> bool:
    return not via_funnel(request) and client_ip(request) in ("127.0.0.1", "::1")


def allowed(request: Request) -> Cloud:
    """The owner, or whoever is setting up the server at its own computer."""
    cloud = cloud_of(request)
    if cloud.db.one("SELECT 1 FROM users LIMIT 1") is None and on_server(request):
        if request.method != "GET" and request.headers.get("x-strontium") != "1":
            raise CloudError(403, "Blocked a request from another website.", "csrf")
        return cloud
    owner_only(request)
    return cloud


def mover(request: Request, cloud: Cloud = Depends(allowed)) -> Mover:
    if request.method != "GET" and not on_server(request):
        raise CloudError(403, "Do this on the server's own computer.", "server_only")
    if cloud.mover is None:
        raise CloudError(409, "This server can't move its files.", "fixed")
    return cloud.mover


@router.get("")
def get_storage(request: Request, mover: Mover = Depends(mover)) -> dict:
    return {**mover.describe(), "here": on_server(request)}


@router.post("/check")
def check_storage(folder: str = Body(embed=True, max_length=4000), mover: Mover = Depends(mover)) -> dict:
    return mover.check(folder)


@router.post("/move")
def move_storage(request: Request, folder: str = Body(embed=True, max_length=4000), mover: Mover = Depends(mover)) -> dict:
    return mover.begin(folder, cloud_of(request).stop)


@router.post("/cancel")
def cancel_move(mover: Mover = Depends(mover)) -> dict:
    mover.cancel()
    return {"ok": True}


@router.post("/delete-old")
def delete_old(folder: str = Body(embed=True, max_length=4000), mover: Mover = Depends(mover)) -> dict:
    mover.delete_old(folder)
    return {"ok": True}
