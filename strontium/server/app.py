"""Puts the server together and guards its edges."""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import re
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from . import (
    dav,
    routes_accounts,
    routes_apps,
    routes_files,
    routes_login,
    routes_people,
    routes_sharing,
    routes_storage,
)
from .context import Cloud
from .files import CloudError

log = logging.getLogger("strontium")
WEB = Path(__file__).parent.parent / "web"
MAX_BODY = 12 * 1024 * 1024
PAGE_CSP = (
    "default-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; frame-src 'self' blob:; object-src 'none'; "
    "base-uri 'none'; form-action 'self'; frame-ancestors 'self'"
)


def create_app(cloud: Cloud) -> FastAPI:
    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        async def daily():
            while True:
                try:
                    await run_in_threadpool(cloud.files.housekeeping)
                except Exception:
                    log.exception("housekeeping failed")
                await asyncio.sleep(86400)

        task = asyncio.create_task(daily())
        cloud.funnel.start()
        yield
        cloud.files.stopping.set()
        cloud.videos.close()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task  # housekeeping may be in the middle of something
        await cloud.live.save_all()
        await run_in_threadpool(cloud.funnel.stop, True)

    app = FastAPI(title="Strontium Cloud", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.cloud = cloud

    @app.exception_handler(CloudError)
    async def cloud_error(_: Request, e: CloudError) -> JSONResponse:
        return JSONResponse({**e.more, "message": e.message, "code": e.code}, e.status)

    @app.exception_handler(RequestValidationError)
    async def bad_request(_: Request, e: RequestValidationError) -> JSONResponse:
        first = e.errors()[0]
        field = str(first["loc"][-1]) if first["loc"] else "request"
        return JSONResponse({"message": f"{field}: {first['msg']}", "code": "bad_request"}, 400)

    for module in (routes_accounts, routes_apps, routes_files, routes_login, routes_people, routes_sharing, routes_storage, dav):
        app.include_router(module.router)

    @app.get("/")
    def home() -> FileResponse:
        return FileResponse(WEB / "app.html")

    @app.get("/s/{token}")
    def link_page(token: str) -> FileResponse:
        return FileResponse(WEB / "link.html")

    @app.get("/web/{name}")
    def web_file(name: str) -> FileResponse:
        path = WEB / name
        if path.parent != WEB or not path.is_file():  # name can't contain a slash
            raise CloudError(404, "Not found.", "not_found")
        return FileResponse(path)

    return app


def is_home_address(host: str) -> bool:
    try:
        ip = ipaddress.ip_address(host.split("%")[0])
    except ValueError:
        return False
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return ip.is_loopback or ip.is_link_local or (ip.is_private and not ip.is_unspecified)


class Gate:
    """The outermost layer. One instance serves the home network, another the Funnel port.

    Each port has its own instance, so nothing in a request can make outside
    traffic look as if it came from home.
    """

    def __init__(self, app: FastAPI, cloud: Cloud, funnel: bool):
        self.app, self.cloud, self.funnel = app, cloud, funnel

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        reason = self._refuse(scope)
        if reason:
            if scope["type"] == "websocket":
                await receive()
                await send({"type": "websocket.close", "code": 4403})
            else:
                await JSONResponse({"message": reason, "code": "home_only"}, 403)(scope, receive, send)
            return
        if self._needs_https(scope):
            await self._to_https(scope, receive, send)
            return
        scope = {**scope, "strontium.funnel": self.funnel}
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        limited = not scope["path"].startswith(("/dav", "/api/uploads/"))
        received = 0

        async def guarded_receive():
            nonlocal received
            message = await receive()
            if limited and message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > MAX_BODY:
                    raise CloudError(413, "That request is too large.", "too_large")
            return message

        async def guarded_send(message):
            if message["type"] == "http.response.start":
                headers = message.setdefault("headers", [])
                present = {k.lower() for k, _ in headers}
                extra = {
                    "X-Content-Type-Options": "nosniff",
                    "Referrer-Policy": "no-referrer",
                    "Cross-Origin-Opener-Policy": "same-origin",
                    "Cross-Origin-Resource-Policy": "same-origin",
                    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
                    "Content-Security-Policy": PAGE_CSP,
                    "Cache-Control": "no-store" if scope["path"].startswith("/api") else "no-cache",
                }
                if self.funnel:
                    extra["X-Robots-Tag"] = "noindex, nofollow"
                    extra["Strict-Transport-Security"] = "max-age=31536000"
                for key, value in extra.items():
                    if key.lower().encode() not in present:
                        headers.append((key.encode(), value.encode()))
            await send(message)

        await self.app(scope, guarded_receive, guarded_send)

    def _needs_https(self, scope) -> bool:
        """Passwords and files never cross the home network unencrypted."""
        if self.funnel or not self.cloud.https or scope.get("scheme") in ("https", "wss"):
            return False
        client = scope.get("client")
        return not (client and ipaddress.ip_address(client[0].split("%")[0]).is_loopback)

    async def _to_https(self, scope, receive, send) -> None:
        if scope["type"] == "websocket":
            await receive()
            await send({"type": "websocket.close", "code": 4426})
            return
        host = dict(scope["headers"]).get(b"host", b"").decode("latin-1")
        if scope["method"] in ("GET", "HEAD") and re.fullmatch(r"[A-Za-z0-9.\-]+(:\d+)?|\[[0-9a-fA-F:]+\](:\d+)?", host):
            query = "?" + scope["query_string"].decode("latin-1") if scope["query_string"] else ""
            response = RedirectResponse(f"https://{host}{quote(scope['path'])}{query}", 307)
        else:
            response = JSONResponse({"message": "Use https:// for this address.", "code": "need_https"}, 426)
        await response(scope, receive, send)

    def _refuse(self, scope) -> str:
        if self.funnel:
            return "Funnel is turned off." if self.cloud.funnel.access == "home" else ""
        client = scope.get("client")
        if client and not is_home_address(client[0]):
            return "This address only works on the home network."
        return ""
