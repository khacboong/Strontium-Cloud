"""The client and sync against a real server, with encryption on."""

import os
import socket
import ssl
import subprocess
import sys
import time

import pytest

from strontium.client.api import ApiError, CloudClient, probe
from strontium.client.photos import PhotoBackup
from strontium.client.sync import TRASH, SyncFolder, SyncStopped


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    port, funnel = free_port(), free_port()
    data = tmp_path_factory.mktemp("server")
    command = [sys.executable, "-m", "strontium.server", "--data", str(data), "--host", "127.0.0.1", "--port", str(port),
               "--funnel-port", str(funnel)]  # fmt: skip
    process = subprocess.Popen(command)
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


@pytest.fixture
def remote(server):
    """A fresh folder in the cloud for each test."""
    root = server.get("/me")["root_id"]
    return server.post("/folders", parent_id=root, name=f"T{time.time_ns()}")["id"]


def test_other_certificates_are_refused(server, tmp_path):
    from strontium.server.tls import ensure_certificate

    other = ensure_certificate(tmp_path)[0].read_text()
    with pytest.raises(ApiError):
        CloudClient(server.home_url, other, server.token).get("/me")
    with pytest.raises(ssl.SSLError):
        ssl.create_default_context().wrap_socket(
            socket.create_connection(("127.0.0.1", int(server.home_url.rsplit(":")[-1]))), server_hostname="localhost"
        )


def test_one_port_speaks_http_and_https(server):
    import httpx

    port = server.home_url.rsplit(":")[-1]
    assert httpx.get(f"http://127.0.0.1:{port}/api/info").json()["app"] == "strontium-cloud"
    assert probe(f"http://localhost:{port}")["info"]["app"] == "strontium-cloud"
    assert probe(f"https://localhost:{port}/#join=ABC")["cert"]


def test_funnel_port_is_closed_by_default(server):
    import httpx

    r = httpx.get(f"http://127.0.0.1:{server.funnel_port}/api/me", headers=server.auth)
    assert r.status_code == 403


def test_large_upload_and_download(server, remote, tmp_path):
    source, back = tmp_path / "big.bin", tmp_path / "back.bin"
    source.write_bytes(os.urandom(20_000_000))
    node = server.upload(source, parent_id=remote)
    server.download(f"/nodes/{node['id']}/content", back, sha256=node["sha256"])
    assert back.read_bytes() == source.read_bytes()


def test_folder_upload(server, remote, tmp_path):
    folder = tmp_path / "Album: one"
    (folder / "sub" / "empty").mkdir(parents=True)
    (folder / "sub" / "a.txt").write_text("a" * 5000)
    (folder / "b.jpg").write_bytes(os.urandom(5000))
    os.utime(folder / "b.jpg", (1_500_000_000, 1_500_000_000))
    node = server.upload_folder(folder, remote)
    tree = {n["name"]: n for n in server.get(f"/nodes/{node['id']}/tree")}
    assert node["name"] == "Album_ one" and set(tree) == {"Album_ one", "sub", "empty", "a.txt", "b.jpg"}
    assert abs(tree["b.jpg"]["modified_at"] - 1_500_000_000) <= 2


def files_in(folder):
    return {
        str(p.relative_to(folder)).replace(os.sep, "/"): p.read_text()
        for p in folder.rglob("*")
        if p.is_file() and ".strontium-" not in str(p)
    }


class Pair:
    """Two computers that sync the same cloud folder."""

    def __init__(self, server, remote, tmp):
        self.a, self.b = tmp / "a", tmp / "b"
        self.a.mkdir()
        self.b.mkdir()
        self.sa = SyncFolder(server, self.a, remote, tmp / "a.json")
        self.sb = SyncFolder(server, self.b, remote, tmp / "b.json")

    def sync(self):
        self.sa.run_once()
        self.sb.run_once()
        self.sa.run_once()
        assert files_in(self.a) == files_in(self.b)
        assert self.sa.run_once() == 0 and self.sb.run_once() == 0


