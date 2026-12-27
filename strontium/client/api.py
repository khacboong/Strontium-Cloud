"""Talks to a Strontium Cloud server. Used by the desktop app and by sync."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import shutil
import socket
import ssl
import tempfile
import threading
import time
import zipfile
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from strontium import __version__
from strontium.common import file_sha256, fingerprint

DEFAULT_PORT = 8765
AGENT = f"StrontiumCloud/{__version__}"
# Already compressed, so squeezing them again only costs time.
COMPRESSED = set(
    "jpg jpeg png gif webp heic heif avif mp4 m4v mov mkv webm avi mp3 m4a aac ogg opus flac zip 7z rar gz xz bz2 zst "
    "docx xlsx pptx odt ods odp epub pdf jar apk dmg iso".split()
)
SEND = 1 << 16  # bytes that are sent between two looks at whether to pause or stop
LOOK = 0.25  # seconds between two questions about how much of an upload has arrived
Progress = Callable[[int, int], None]


class ApiError(Exception):
    def __init__(self, status: int, message: str, code: str = "error", by: str = ""):
        super().__init__(message)
        self.status, self.message, self.code = status, message, code
        self.by = by  # with "need_code": whether it comes from an "app" or by "email"
        self.client: CloudClient | None = None  # which got this answer, for "verify"


class Offline(ApiError):
    def __init__(self, message: str = "Can't reach your cloud. Check that the home computer is on."):
        super().__init__(0, message, "offline")


class Cancelled(Exception):
    """The person stopped a transfer."""


def make_context(cert_pem: str | None) -> ssl.SSLContext:
    """With a remembered certificate, that one is accepted and no other."""
    if not cert_pem:
        return ssl.create_default_context()
    context = ssl.create_default_context(cadata=cert_pem)
    context.check_hostname = False  # the exact certificate is checked instead of its name
    context.verify_flags &= ~ssl.VERIFY_X509_STRICT
    return context


def parse_address(text: str) -> tuple[str, str, int]:
    text = text.strip().rstrip("/")
    parts = urlsplit(text if "://" in text else f"//{text}")
    host = parts.hostname or ""
    if not host or parts.scheme not in ("", "http", "https"):
        raise ApiError(0, "Enter an address such as 192.168.1.20 or https://cloud.example.com", "bad_address")
    home = parts.scheme == "" and (host.replace(".", "").isdigit() or "." not in host or host.endswith(".local"))
    port = parts.port or (DEFAULT_PORT if home else 80 if parts.scheme == "http" else 443)
    return parts.scheme or "https", host, port


def probe(address: str) -> dict:
    """Find a cloud at an address. Returns url, cert, fingerprint and info."""
    scheme, host, port = parse_address(address)
    default = {"http": 80, "https": 443}[scheme]
    netloc = f"[{host}]" if ":" in host else host
    url = f"{scheme}://{netloc}" + ("" if port == default else f":{port}")
    cert = None
    try:
        try:
            answer = httpx.get(f"{url}/api/info", timeout=8, headers={"User-Agent": AGENT})
            if scheme == "http" and answer.is_redirect:
                return probe(f"https://{netloc}:{port}")  # the server only takes encrypted connections
            info = answer.json()
        except httpx.ConnectError as e:
            if scheme != "https" or "CERTIFICATE_VERIFY_FAILED" not in str(e):
                raise
            cert = ssl.get_server_certificate((host, port), timeout=8)
            info = httpx.get(f"{url}/api/info", timeout=8, headers={"User-Agent": AGENT}, verify=make_context(cert)).json()
    except (httpx.HTTPError, OSError, ValueError) as e:
        raise Offline(f"No cloud answered at {host}. Check the address and that the home computer is on.") from e
    if not isinstance(info, dict) or info.get("app") != "strontium-cloud":
        raise ApiError(0, info.get("message") if isinstance(info, dict) and info.get("message") else "That address isn't a Strontium Cloud.", "bad_address")
    return {"url": url, "cert": cert, "fingerprint": fingerprint(cert) if cert else "", "info": info}


def safe_name(name: str) -> str:
    """The closest name the server accepts, so one odd file doesn't stop a whole folder."""
    name = "".join("_" if ch in '/\\:*?"<>|' or ord(ch) < 32 or ord(ch) == 127 else ch for ch in name).strip()
    while name.endswith("."):
        name = name[:-1] + "_"
    while len(name.encode()) > 240:
        stem, dot, ext = name.rpartition(".")
        name = f"{stem[:-1]}.{ext}" if dot and stem and len(ext) < 20 else name[:-1]
    return name or "_"


