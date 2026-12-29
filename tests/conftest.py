import hashlib
import io
import os
import re
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest
from aiosmtpd.controller import Controller
from aiosmtpd.smtp import AuthResult

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # for build_client.py

from starlette.testclient import TestClient

from strontium.client.api import ApiError, CloudClient, probe
from strontium.server.app import Gate, create_app
from strontium.server.context import Cloud
from strontium.server.tls import ensure_certificate

PASSWORD = "correct horse battery"
os.environ["STRONTIUM_HOME"] = tempfile.mkdtemp(prefix="strontium-test-")  # never the cloud of whoever runs the tests


class Api:
    """A signed-in person, talking to the server like the desktop app does."""

    def __init__(self, client, token=""):
        self.client, self.token = client, token
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}

    def __call__(self, method, path, expect=200, **kwargs):
        headers = {**self.headers, **kwargs.pop("headers", {})}
        response = self.client.request(method, "/api" + path, headers=headers, **kwargs)
        assert response.status_code == expect, f"{method} {path}: {response.status_code} {response.text[:300]}"
        return response.json() if "json" in response.headers.get("content-type", "") else response.content

    @property
    def me(self):
        return self("GET", "/me")

    @property
    def root(self):
        return self.me["root_id"]

    def upload(self, name, data, parent=None, expect=200, sha=None, **body):
        if "node_id" not in body:
            body["parent_id"] = parent or self.root
        up = self("POST", "/uploads", json={"name": name, "size": len(data), **body})
        if data:
            self("PUT", f"/uploads/{up['id']}?offset=0", content=data)
        digest = sha or hashlib.sha256(data).hexdigest()
        return self("POST", f"/uploads/{up['id']}/finish", expect, json={"sha256": digest})

    def names(self, node_id=None):
        return [n["name"] for n in self("GET", f"/nodes/{node_id or self.root}/children")]


@pytest.fixture
def cloud(tmp_path):
    cloud = Cloud(tmp_path / "data")
    yield cloud
    cloud.close()


@pytest.fixture
def home(cloud):
    """The home network port."""
    with TestClient(Gate(create_app(cloud), cloud, False), base_url="https://home", client=("192.168.1.5", 1)) as client:
        client.app_cloud = cloud
        yield client


@pytest.fixture
def outside(cloud, home):
    """The Funnel port, as a tunnel program would reach it."""
    return TestClient(Gate(home.app.app, cloud, True), base_url="https://outside", client=("127.0.0.1", 1))


@pytest.fixture
def owner(cloud, home):
    body = {"username": "ada", "password": PASSWORD, "display_name": "Ada", "setup_code": cloud.setup_code}
    return Api(home, home.post("/api/setup", json=body).json()["token"])


@pytest.fixture
def join(home, owner):
    def make(username):
        code = owner("POST", "/admin/invites", json={})["code"]
        body = {"invite": code.lower(), "username": username, "password": PASSWORD, "display_name": username.title()}
        response = home.post("/api/join", json=body)
        assert response.status_code == 200, response.text
        return Api(home, response.json()["token"])

    return make


@pytest.fixture
def bob(join):
    return join("bob")


@pytest.fixture
def png():
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (800, 600), "teal").save(out, "PNG")
    return out.getvalue()


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Mailbox:
    """A mail server like the one of Gmail: encrypted, and with a password."""

    def __init__(self, folder):
        cert, key = ensure_certificate(folder)
        self.cert, self.emails = str(cert), []
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert, key)
        self.port = free_port()
        self.account = {"host": "localhost", "port": self.port, "username": "cloud@example.com", "password": "right pass word"}
        # Without a name of its own it looks up the computer's, which takes many seconds on a Mac.
        self.controller = Controller(self, "localhost", self.port, server_hostname="localhost", ready_timeout=30, tls_context=tls, require_starttls=True, auth_required=True, authenticator=self.check)

    def check(self, server, session, envelope, mechanism, data):
        right = (data.login, data.password) == (b"cloud@example.com", b"right pass word")
        return AuthResult(success=right, handled=False)

    async def handle_DATA(self, server, session, envelope):
        self.emails.append((envelope.rcpt_tos[0], envelope.content.decode()))
        return "250 OK"

    def code(self, to):
        """The code in the last email, which has to be to this address."""
        address, text = self.emails[-1]
        assert address == to
        return re.search(r"^(\d{6})\r?$", text, re.M)[1]


@pytest.fixture(scope="session")
def mailbox(tmp_path_factory):
    made = Mailbox(tmp_path_factory.mktemp("mailbox"))
    made.controller.start()
    yield made
    made.controller.stop()


@pytest.fixture(scope="module")
def tools(tmp_path_factory):
    """A folder where the server looks for programs such as ngrok."""
    return tmp_path_factory.mktemp("tools")


@pytest.fixture(scope="module")
def server(tmp_path_factory, mailbox, tools):
    port, funnel = free_port(), free_port()
    data = tmp_path_factory.mktemp("server")
    command = [sys.executable, "-m", "strontium.server", "--data", str(data), "--host", "127.0.0.1", "--port", str(port),
               "--funnel-port", str(funnel)]  # fmt: skip
    process = subprocess.Popen(command, env={**os.environ, "SSL_CERT_FILE": mailbox.cert, "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}"})
    address = f"https://127.0.0.1:{port}"
    for _ in range(100):
        try:
            found = probe(address)
            break
        except ApiError:
            time.sleep(0.1)
    client = CloudClient(found["url"], found["cert"])
    client.token = client.post("/setup", username="ada", password="correct horse battery")["token"]
    client.funnel_port = funnel
    yield client
    process.terminate()
    assert process.wait(10) is not None