@pytest.fixture
def pair(server, remote, tmp_path, monkeypatch):
    monkeypatch.setattr("strontium.client.sync.SETTLE", 0)
    return Pair(server, remote, tmp_path)


def put(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_sync_basics(pair):
    put(pair.a / "x.txt", "x")
    put(pair.a / "d/e/y.txt", "y")
    put(pair.b / "z.txt", "z")
    pair.sync()
    assert files_in(pair.b) == {"x.txt": "x", "d/e/y.txt": "y", "z.txt": "z"}
    put(pair.b / "x.txt", "x changed")
    (pair.a / "z.txt").unlink()
    pair.sync()
    assert files_in(pair.a) == {"x.txt": "x changed", "d/e/y.txt": "y"}
    assert any(p.name == "z.txt" for p in (pair.b / TRASH).rglob("*"))


def test_sync_folder_delete_and_move(server, remote, pair):
    put(pair.a / "d/1.txt", "one")
    put(pair.a / "d/2.txt", "two")
    pair.sync()
    before = {n["name"]: n["id"] for n in server.get(f"/nodes/{remote}/tree")}
    (pair.a / "d").rename(pair.a / "moved")
    pair.sync()
    after = {n["name"]: n["id"] for n in server.get(f"/nodes/{remote}/tree")}
    assert after["1.txt"] == before["1.txt"]  # moved, so it kept its history
    assert files_in(pair.b) == {"moved/1.txt": "one", "moved/2.txt": "two"} and not (pair.b / "d").exists()
    import shutil

    shutil.rmtree(pair.b / "moved")
    pair.sb.run_once()
    pair.sync()
    assert not (pair.a / "moved").exists()


def test_sync_conflict_keeps_both(pair):
    put(pair.a / "x.txt", "base")
    pair.sync()
    put(pair.a / "x.txt", "from a")
    put(pair.b / "x.txt", "from b")
    pair.sync()
    assert sorted(files_in(pair.a).values()) == ["from a", "from b"]


def test_sync_edit_beats_delete(pair):
    put(pair.a / "d/x.txt", "base")
    pair.sync()
    import shutil

    shutil.rmtree(pair.a / "d")
    put(pair.b / "d/x.txt", "edited")
    pair.sb.run_once()
    pair.sync()
    assert files_in(pair.a) == {"d/x.txt": "edited"}


def test_sync_refuses_an_empty_mount_and_mass_deletes(server, pair):
    for i in range(40):
        put(pair.a / f"{i}.txt", str(i))
    pair.sync()
    (pair.a / ".strontium-sync").rename(pair.a.parent / "marker")
    with pytest.raises(SyncStopped):
        pair.sa.run_once()
    (pair.a.parent / "marker").rename(pair.a / ".strontium-sync")
    for i in range(40):
        (pair.a / f"{i}.txt").unlink()
    with pytest.raises(SyncStopped) as stopped:
        pair.sa.run_once()
    assert stopped.value.code == "many_deletes"
    pair.sa.run_once(allow_many_deletes=True)
    with pytest.raises(SyncStopped):
        pair.sb.run_once()


def test_photo_backup(server, tmp_path):
    camera = tmp_path / "DCIM"
    camera.mkdir()
    (camera / "1.jpg").write_bytes(b"pic one")
    (camera / "notes.txt").write_text("no")
    os.utime(camera / "1.jpg", (1_500_000_000, 1_500_000_000))
    root = server.get("/me")["root_id"]

    def backup(state):
        return PhotoBackup(server, root, [camera], tmp_path / state, lambda *_: None).run_once()

    assert backup("s1") == (1, 0)
    assert backup("s1") == (0, 0)
    assert backup("s2") == (0, 0)  # another device with the same photo
    assert [p["name"] for p in server.get("/photos")].count("1.jpg") == 1