class CloudClient:
    """One signed-in connection. Safe to use from several threads."""

    def __init__(self, home_url: str, cert: str | None = None, token: str = "", outside_url: str = ""):
        self.home_url, self.outside_url, self.cert, self.token = home_url, outside_url, cert, token
        self.base = home_url
        self._home_retry = 0.0
        self._lock = threading.Lock()
        # Shorter than on the server (75 s), or a request could go out just when the server closes the connection.
        limits = httpx.Limits(max_connections=20, max_keepalive_connections=10, keepalive_expiry=30)
        timeout = httpx.Timeout(60, connect=6)
        headers = {"User-Agent": AGENT, "ngrok-skip-browser-warning": "1"}
        common = {"limits": limits, "timeout": timeout, "headers": headers}
        self._home = httpx.Client(verify=make_context(cert), **common)
        self._outside = httpx.Client(**common)

    def close(self) -> None:
        self._home.close()
        self._outside.close()

    @property
    def is_home(self) -> bool:
        return self.base == self.home_url

    def client_for(self, base: str) -> httpx.Client:
        return self._home if base == self.home_url else self._outside

    @property
    def auth(self) -> dict:
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}

    def send(self, method: str, path: str, *, stream: bool = False, **kwargs) -> httpx.Response:
        """Uses the home network when it can, and Funnel when it can't."""
        with self._lock:
            if self.base != self.home_url and time.monotonic() > self._home_retry:
                self._home_retry = time.monotonic() + 120
                order = [self.home_url, self.base]
            else:
                order = [self.base, self.outside_url if self.base == self.home_url else self.home_url]
        headers = {**self.auth, **kwargs.pop("headers", {})}
        error: Exception | None = None
        for base in order:
            if not base:
                continue
            client = self.client_for(base)
            try:
                response = client.send(client.build_request(method, base + path, headers=headers, **kwargs), stream=stream)
            except (httpx.ConnectError, httpx.ConnectTimeout) as e:
                if "CERTIFICATE_VERIFY_FAILED" in str(e):
                    e = Offline(
                        "The computer at this address isn't the server this app was set to use. "
                        "Ask the owner of the cloud if the server was set up again."
                    )
                error = e  # nothing was sent, so trying the other address is safe
                continue
            except httpx.HTTPError as e:
                raise Offline("The connection to your cloud was interrupted.") from e
            with self._lock:
                if base != self.base:
                    self.base = base
                    self._home_retry = time.monotonic() + 120
            if response.status_code >= 400:
                response.read()
                try:
                    body = response.json()
                    error = ApiError(response.status_code, str(body["message"]), str(body.get("code", "error")), str(body.get("by", "")))
                    error.client = self
                    raise error
                except (ValueError, KeyError, TypeError) as e:
                    raise ApiError(response.status_code, f"The server answered with error {response.status_code}.") from e
            return response
        raise error if isinstance(error, Offline) else Offline() from error

    def get(self, path: str, **params):
        return self.send("GET", "/api" + path, params=params).json()

    def post(self, path: str, **body):
        return self.send("POST", "/api" + path, json=body).json()

    def put(self, path: str, **body):
        return self.send("PUT", "/api" + path, json=body).json()

    def patch(self, path: str, **body):
        return self.send("PATCH", "/api" + path, json=body).json()

    def delete(self, path: str, **params):
        return self.send("DELETE", "/api" + path, params=params).json()

    def bytes(self, path: str, **params) -> bytes:
        return self.send("GET", "/api" + path, params=params).content

    # ---- transfers ----------------------------------------------------------

    def upload(
        self, path: Path, *, parent_id: str | None = None, node_id: str | None = None, name: str = "",
        on_conflict: str = "version", if_version: int | None = None, unpack: bool = False,
        progress: Progress | None = None, cancel: threading.Event | None = None,
        place: Callable[[], str] | None = None, unpacking: Progress | None = None,
    ) -> dict:  # fmt: skip
        """Send a file in pieces and have the server compare its SHA-256 with ours.

        Interrupted pieces continue where they stopped. A damaged file is sent again.
        place() is asked once everything has arrived, for the folder where it goes.
        """
        for attempt in range(3):
            stat = path.stat()
            up = self.post(
                "/uploads", parent_id=parent_id, node_id=node_id, name=name or safe_name(path.name), size=stat.st_size,
                modified_at=max(0.0, stat.st_mtime), on_conflict=on_conflict, if_version=if_version, unpack=unpack,
            )  # fmt: skip
            digest, offset = hashlib.sha256(), 0
            with path.open("rb") as f:
                while offset < stat.st_size:
                    piece = f.read(min(up["chunk"], stat.st_size - offset))
                    if not piece:
                        raise ApiError(0, f"{path.name} changed while it was uploading.", "changed")
                    digest.update(piece)
                    self._send_piece(up["id"], piece, offset, cancel, progress and (lambda n, size=stat.st_size: progress(n, size)))
                    offset += len(piece)
                    if progress:
                        progress(offset, stat.st_size)
            body = {"sha256": digest.hexdigest(), **({"parent_id": place()} if place else {})}
            try:
                result = self.send("POST", f"/api/uploads/{up['id']}/finish", json=body, timeout=600).json()
            except ApiError as e:
                if e.code == "checksum" and attempt < 2:
                    continue
                raise
            return self._wait_job(result["job"], cancel, unpacking) if "job" in result else result
        raise AssertionError("unreachable")

    def _send_piece(self, upload_id: str, piece: bytes, offset: int, cancel: threading.Event | None, moved: Callable[[int], None] | None) -> None:
        sent, tries = 0, 0
        while sent < len(piece):
            if cancel and cancel.is_set():
                raise Cancelled
            try:
                put = {"params": {"offset": offset + sent}, "content": piece[sent:]}
                if moved:
                    with self._follow(upload_id, offset + sent, moved) as arrived:
                        put |= {"headers": {"Content-Length": str(len(piece) - sent)}, "content": _Parts(piece[sent:], lambda: moved(arrived[0]))}
                        answer = self.send("PUT", f"/api/uploads/{upload_id}", **put).json()
                else:
                    answer = self.send("PUT", f"/api/uploads/{upload_id}", **put).json()
                sent = answer["offset"] - offset
            except ApiError as e:
                tries += 1
                if tries > 6 or not (isinstance(e, Offline) or e.code == "wrong_offset" or e.status >= 500):
                    raise
                time.sleep(min(2**tries, 20))
                try:
                    sent = self.get(f"/uploads/{upload_id}")["offset"] - offset
                except Offline:
                    pass
                if not 0 <= sent <= len(piece):
                    raise ApiError(0, "The upload got out of step. Try again.", "wrong_offset") from e

    @contextlib.contextmanager
    def _follow(self, upload_id: str, start: int, moved: Callable[[int], None]):
        """Keep asking the server how much has arrived. What was sent says little, as megabytes of it can still wait in this computer."""
        arrived, done = [start], threading.Event()

        def look() -> None:
            while not done.wait(LOOK):
                try:
                    arrived[0] = max(arrived[0], self.get(f"/uploads/{upload_id}")["offset"])
                    if not done.is_set():
                        moved(arrived[0])
                except (ApiError, Cancelled):
                    pass  # the upload itself notices

        looking = threading.Thread(target=look, daemon=True)
        looking.start()
        try:
            yield arrived
        finally:
            done.set()

    def _wait_job(self, job_id: str, cancel: threading.Event | None, unpacking: Progress | None) -> dict:
        delay, failures = 0.1, 0
        while True:
            if cancel and cancel.is_set():
                raise Cancelled
            try:
                job = self.get(f"/jobs/{job_id}")
                failures = 0
            except Offline:
                failures += 1
                if failures > 10:
                    raise
                job = {"state": "working"}
            if job["state"] == "done":
                return job["node"]
            if job["state"] == "error":
                raise ApiError(400, job["message"], job["code"])
            if unpacking and job.get("total"):
                unpacking(job["done"], job["total"])
            time.sleep(delay)
            delay = min(delay * 1.5, 0.4)

    def upload_folder(
        self, folder: Path, parent_id: str, *, progress: Progress | None = None, cancel: threading.Event | None = None,
        place: Callable[[], str] | None = None, say: Callable[[str], None] | None = None,
    ) -> dict:  # fmt: skip
        """Zip a folder, send the one ZIP, and let the server unpack it again. say() gets the step it is at."""
        say = say or (lambda step: None)
        say("Packing")
        files, folders, total = [], [], 0
        for root, dirs, names in os.walk(folder):
            here = Path(root)
            dirs[:] = [d for d in dirs if not (here / d).is_symlink()]
            if here != folder:
                folders.append(here)
            for name in names:
                path = here / name
                if path.is_file() and not path.is_symlink():
                    files.append(path)
                    total += path.stat().st_size

        def report(part: float) -> None:
            if progress:
                progress(int(total * part), max(total, 1))

        # Compressing helps on a slow connection. To this computer it would take longer than sending.
        near = self.base == self.home_url and urlsplit(self.base).hostname in ("localhost", "127.0.0.1", "::1")
        with tempfile.TemporaryDirectory(prefix="strontium-") as tmp:
            if shutil.disk_usage(tmp).free < total + 100_000_000:
                raise ApiError(0, "There isn't enough free disk space on this computer to pack that folder.", "disk_full")
            archive = Path(tmp) / "folder.zip"
            done = 0
            with zipfile.ZipFile(archive, "w", zipfile.ZIP_STORED if near else zipfile.ZIP_DEFLATED, compresslevel=1, strict_timestamps=False) as z:
                for path in folders:
                    z.write(path, self._inner(path, folder) + "/")
                for path in files:
                    if cancel and cancel.is_set():
                        raise Cancelled
                    info = zipfile.ZipInfo.from_file(path, self._inner(path, folder), strict_timestamps=False)
                    info.compress_type = zipfile.ZIP_STORED if near or path.suffix[1:].lower() in COMPRESSED else zipfile.ZIP_DEFLATED
                    try:
                        source = path.open("rb")
                    except OSError as e:
                        raise ApiError(0, f"“{path.relative_to(folder.parent)}” can't be read: {e.strerror}.", "unreadable") from e
                    with source, z.open(info, "w", force_zip64=info.file_size > 1 << 30) as out:
                        while piece := source.read(1 << 20):
                            out.write(piece)
                            done += len(piece)
                            report(0.2 * min(1, done / max(total, 1)))

            def sent(n: int, size: int) -> None:
                say("Uploading" if n < size else "Checking on the server")
                report(0.2 + 0.6 * n / max(size, 1))

            def unpacked(n: int, count: int) -> None:
                say(f"Unpacking on the server, {n:,} of {count:,}")
                report(0.8 + 0.19 * n / count)

            return self.upload(
                archive, parent_id=parent_id, name=safe_name(folder.name), unpack=True, progress=sent, cancel=cancel,
                place=place, unpacking=unpacked,
            )  # fmt: skip

    @staticmethod
    def _inner(path: Path, folder: Path) -> str:
        return "/".join(safe_name(p) for p in path.relative_to(folder).parts)

    def download(
        self, path: str, target: Path, *, sha256: str | None = None, progress: Progress | None = None,
        cancel: threading.Event | None = None, **params,
    ) -> None:  # fmt: skip
        """Save to a temporary file next to the target, check it, then move it into place."""
        part = target.with_name(f".strontium-{os.getpid()}-{threading.get_ident()}.part")
        try:
            self.fetch(path, lambda total: part, sha256=sha256, progress=progress, cancel=cancel, **params)
            os.replace(part, target)
        finally:
            part.unlink(missing_ok=True)

    def fetch(
        self, path: str, choose: Callable[[int], Path], *, sha256: str | None = None, progress: Progress | None = None,
        cancel: threading.Event | None = None, **params,
    ) -> tuple[Path, str]:  # fmt: skip
        """Download and check. choose(size) says where to write. Returns that file and its SHA-256.

        A download that breaks off continues where it stopped. Files are compared with the server's
        SHA-256, and ZIPs with the checksums inside them. If anything fails, no file is left.
        """
        digest, done, total, etag, tries = hashlib.sha256(), 0, 0, "", 0
        f = part = None
        try:
            while True:
                try:
                    headers = {"Accept-Encoding": "identity", **({"Range": f"bytes={done}-", "If-Range": etag} if done else {})}
                    response = self.send("GET", "/api" + path, params=params, headers=headers, stream=True)
                    try:
                        if done and response.status_code != 206:
                            raise ApiError(0, "The file changed while it was downloading. Try again.", "changed")
                        if not done:
                            total, etag = int(response.headers.get("content-length", 0)), response.headers.get("etag", "")
                            etag = "" if etag.startswith("W/") else etag
                            expected = sha256 or response.headers.get("x-content-sha256")
                            zipped = response.headers.get("content-type") == "application/zip" and not expected
                            if f is None:
                                part = choose(total)
                                f = part.open("wb")
                        for chunk in response.iter_raw():  # as it arrives. Waiting for a fixed size takes seconds on a slow connection.
                            if cancel and cancel.is_set():
                                raise Cancelled
                            f.write(chunk)
                            digest.update(chunk)
                            done += len(chunk)
                            tries = 0
                            if progress:
                                progress(done, total)
                    finally:
                        response.close()
                    if done < total:
                        raise Offline("The download was interrupted.")
                    break
                except (httpx.HTTPError, Offline) as e:
                    tries += 1
                    if tries > 6 or not etag:
                        raise e if isinstance(e, Offline) else Offline("The download was interrupted.") from e
                    if (cancel or threading.Event()).wait(min(2**tries / 2, 15)):
                        raise Cancelled from e
            f.close()
            if expected and digest.hexdigest() != expected:
                raise ApiError(0, "The download was damaged. Try again.", "checksum")
            if zipped and not intact(part):
                raise ApiError(0, "The download was damaged. Try again.", "checksum")
            return part, digest.hexdigest()
        except BaseException:
            if f:
                f.close()
                part.unlink(missing_ok=True)
            raise


