"""Versions, packages, signatures, and the server's side of installing and updating."""

import os
import stat
import sys

import pytest

import build_client
from strontium import apps
from strontium.client.api import Cancelled
from strontium.desktop import updater
from strontium.server.storage import Mover


@pytest.fixture
def key(tmp_path, monkeypatch):
    monkeypatch.setenv("STRONTIUM_HOME", str(tmp_path / "home"))
    return apps.signing_key()


def make_app(folder, build):
    app = folder / apps.NAME
    (app / "_internal" / "empty").mkdir(parents=True)
    (app / apps.NAME).write_text("#!/bin/sh\necho Đức\n", "utf-8")
    (app / apps.NAME).chmod(0o755)
    if os.name != "nt":
        (app / "_internal" / "link").symlink_to(f"../{apps.NAME}")
    apps.write_build(app, build)
    return app


def test_versions():
    assert apps.next_version("0.0.1") == "0.0.2"
    assert apps.next_version("0.0.9") == "0.0.10"
    assert apps.next_version("0.0.99") == "0.1.0"
    assert apps.next_version("0.99.99") == "1.0.0"
    assert apps.parse_version("v0.0.10") > apps.parse_version("0.0.9")
    for wrong in ("0.0", "0.0.100", "1.2.3.4", "0.0.x", "", "0.0.-1", "0.0.1\n"):
        with pytest.raises(ValueError):
            apps.parse_version(wrong)


def test_packages_keep_links_and_permissions(tmp_path):
    app = make_app(tmp_path / "one", {"version": "0.0.2"})
    apps.pack(app, tmp_path / "app.zip")
    back = apps.unpack(tmp_path / "app.zip", tmp_path / "two")
    assert apps.read_build(back) == {"version": "0.0.2"}
    assert (back / "_internal" / "empty").is_dir()
    if os.name != "nt":
        assert (back / apps.NAME).stat().st_mode & 0o777 == 0o755
        assert os.readlink(back / "_internal" / "link") == f"../{apps.NAME}"


@pytest.mark.parametrize("name, link", [("../out", ""), ("/out", ""), ("app/x", "../../out"), ("app/x", "/etc/passwd"), ("app/../../out", "")])
def test_packages_stay_in_their_folder(tmp_path, name, link):
    import zipfile

    with zipfile.ZipFile(tmp_path / "bad.zip", "w") as z:
        info = zipfile.ZipInfo(name)
        info.external_attr = ((stat.S_IFLNK if link else stat.S_IFREG) | 0o644) << 16
        z.writestr(info, link or "x")
    with pytest.raises(apps.BadPackage):
        apps.unpack(tmp_path / "bad.zip", tmp_path / "in" / "here")
    assert not list(tmp_path.rglob("out"))


def test_only_the_owners_updates_are_accepted(tmp_path, key, monkeypatch):
    package = tmp_path / "app.zip"
    package.write_bytes(b"app")
    signed, public = apps.sign(package, "linux-x64", "0.0.2", key), apps.public_text(key)
    assert apps.check(signed, public, "linux-x64")["version"] == "0.0.2"
    if os.name == "posix":
        assert apps.key_file().stat().st_mode & 0o777 == 0o600
    assert apps.public_text(apps.signing_key()) == public, "the key is kept"
    monkeypatch.setenv("STRONTIUM_HOME", str(tmp_path / "someone else"))
    other = apps.sign(package, "linux-x64", "0.0.3", apps.signing_key())
    changed = {**signed, "manifest": signed["manifest"].replace("0.0.2", "0.0.9")}
    for answer in (other, changed, {**signed, "signature": other["signature"]}, {**signed, "signature": ""}, {}, {"manifest": 1, "signature": 2}):
        with pytest.raises(apps.BadPackage):
            apps.check(answer, public, "linux-x64")
    with pytest.raises(apps.BadPackage):  # a real one, but for another system
        apps.check(signed, public, "mac-arm64")


