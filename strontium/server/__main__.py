"""Command line for the server: strontium-server"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import getpass
import logging
import os
import selectors
import signal
import socket
import sys
import threading
import time
from pathlib import Path

import uvicorn

from . import security
from .app import Gate, create_app
from .context import Cloud
from .routes_accounts import check_password_rules, clear_2fa
from .tls import ensure_certificate, fingerprint

log = logging.getLogger("strontium")


def default_data() -> Path:
    if os.environ.get("STRONTIUM_DATA"):
        return Path(os.environ["STRONTIUM_DATA"])
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "StrontiumCloud" / "server"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "StrontiumCloud" / "server"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "strontium-cloud" / "server"


def lan_address() -> str:
    """The address other devices at home can use. Nothing is sent."""
    with contextlib.closing(socket.socket(socket.AF_INET, socket.SOCK_DGRAM)) as s:
        try:
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0]
        except OSError:
            return "127.0.0.1"


class Server(uvicorn.Server):
    """uvicorn without its own signal handling, because two of them run side by side."""

    @contextlib.contextmanager
    def capture_signals(self):
        yield


class HomeServer(Server):
    """Answers both https:// and http:// on one port, so one address works everywhere.

    Gate then decides what plain HTTP may do: everything on the home computer
    itself, and nothing but a redirect to HTTPS from any other device.
    """

    def __init__(self, config: uvicorn.Config, listener: socket.socket):
        super().__init__(config)
        self.listener = listener
        self._tasks: set[asyncio.Task] = set()

    async def startup(self, sockets=None) -> None:
        await super().startup(sockets=[])
        loop = asyncio.get_running_loop()
        threading.Thread(target=self._accept, args=(loop,), daemon=True, name="accept").start()

    def _accept(self, loop: asyncio.AbstractEventLoop) -> None:
        """Look at the first byte of each connection. TLS always starts with 0x16."""
        waiting: dict[socket.socket, float] = {}
        with selectors.DefaultSelector() as selector, self.listener:
            selector.register(self.listener, selectors.EVENT_READ)
            while not self.should_exit:
                for key, _ in selector.select(0.5):
                    sock = key.fileobj
                    if sock is self.listener:
                        try:
                            new, _ = self.listener.accept()
                        except OSError:
                            continue
                        if len(waiting) >= 200:
                            new.close()
                            continue
                        new.setblocking(False)
                        waiting[new] = time.monotonic()
                        selector.register(new, selectors.EVENT_READ)
                        continue
                    selector.unregister(sock)
                    del waiting[sock]
                    try:
                        first = sock.recv(1, socket.MSG_PEEK)
                    except OSError:
                        first = b""
                    if first and not loop.is_closed():
                        loop.call_soon_threadsafe(self._hand_over, sock, first == b"\x16")
                    else:
                        sock.close()
                for sock in [s for s, since in waiting.items() if time.monotonic() - since > 10]:
                    selector.unregister(sock)
                    del waiting[sock]
                    sock.close()
            for sock in waiting:
                sock.close()

    def _hand_over(self, sock: socket.socket, encrypted: bool) -> None:
        task = asyncio.ensure_future(self._connect(sock, encrypted))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _connect(self, sock: socket.socket, encrypted: bool) -> None:
        config = self.config

        def protocol():
            return config.http_protocol_class(config=config, server_state=self.server_state, app_state=self.lifespan.state)

        context = config.ssl if encrypted else None
        if encrypted and context is None:
            sock.close()  # started with --no-https
            return
        try:
            await asyncio.get_running_loop().connect_accepted_socket(protocol, sock, ssl=context)
        except (OSError, asyncio.TimeoutError):
            sock.close()  # a failed handshake, such as a browser that doesn't trust the certificate yet


async def announce(cloud: Cloud, address: str):
    """Let the desktop app find this cloud on the home network."""
    from zeroconf import ServiceInfo
    from zeroconf.asyncio import AsyncZeroconf

    name = cloud.db.get_setting("name", "Strontium Cloud")
    label = f"{name} on {socket.gethostname()}".replace(".", " ").encode()[:60].decode("utf-8", "ignore")
    info = ServiceInfo(
        "_strontium._tcp.local.", f"{label}._strontium._tcp.local.", addresses=[socket.inet_aton(address)],
        port=cloud.port, properties={"scheme": "https" if cloud.https else "http"}, server=f"strontium-{os.getpid()}.local.",
    )  # fmt: skip
    zeroconf = AsyncZeroconf()
    await zeroconf.async_register_service(info, allow_name_change=True)
    return zeroconf


async def serve(cloud: Cloud, host: str, discover: bool = True, follow_stdin: bool = False) -> None:
    app = create_app(cloud)
    common = {"log_level": "warning", "server_header": False, "proxy_headers": False, "ws_max_size": 8_000_000}
    common["timeout_graceful_shutdown"] = 3
    tls = {}
    scheme = "http"
    if cloud.https:
        cert, key = ensure_certificate(cloud.data)
        tls, scheme = {"ssl_certfile": str(cert), "ssl_keyfile": str(key)}, "https"
        cloud.fingerprint = fingerprint(cert.read_text())
        log.info("Certificate fingerprint: %s", cloud.fingerprint)
    address = lan_address()
    cloud.lan_url = f"{scheme}://{address if host == '0.0.0.0' else host}:{cloud.port}"
    # The home server owns the lifespan. Funnel traffic comes in through its own port.
    listener = socket.create_server((host, cloud.port), backlog=512)
    listener.setblocking(False)
    home = HomeServer(uvicorn.Config(Gate(app, cloud, False), lifespan="on", **common, **tls), listener)
    outside = Server(
        uvicorn.Config(Gate(app, cloud, True), host="127.0.0.1", port=cloud.funnel.port, lifespan="off", **common)
    )

    def stop(*_):
        home.should_exit = outside.should_exit = True

    if follow_stdin:
        # The desktop app started us. When it closes the pipe or goes away, stop cleanly on every system.
        def wait_for_parent():
            sys.stdin.buffer.read()
            stop()

        threading.Thread(target=wait_for_parent, daemon=True).start()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, stop)
    log.info("Strontium Cloud is running. Open it in a browser or in the desktop app:")
    log.info("  on this computer:     http://localhost:%s", cloud.port)
    if host != "127.0.0.1":
        log.info("  on your home network: %s", cloud.lan_url)
    if cloud.db.one("SELECT 1 FROM users LIMIT 1") is None:
        log.info("Setup code for the first account: %s", cloud.setup_code)
    zeroconf = None
    if discover and host == "0.0.0.0" and address != "127.0.0.1":
        try:
            zeroconf = await announce(cloud, address)
        except Exception as e:  # finding the cloud automatically is only a convenience
            log.warning("Can't announce this cloud on the network: %s", e)
    try:
        await asyncio.gather(home.serve(), outside.serve())
    finally:
        if zeroconf:
            await zeroconf.async_close()


def port_is_free(host: str, port: int) -> bool:
    with contextlib.closing(socket.socket()) as s:
        if sys.platform != "win32":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def main() -> None:
    parser = argparse.ArgumentParser(prog="strontium-server", description="Run your Strontium Cloud.")
    parser.add_argument("--data", type=Path, default=default_data(), help="where files and accounts are stored")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--funnel-port", type=int, default=8766, help="local port that tunnels connect to")
    parser.add_argument("--host", default="0.0.0.0", help="use 127.0.0.1 to hide it from the home network")
    parser.add_argument("--no-https", action="store_true", help="don't encrypt connections on the home network")
    parser.add_argument("--no-discovery", action="store_true", help="don't announce this cloud on the home network")
    parser.add_argument("--follow-stdin", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--reset-owner", action="store_true", help="set a new owner password, turn off its two-factor login and exit")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    logging.getLogger("httpx").setLevel(logging.WARNING)

    cloud = Cloud(args.data.expanduser().resolve(), args.port, args.funnel_port, not args.no_https)
    if args.reset_owner:
        reset_owner(cloud)
        return
    for host, port in ((args.host, args.port), ("127.0.0.1", args.funnel_port)):
        if not port_is_free(host, port):
            sys.exit(f"Port {port} is already in use. Is Strontium Cloud already running? Try --port or --funnel-port.")
    log.info("Files are stored in %s", cloud.data)
    try:
        asyncio.run(serve(cloud, args.host, not args.no_discovery, args.follow_stdin))
    finally:
        cloud.close()


def reset_owner(cloud: Cloud) -> None:
    owner = cloud.db.one("SELECT * FROM users WHERE role='owner'")
    if owner is None:
        sys.exit("This cloud has no owner yet. Start it and set it up first.")
    password = getpass.getpass(f"New password for {owner['username']}: ")
    try:
        check_password_rules(password, owner["username"])
    except Exception as e:
        sys.exit(str(e))
    with cloud.db.tx() as c:
        c.execute("UPDATE users SET password_hash=? WHERE id=?", (security.hash_password(password), owner["id"]))
        c.execute("DELETE FROM sessions WHERE user_id=?", (owner["id"],))
        clear_2fa(cloud, owner["id"])
    print("Done. Sign in with the new password.")


if __name__ == "__main__":
    main()