def put_in_place(part: Path, target: Path, sha256: str, progress: Progress | None = None, cancel: threading.Event | None = None) -> None:
    """Move a finished download to where it belongs, which may be on another disk.

    There it is copied next to the target first, and checked. So the target is never half a file, and
    when the disk is full or gone, the finished download is still in its old place for another try.
    """
    try:
        if part.stat().st_dev == target.parent.stat().st_dev:
            os.replace(part, target)
            return
        size, done = part.stat().st_size, 0
        if shutil.disk_usage(target.parent).free < size:
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        copy = target.with_name(f".strontium-{os.getpid()}-{threading.get_ident()}.part")
        try:
            with part.open("rb") as source, copy.open("wb") as out:
                while piece := source.read(1 << 20):
                    if cancel and cancel.is_set():
                        raise Cancelled
                    out.write(piece)
                    done += len(piece)
                    if progress:
                        progress(done, size)
                out.flush()
                os.fsync(out.fileno())
            if file_sha256(copy) != sha256:
                raise ApiError(0, "The copy on that disk was damaged. Choose another folder, or try again.", "checksum")
            os.replace(copy, target)
        finally:
            with contextlib.suppress(OSError):
                copy.unlink(missing_ok=True)
    except OSError as e:
        why = {
            errno.ENOSPC: "That disk is full.", errno.ENOENT: "That folder isn't there any more. Its disk may be unplugged.",
            errno.EACCES: "This app may not write in that folder.", errno.EPERM: "This app may not write in that folder.",
            errno.EROFS: "Nothing can be saved on that disk.",
        }.get(e.errno, f"It couldn't be saved there ({e.strerror or e}).")  # fmt: skip
        raise ApiError(0, f"{why} The download is finished and kept. Choose another folder, or try again.", "not_saved") from e
    part.unlink(missing_ok=True)


class _Parts:
    """A piece of a file in small parts, with a look in between at whether to pause or stop. It can be read again."""

    def __init__(self, piece: bytes, look: Callable[[], None]):
        self.piece, self.look = piece, look

    def __iter__(self):
        for at in range(0, len(self.piece), SEND):
            self.look()
            yield self.piece[at : at + SEND]


def intact(archive: Path) -> bool:
    try:
        with zipfile.ZipFile(archive) as z:
            return z.testzip() is None
    except zipfile.BadZipFile:
        return False


def device_name() -> str:
    return socket.gethostname() or "Computer"


__all__ = ["ApiError", "Cancelled", "CloudClient", "Offline", "device_name", "file_sha256", "probe", "safe_name"]