def test_the_server_offers_apps(cloud, home, outside, owner, key, tmp_path):
    package = tmp_path / "app.zip"
    package.write_bytes(os.urandom(300_000))
    assert all(a["version"] is None for a in owner("GET", "/apps"))
    assert home.get("/api/apps/linux-x64").status_code == 404
    for version in ("0.0.9", "0.0.10"):
        signed = apps.sign(package, "linux-x64", version, key)
        apps.publish(cloud.data / "apps", package, "linux-x64", signed)
    assert [p.name for p in (cloud.data / "apps").glob("*.zip")] == ["linux-x64-0.0.10.zip"], "the old one is gone"
    found = next(a for a in owner("GET", "/apps") if a["system"] == "linux-x64")
    assert (found["version"], found["size"], found["file"]) == ("0.0.10", 300_000, "Strontium Cloud 0.0.10 (Linux).zip")
    assert home.get("/api/apps").status_code == 401
    # At home an app looks before anyone has signed in.
    assert home.get("/api/apps/linux-x64").json() == signed
    whole = home.get("/api/apps/linux-x64/download")
    assert whole.content == package.read_bytes()
    rest = home.get("/api/apps/linux-x64/download", headers={"Range": "bytes=1000-", "If-Range": whole.headers["etag"]})
    assert rest.status_code == 206 and rest.content == whole.content[1000:]
    # From outside only people with an account get it.
    cloud.db.set_setting("funnel_access", "anyone")
    assert outside.get("/api/apps/linux-x64").status_code in (401, 403)
    assert outside.get("/api/apps/linux-x64/download").status_code in (401, 403)
    for odd in ("..", "%2e%2e%2fstrontium", "linux-x64.json", "other"):
        assert home.get(f"/api/apps/{odd}").status_code == 404


def test_apps_move_with_the_storage(cloud, owner, key, tmp_path, monkeypatch):
    package = tmp_path / "app.zip"
    package.write_bytes(b"app")
    apps.publish(cloud.data / "apps", package, "linux-x64", apps.sign(package, "linux-x64", "0.0.2", key))
    mover = Mover(cloud.data, False)
    new = tmp_path / "disk"
    new.mkdir()
    mover.begin(str(new), lambda: None)
    mover.thread.join(20)
    assert mover.finish(), mover.message
    assert apps.published(mover.data / "apps", "linux-x64")


def test_parts_from_elsewhere_get_the_same_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(build_client, "PARTS", tmp_path / "parts")
    monkeypatch.setattr(build_client, "FROM_GITHUB", "http://127.0.0.1:1")
    (tmp_path / "parts").mkdir()
    stamp = apps.source_stamp(build_client.HERE)
    options = {"url": "https://cloud.example.com", "cert": None, "fixed": True, "version": "0.0.2", "key": "k", "source": stamp}
    apps.pack(make_app(tmp_path / "old", {"source": "other code"}), tmp_path / "parts" / "linux-x64.zip")
    assert not build_client.finish("linux-x64", options, tmp_path / "done.zip")
    apps.pack(make_app(tmp_path / "new", {"source": stamp}), tmp_path / "parts" / "linux-x64.zip")
    assert build_client.finish("linux-x64", options, tmp_path / "done.zip")
    assert apps.read_build(apps.unpack(tmp_path / "done.zip", tmp_path / "out")) == options


@pytest.mark.skipif(sys.platform == "win32", reason="there a script changes the places")
@pytest.mark.parametrize("at_once", [True, False])
def test_apps_change_places(tmp_path, monkeypatch, at_once):
    app = make_app(tmp_path / "Applications", {"version": "0.0.1"})
    monkeypatch.setattr(updater, "app_folder", lambda: app)
    if not at_once:
        monkeypatch.setattr(updater, "exchange", lambda one, other: False)
    new = make_app(updater.workplace(app) / "new", {"version": "0.0.2"})
    updater.swap(new)
    assert apps.read_build(app)["version"] == "0.0.2"
    updater.clean()
    assert [p.name for p in app.parent.iterdir()] == [apps.NAME]
    if not at_once:  # the second half fails, so the first is undone
        with pytest.raises(OSError):
            updater.workplace(app).mkdir()
            updater.swap(tmp_path / "missing")
        assert apps.read_build(app)["version"] == "0.0.2"


def test_an_update_can_be_put_off(tmp_path, monkeypatch, key):
    """Nothing of the app has changed when someone presses Later."""
    app = make_app(tmp_path / "Applications", {"version": "0.0.1"})
    monkeypatch.setattr(updater, "app_folder", lambda: app)

    class Client:
        def download(self, *_, **__):
            raise Cancelled

    with pytest.raises(Cancelled):
        updater.prepare(Client(), {"version": "0.0.2", "size": 10, "sha256": ""}, {}, lambda *_: None, None)
    assert apps.read_build(app)["version"] == "0.0.1"


