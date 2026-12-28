"""Command line for the server: strontium-server"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import getpass
import logging
import selectors
import signal
import socket
import sys
import threading
import time
from pathlib import Path

import uvicorn

from strontium.common import fingerprint, own_temp

from . import security
from .app import Gate, create_app
from .context import Cloud
from .files import CloudError
from .routes_accounts import check_password_rules, clear_2fa
from .storage import Mover, earlier_cloud, find_data, use_data
from .tls import ensure_certificate

log = logging.getLogger("strontium")
quitting = threading.Event()
# Closing the terminal window counts too, unless it was started with nohup.
STOP_SIGNALS = [signal.SIGINT, signal.SIGTERM]
if hasattr(signal, "SIGHUP") and signal.getsignal(signal.SIGHUP) != signal.SIG_IGN:
    STOP_SIGNALS.append(signal.SIGHUP)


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
        self.accepting = threading.Thread(target=self._accept, args=(loop,), daemon=True, name="accept")
        self.accepting.start()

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


async def serve(cloud: Cloud, host: str) -> None:
    app = create_app(cloud)
    common = {"log_level": "warning", "server_header": False, "proxy_headers": False, "ws_max_size": 8_000_000}
    common |= {"timeout_graceful_shutdown": 3, "timeout_keep_alive": 75}  # the apps ask for news every 5 s on an open connection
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

    def stop() -> None:
        home.should_exit = outside.should_exit = True

    cloud.stop = stop
    if quitting.is_set():
        return

    log.info("Server name: %s", cloud.db.get_setting("name", "Strontium Cloud"))
    log.info("Strontium Cloud is running. Open it in a browser:")
    log.info("  on this computer:     http://localhost:%s", cloud.port)
    if host != "127.0.0.1":
        log.info("  on your home network: %s", cloud.lan_url)
    if cloud.db.one("SELECT 1 FROM users LIMIT 1") is None:
        log.info("Setup code for the first account: %s", cloud.setup_code)
    await asyncio.gather(home.serve(), outside.serve())
    await asyncio.to_thread(home.accepting.join, 5)  # it holds the port, and the server may start again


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
    parser.add_argument("--data", type=Path, help="use this folder for files and accounts, for this start only")
    parser.add_argument("--move-data", type=Path, metavar="FOLDER", help="move files and accounts to another folder or disk, and exit")
    parser.add_argument("--use-data", type=Path, metavar="FOLDER", help="use a cloud that is already in this folder from now on, and exit")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--funnel-port", type=int, default=8766, help="local port that tunnels connect to")
    parser.add_argument("--host", default="0.0.0.0", help="use 127.0.0.1 to hide it from the home network")
    parser.add_argument("--no-https", action="store_true", help="don't encrypt connections on the home network")
    parser.add_argument("--follow-stdin", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--reset-owner", action="store_true", help="set a new owner password, turn off its two-factor login and exit")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    logging.getLogger("httpx").setLevel(logging.WARNING)

    if args.use_data:
        log.info("Files are stored in %s from now on.", use_data(args.use_data))
        return
    data, fixed = find_data(args.data)
    ports = ((args.host, args.port), ("127.0.0.1", args.funnel_port))
    if not args.reset_owner:
        for host, port in ports:
            if not port_is_free(host, port):
                sys.exit(f"Port {port} is already in use. Is Strontium Cloud already running? Try --port or --funnel-port.")
    own_temp()
    mover = Mover(data, fixed)
    if args.move_data:
        move_data(mover, args.move_data)
        return

    def quit_now(*_) -> None:
        quitting.set()
        mover.cancel()
        cloud.stop()

    earlier = None if fixed else earlier_cloud()
    if earlier:
        log.info("This is a new, empty cloud. Your cloud from before is still in %s", earlier)
        log.info("To go on with that one, stop this and start it once with: server --use-data \"%s\"", earlier)
    cloud = Cloud(data, args.port, args.funnel_port, not args.no_https)
    if args.reset_owner:
        reset_owner(cloud)
        return
    if args.follow_stdin:
        # The desktop app started us. When it closes the pipe or goes away, stop cleanly on every system.
        threading.Thread(target=lambda: (sys.stdin.buffer.read(), quit_now()), daemon=True).start()
    for sig in STOP_SIGNALS:
        signal.signal(sig, quit_now)
    while True:
        cloud.mover = mover
        log.info("Files are stored in %s", cloud.data)
        try:
            asyncio.run(serve(cloud, args.host))
        finally:
            cloud.close()
        if quitting.is_set() or mover.state != "finishing":
            break
        mover.finish()  # if it fails, the server goes on with the old folder
        cloud = Cloud(mover.data, args.port, args.funnel_port, not args.no_https)
    if mover.thread:
        mover.thread.join(10)


def move_data(mover: Mover, folder: Path) -> None:
    """For a server without a screen. It isn't running now, so everything can be copied at once."""
    try:
        if not (mover.data / "strontium.db").is_file():
            sys.exit("There is nothing to move yet. Start the server once first.")
        mover.begin(str(folder.expanduser().absolute()), lambda: None)
    except CloudError as e:
        sys.exit(e.message)
    log.info("Copying to %s", mover.target)
    while mover.thread.is_alive():
        mover.thread.join(5)
        log.info("%d%%", 100 * mover.done / max(1, mover.total))
    if mover.state == "error" or not mover.finish():
        sys.exit(f"{mover.message} Nothing was changed, and your files are still in {mover.data}.")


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
