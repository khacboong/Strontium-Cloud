"""The client and sync against a real server, with encryption on."""

import errno
import hashlib
import os
import socket
import ssl
import time
import zipfile

import httpx
import pytest

from strontium.client.api import ApiError, CloudClient, probe, put_in_place
from strontium.client.photos import PhotoBackup
from strontium.client.sync import TRASH, SyncFolder, SyncStopped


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


def break_after(monkeypatch, client, times, size=700_000):
    """Every connection for a download ends early, a number of times."""
    left, asked = [times], []
    real = client.send

    def send(method, path, **more):
        response = real(method, path, **more)
        if more.get("stream"):
            asked.append(more["headers"].get("Range"))
            if left[0]:
                left[0] -= 1
                pieces = response.iter_raw

                def broken():
                    done = 0
                    for piece in pieces(1 << 18):
                        yield piece
                        done += len(piece)
                        if done > size:
                            raise httpx.ReadError("gone")

                response.iter_raw = broken
        return response

    monkeypatch.setattr(client, "send", send)
    return asked


@pytest.mark.parametrize("kind", ["file", "zip"])
def test_broken_download_continues(server, remote, tmp_path, monkeypatch, kind):
    source, back = tmp_path / "big.bin", tmp_path / "back"
    source.write_bytes(os.urandom(5_000_000))
    node = server.upload(source, parent_id=remote)
    asked = break_after(monkeypatch, server, 3)
    if kind == "file":
        server.download(f"/nodes/{node['id']}/content", back, sha256=node["sha256"])
        assert back.read_bytes() == source.read_bytes()
    else:
        server.download("/zip", back, ids=remote)
        with zipfile.ZipFile(back) as z:
            assert any(z.read(n) == source.read_bytes() for n in z.namelist())
    assert len(asked) == 4 and asked[0] is None and all(r.startswith("bytes=") for r in asked[1:])
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".strontium")] == []


def test_folder_upload(server, remote, tmp_path):
    # Windows can't have such a name, so there's nothing to replace there.
    name, stored = ("Album one", "Album one") if os.name == "nt" else ("Album: one", "Album_ one")
    folder = tmp_path / name
    (folder / "sub" / "empty").mkdir(parents=True)
    (folder / "sub" / "a.txt").write_text("a" * 5000)
    (folder / "b.jpg").write_bytes(os.urandom(5000))
    os.utime(folder / "b.jpg", (1_500_000_000, 1_500_000_000))
    node = server.upload_folder(folder, remote)
    tree = {n["name"]: n for n in server.get(f"/nodes/{node['id']}/tree")}
    assert node["name"] == stored and set(tree) == {stored, "sub", "empty", "a.txt", "b.jpg"}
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


def test_a_download_moves_safely_to_another_disk(tmp_path, monkeypatch):
    part, disk = tmp_path / "x.part", tmp_path / "disk"
    disk.mkdir()
    data = os.urandom(3_000_000)
    part.write_bytes(data)
    sha, target = hashlib.sha256(data).hexdigest(), disk / "x.bin"
    target.write_bytes(b"old")
    real, fsync = os.stat, os.fsync

    def stat(path, **kwargs):  # as if it were another disk
        found = real(path, **kwargs)
        return os.stat_result([*found[:2], 99, *found[3:]]) if str(path) == str(disk) else found

    monkeypatch.setattr(os, "stat", stat)

    def full(_):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(os, "fsync", full)
    with pytest.raises(ApiError, match="disk is full"):
        put_in_place(part, target, sha)
    assert part.exists() and target.read_bytes() == b"old" and len(list(disk.iterdir())) == 1
    monkeypatch.setattr(os, "fsync", fsync)
    put_in_place(part, target, sha)
    assert target.read_bytes() == data and not part.exists() and len(list(disk.iterdir())) == 1


def test_progress_follows_what_has_arrived(server, remote, tmp_path, monkeypatch):
    """Also in the middle of a piece, on a slow connection."""
    from strontium.client import api

    source = tmp_path / "a.bin"
    source.write_bytes(os.urandom(4_000_000))  # less than one piece
    monkeypatch.setattr(api, "LOOK", 0.02)
    read = api._Parts.__iter__
    monkeypatch.setattr(api._Parts, "__iter__", lambda self: (time.sleep(0.01) or part for part in read(self)))
    seen = []
    server.upload(source, parent_id=remote, progress=lambda done, total: seen.append(done))
    assert len(set(seen)) > 5 and seen == sorted(seen) and seen[-1] == 4_000_000


def test_a_folder_reports_its_steps(server, remote, tmp_path):
    folder = tmp_path / "Many"
    for i in range(1500):
        (folder / f"d{i % 10}").mkdir(parents=True, exist_ok=True)
        (folder / f"d{i % 10}" / f"{i}.txt").write_text(f"text {i}")
    steps, parts = [], []
    server.upload_folder(folder, remote, say=steps.append, progress=lambda done, total: parts.append(done / total))
    assert steps[0] == "Packing" and any(s.startswith("Unpacking on the server") for s in steps)
    assert parts == sorted(parts) and parts[-1] <= 1
