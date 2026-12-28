"""Moving everything the server stores to another folder, with a real server that restarts in between."""

import json
import os
import subprocess
import sys
import time

import pytest
from conftest import PASSWORD, free_port

from strontium import common
from strontium.client.api import ApiError, CloudClient, probe
from strontium.server import files, storage
from strontium.server.db import Database


class Running:
    def __init__(self, home):
        self.home, self.port, self.funnel = home, free_port(), free_port()
        self.url = f"https://127.0.0.1:{self.port}"
        self.process = None

    def command(self, *args):
        return [sys.executable, "-m", "strontium.server", "--host", "127.0.0.1", "--port", str(self.port), "--funnel-port", str(self.funnel), *args]

    def env(self):
        return {**os.environ, "STRONTIUM_HOME": str(self.home)}

    def start(self):
        self.process = subprocess.Popen(self.command(), env=self.env())
        found = until(lambda: probe(self.url))
        return CloudClient(self.url, found["cert"])

    def stop(self):
        if self.process:
            self.process.terminate()
            self.process.wait(15)

    def once(self, *args):
        done = subprocess.run(self.command(*args), env=self.env(), capture_output=True, text=True, timeout=60)
        return done.returncode, done.stdout + done.stderr


def until(check, seconds=20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            if found := check():
                return found
        except ApiError:
            pass
        time.sleep(0.05)
    raise AssertionError("it didn't happen in time")


@pytest.fixture
def running(tmp_path):
    made = Running(tmp_path / "home")
    yield made
    made.stop()


def test_move_while_running_then_delete_the_old_copy(running, tmp_path):
    client = running.start()
    with pytest.raises(ApiError) as e:
        CloudClient(client.home_url, client.cert).send("POST", "/api/storage/move", json={"folder": str(tmp_path)})
    assert e.value.code == "csrf"  # a website can't do this before there is an owner
    client.token = client.post("/setup", username="ada", password=PASSWORD)["token"]
    root = client.get("/me")["root_id"]
    file = tmp_path / "a.bin"
    file.write_bytes(os.urandom(3_000_000))
    node = client.upload(file, parent_id=root)
    disk = tmp_path / "Disk"
    disk.mkdir()
    (disk / "holiday.txt").write_text("mine")  # so it gets a folder of its own there
    old = client.get("/storage")["path"]
    assert client.post("/storage/check", folder=str(disk))["target"] == str(disk / "Strontium Cloud")
    client.post("/storage/move", folder=str(disk))
    state = until(lambda: (s := client.get("/storage"))["state"] in ("done", "error") and s)
    assert state["state"] == "done", state["message"]
    assert state["path"] == str(disk / "Strontium Cloud") and [o["path"] for o in state["old"]] == [old]
    assert client.bytes(f"/nodes/{node['id']}/content") == file.read_bytes()  # still signed in, with the same certificate
    later = client.post("/folders", parent_id=root, name="Later")

    with pytest.raises(ApiError):
        client.post("/storage/delete-old", folder=str(disk))
    (running.home / "server" / "note.txt").write_text("not from the server")
    client.post("/storage/delete-old", folder=old)
    assert os.listdir(old) == ["note.txt"] and client.get("/storage")["old"] == []
    running.stop()

    client2 = running.start()
    client2.token = client.token
    assert later["id"] in [n["id"] for n in client2.get(f"/nodes/{root}/children")]
    running.stop()

    (disk / "Strontium Cloud").rename(tmp_path / "Renamed")  # as if the disk wasn't connected
    code, said = running.once()
    assert code and "Connect the disk" in said and not (disk / "Strontium Cloud").exists()
    assert running.once("--use-data", str(tmp_path / "Renamed"))[0] == 0
    client3 = running.start()
    client3.token = client.token
    assert client3.get("/me")["username"] == "ada"
    running.stop()

    other = tmp_path / "Other"
    other.mkdir()
    code, said = running.once("--move-data", str(other))
    assert code == 0 and "checked" in said
    assert json.loads((running.home / "storage.json").read_text())["data"] == str(other)


@pytest.fixture
def mover(tmp_path, monkeypatch):
    monkeypatch.setenv("STRONTIUM_HOME", str(tmp_path / "home"))
    data = tmp_path / "home" / "server"
    for i in range(5):
        text = f"file {i}".encode()
        name = storage.hashlib.sha256(text).hexdigest()
        (data / "blobs" / name[:2]).mkdir(parents=True, exist_ok=True)
        (data / "blobs" / name[:2] / name).write_bytes(text)
    Database(data / "strontium.db").close()
    (tmp_path / "new").mkdir()
    return storage.Mover(data, False)


def run_move(mover, folder):
    mover.begin(str(folder), lambda: None)
    mover.thread.join(20)
    return mover.state == "finishing" and mover.finish()


def test_a_failed_move_keeps_the_old_folder_and_can_go_on(mover, tmp_path, monkeypatch):
    old, real, seen = mover.data, storage.os.fsync, []

    def full(fd):
        seen.append(fd)
        if len(seen) == 3:
            raise OSError(storage.errno.ENOSPC, "No space left on device")
        real(fd)

    monkeypatch.setattr(storage.os, "fsync", full)
    assert not run_move(mover, tmp_path / "new")
    assert mover.state == "error" and "full" in mover.message and mover.data == old
    assert storage.find_data(None) == (old, False) and len(list(old.glob("blobs/*/*"))) == 5
    with pytest.raises(SystemExit):
        storage.use_data(tmp_path / "new")  # it isn't complete
    assert run_move(mover, tmp_path / "new")  # the same folder again, now with room
    assert storage.find_data(None) == (tmp_path / "new", False)
    assert len(list((tmp_path / "new").glob("blobs/*/*"))) == 5 and not list((tmp_path / "new").rglob("*.part"))


def test_a_disk_that_stores_garbage_is_noticed(mover, tmp_path, monkeypatch):
    real = storage.sha256_of
    monkeypatch.setattr(storage, "sha256_of", lambda p: "0" * 64 if p.suffix == ".part" else real(p))
    assert not run_move(mover, tmp_path / "new")
    assert "correctly" in mover.message and storage.find_data(None)[0] == mover.data


def test_folders_that_cannot_be_used(mover, tmp_path, monkeypatch):
    def why(path):
        with pytest.raises(storage.CloudError) as e:
            mover.check(str(path))
        return e.value.message

    assert "whole path" in why("some/folder")
    assert "doesn't exist" in why(tmp_path / "missing")
    assert "inside" in why(mover.data)
    monkeypatch.setattr(storage.shutil, "disk_usage", lambda _: type("Usage", (), {"free": 1000}))
    assert "enough room" in why(tmp_path / "new")
    mover.fixed = True
    assert "--data" in why(tmp_path / "new")


def test_only_the_owner_at_the_server(cloud, home, owner, bob, outside):
    cloud.mover = storage.Mover(cloud.data, False)
    bob("GET", "/storage", 403)
    assert outside.get("/api/storage").status_code in (401, 403)
    assert owner("GET", "/storage")["here"] is False
    owner("POST", "/storage/move", 403, json={"folder": "/tmp"})  # another computer at home


def test_everything_moves_into_the_project(mover, tmp_path, monkeypatch):
    """As with a program on F: and a full C:. A stop in between changes nothing."""
    old, project = tmp_path / "profile", tmp_path / "project"
    (tmp_path / "home").rename(old)
    (old / "desktop" / "unfinished").mkdir(parents=True)
    (old / "desktop" / "settings.json").write_text("{}")
    (old / "desktop" / "unfinished" / "x.part").write_text("half")
    (old / "update-key.pem").write_text("secret")
    project.mkdir()
    monkeypatch.delenv("STRONTIUM_HOME")
    monkeypatch.delenv("STRONTIUM_DATA", raising=False)
    monkeypatch.setattr(common, "user_folder", lambda: old)
    for module in (common, storage):
        monkeypatch.setattr(module, "inside_project", lambda: project / "strontium-data")
    new = project / "strontium-data"

    monkeypatch.setattr(storage.shutil, "copytree", lambda *_, **__: (_ for _ in ()).throw(OSError("stopped")))
    with pytest.raises(OSError):
        storage.move_home()
    assert common.home_folder() == old and storage.find_data(None) == (new / "server", False)
    monkeypatch.undo()
    monkeypatch.delenv("STRONTIUM_HOME", raising=False)
    monkeypatch.setattr(common, "user_folder", lambda: old)
    for module in (common, storage):
        monkeypatch.setattr(module, "inside_project", lambda: new)

    storage.move_home()
    assert common.home_folder() == new and storage.find_data(None) == (new / "server", False)
    assert len(list(new.glob("server/blobs/*/*"))) == 5 and (new / "desktop" / "settings.json").is_file()
    assert not (new / "desktop" / "unfinished").exists() and not list(new.rglob("*.pem"))
    after = storage.Mover(new / "server", False)
    assert [o["path"] for o in after.old_copies()] == [str(old / "server")]
    after.delete_old(str(old / "server"))
    assert not (old / "server").exists() and (old / "update-key.pem").is_file()
    monkeypatch.setattr(common.tempfile, "tempdir", None)
    common.own_temp()
    assert common.tempfile.gettempdir() == str(new / "temp")


def test_a_finished_upload_needs_no_second_room(owner, cloud, monkeypatch):
    """The file is on the disk already when it is finished, so only its size once has to fit."""
    size = 3_000_000
    free = {"now": files.FREE_SPACE_RESERVE + size + 1000}
    monkeypatch.setattr(files.shutil, "disk_usage", lambda _: type("Usage", (), {"free": free["now"]}))
    content = os.urandom(size)
    root = owner.me["root_id"]
    started = owner("POST", "/uploads", json={"parent_id": root, "name": "film.mov", "size": size})
    owner("PUT", f"/uploads/{started['id']}?offset=0", content=content)
    free["now"] -= size
    done = owner("POST", f"/uploads/{started['id']}/finish", json={"sha256": storage.hashlib.sha256(content).hexdigest()})
    assert done["size"] == size
    owner("POST", "/uploads", 507, json={"parent_id": root, "name": "next.mov", "size": size})  # it says so before the upload
