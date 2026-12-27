import hashlib
import io
import zipfile

import pytest


def test_upload_download_and_verify(owner):
    data = b"hello world" * 1000
    node = owner.upload("a.txt", data, modified_at=1_600_000_000)
    assert node["sha256"] == hashlib.sha256(data).hexdigest() and node["modified_at"] == 1_600_000_000
    assert owner("GET", f"/nodes/{node['id']}/content") == data


def test_damaged_upload_is_refused(owner):
    error = owner.upload("a.txt", b"damaged on the way", expect=422, sha=hashlib.sha256(b"original").hexdigest())
    assert error["code"] == "checksum"
    assert owner.names() == []


def test_upload_resumes(owner):
    data = bytes(range(256)) * 100
    up = owner("POST", "/uploads", json={"parent_id": owner.root, "name": "b.bin", "size": len(data)})
    owner("PUT", f"/uploads/{up['id']}?offset=0", content=data[:1000])
    assert owner("GET", f"/uploads/{up['id']}")["offset"] == 1000
    owner("PUT", f"/uploads/{up['id']}?offset=5", 409, content=b"x")
    sha = hashlib.sha256(data).hexdigest()
    owner("POST", f"/uploads/{up['id']}/finish", 409, json={"sha256": sha})
    owner("PUT", f"/uploads/{up['id']}?offset=1000", content=data[1000:])
    owner("PUT", f"/uploads/{up['id']}?offset={len(data)}", 413, content=b"too much")
    owner("POST", f"/uploads/{up['id']}/finish", json={"sha256": sha})


def make_zip(entries):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return out.getvalue()


def upload_folder(api, name, data):
    import time

    job = api.upload(name, data, unpack=True)["job"]
    for _ in range(200):
        state = api("GET", f"/jobs/{job}")
        if state["state"] != "working":
            return state
        time.sleep(0.02)
    raise AssertionError("never finished")


def test_folder_goes_up_as_one_zip_and_is_unpacked(owner):
    files = {"readme.txt": b"hi", "empty/": b"", "sub/deep/é.bin": bytes(5000), "sub/x.txt": b"x"}
    state = upload_folder(owner, "Trip", make_zip(files))
    assert state["state"] == "done"
    top = state["node"]["id"]
    assert owner.names() == ["Trip"]
    tree = {n["name"]: n for n in owner("GET", f"/nodes/{top}/tree")}
    assert set(tree) == {"Trip", "readme.txt", "empty", "sub", "deep", "é.bin", "x.txt"}
    assert tree["é.bin"]["sha256"] == hashlib.sha256(bytes(5000)).hexdigest()


@pytest.mark.parametrize("bad", ["../evil.txt", "/etc/passwd", "a/../../b", "a\\..\\b", "C:/x", "a//b"])
def test_zip_with_bad_paths_is_refused(owner, bad):
    # zipfile normalises some names while writing, so patch the raw bytes
    data = make_zip({"q" * len(bad): b"x"}).replace(b"q" * len(bad), bad.encode())
    state = upload_folder(owner, "Bad", data)
    assert state["state"] == "error"
    assert owner.names() == []


def test_zip_bomb_is_refused(cloud, owner):
    owner("PATCH", f"/admin/users/{owner.me['id']}", json={"set_quota": True, "quota": 1_000_000})
    bomb = make_zip({"zeros": bytes(20_000_000)})
    assert len(bomb) < 100_000
    assert upload_folder(owner, "Bomb", bomb)["code"] == "quota"
    assert owner.names() == []


def test_damaged_zip(owner):
    data = bytearray(make_zip({"a.bin": bytes(range(256)) * 50}))
    data[60] ^= 0xFF
    assert upload_folder(owner, "Broken", bytes(data))["code"] == "bad_zip"


def test_versions(owner):
    node = owner.upload("a.txt", b"one")
    owner.upload("A.TXT", b"two")  # same name on Windows and macOS, so a new version
    assert owner.names() == ["a.txt"]
    versions = owner("GET", f"/nodes/{node['id']}/versions")
    assert [v["number"] for v in versions] == [2, 1]
    assert owner("GET", f"/nodes/{node['id']}/content?version=1") == b"one"
    owner("POST", f"/nodes/{node['id']}/versions/1/restore")
    assert owner("GET", f"/nodes/{node['id']}/content") == b"one"
    owner.upload("", b"x", node_id=node["id"], if_version=1, expect=409)


def test_trash_and_cleanup(cloud, owner):
    folder = owner("POST", "/folders", json={"parent_id": owner.root, "name": "F"})
    node = owner.upload("a.txt", b"unique content", parent=folder["id"])
    blob = cloud.files.blob(node["sha256"])
    owner("DELETE", f"/nodes/{folder['id']}?forever=true", 400)
    owner("DELETE", f"/nodes/{folder['id']}")
    owner("GET", f"/nodes/{node['id']}/content", 404)
    assert owner("GET", "/search?q=unique") == []
    assert [n["name"] for n in owner("GET", "/trash")] == ["F"]
    owner("POST", "/folders", json={"parent_id": owner.root, "name": "F"})
    owner("POST", f"/nodes/{folder['id']}/restore")
    assert owner.names() == ["F", "F (1)"]
    owner("DELETE", f"/nodes/{folder['id']}")
    assert blob.exists()
    owner("POST", "/trash/empty")
    assert not blob.exists() and owner.me["used"] == 0


def test_move_copy_rename(owner):
    a = owner("POST", "/folders", json={"parent_id": owner.root, "name": "A"})
    b = owner("POST", "/folders", json={"parent_id": a["id"], "name": "B"})
    f = owner.upload("f.txt", b"f", parent=b["id"])
    owner("PATCH", f"/nodes/{a['id']}", 400, json={"parent_id": b["id"]})
    owner("POST", f"/nodes/{a['id']}/copy", 400, json={"parent_id": b["id"]})
    owner("POST", f"/nodes/{a['id']}/copy", json={"parent_id": owner.root})
    assert owner.names() == ["A", "A (1)"]
    owner("PATCH", f"/nodes/{f['id']}", json={"parent_id": owner.root, "name": "g.txt"})
    assert owner.names(b["id"]) == [] and "g.txt" in owner.names()
    owner("PATCH", f"/nodes/{f['id']}", 400, json={"name": "a/b"})
    owner("PATCH", f"/nodes/{f['id']}", 409, json={"name": "a"})
    owner("DELETE", f"/nodes/{owner.root}", 400)


def test_every_account_gets_the_standard_limit(tmp_path, cloud, owner, bob, join):
    from strontium.server.context import STANDARD_QUOTA, Cloud

    assert STANDARD_QUOTA == 30 * 10**9 and owner.me["quota"] == bob.me["quota"] == STANDARD_QUOTA
    carol = join("carol")
    owner("PATCH", f"/admin/users/{bob.me['id']}", json={"set_quota": True, "quota": 77})
    owner("PATCH", f"/admin/users/{carol.me['id']}", json={"set_quota": True, "quota": None})
    Cloud(cloud.data).close()  # another start keeps what the owner chose
    assert bob.me["quota"] == 77 and carol.me["quota"] is None

    with cloud.db.tx() as c:  # a cloud from before the standard limit
        c.execute("DELETE FROM settings WHERE key='standard_quota'")
    Cloud(cloud.data).close()
    assert bob.me["quota"] == 77 and carol.me["quota"] == STANDARD_QUOTA


def test_over_the_limit_keeps_every_file(owner, bob):
    f = bob.upload("a.txt", b"x" * 100)
    owner("PATCH", f"/admin/users/{bob.me['id']}", json={"set_quota": True, "quota": 50})
    bob("POST", "/uploads", 413, json={"name": "b", "size": 1, "parent_id": bob.root})
    assert bob("GET", f"/nodes/{f['id']}/content") == b"x" * 100
    bob("PATCH", f"/nodes/{f['id']}", json={"name": "still mine.txt"})


def zip_of(response):
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    assert archive.testzip() is None
    return archive


def test_zip_download_knows_its_size_and_continues(home, owner):
    folder = owner("POST", "/folders", json={"name": "Räume", "parent_id": owner.root})
    owner("POST", "/folders", json={"name": "empty", "parent_id": folder["id"]})
    a = owner.upload("ä.txt", b"text " * 200_000, parent=folder["id"])
    owner.upload("b.bin", bytes(range(256)) * 3000, parent=folder["id"])
    owner.upload("none.txt", b"", parent=folder["id"])
    url = f"/api/zip?ids={folder['id']},{a['id']}"
    whole = home.get(url, headers=owner.headers)
    assert int(whole.headers["content-length"]) == len(whole.content)
    assert set(zip_of(whole).namelist()) == {"Räume/", "Räume/empty/", "Räume/ä.txt", "Räume/b.bin", "Räume/none.txt", "ä.txt"}
    size, etag = len(whole.content), whole.headers["etag"]
    for start in (1, 700_000, size - 1):
        rest = home.get(url, headers={**owner.headers, "Range": f"bytes={start}-", "If-Range": etag})
        assert rest.status_code == 206 and rest.content == whole.content[start:]
        assert rest.headers["content-range"] == f"bytes {start}-{size - 1}/{size}"
    assert home.get(url, headers={**owner.headers, "Range": f"bytes={size}-"}).status_code == 416
    owner.upload("new.txt", b"new", parent=folder["id"])
    changed = home.get(url, headers={**owner.headers, "Range": "bytes=5-", "If-Range": etag})
    assert changed.status_code == 200 and "Räume/new.txt" in zip_of(changed).namelist()


@pytest.mark.parametrize("limits", [{"ZIP64_LIMIT": 1000}, {"ZIP64_LIMIT": 5000}, {"ZIP_FILECOUNT_LIMIT": 3}])
def test_large_zips_know_their_size_too(cloud, owner, monkeypatch, limits):
    for name, value in limits.items():
        monkeypatch.setattr(zipfile, name, value)
    ids = [owner.upload(f"{n}.bin", bytes(n))["id"] for n in (0, 10, 999, 1000, 1001, 4000, 5000, 5001, 7000)]
    plan = cloud.files.zip_plan(ids)
    data = b"".join(plan.stream())
    assert len(data) == plan.size
    assert len(zipfile.ZipFile(io.BytesIO(data)).namelist()) == 9


def test_quota(owner, bob):
    owner("PATCH", f"/admin/users/{bob.me['id']}", json={"set_quota": True, "quota": 10})
    bob("POST", "/uploads", 413, json={"parent_id": bob.root, "name": "x", "size": 11})
    bob.upload("x", b"1234567890")
    bob("POST", "/files", 413, json={"parent_id": bob.root, "name": "y.txt", "text": "z"})


def test_search_names_and_text(owner, bob):
    owner.upload("Holiday plan.md", b"We fly to Lisbon in spring")
    assert owner("GET", "/search?q=liday")[0]["name"] == "Holiday plan.md"
    assert owner("GET", "/search?q=lisb spring")[0]["name"] == "Holiday plan.md"
    assert owner("GET", '/search?q="%27 OR *') == []
    assert owner("GET", "/search?q=%25") == []
    assert bob("GET", "/search?q=lisbon") == []


def test_zip_download(owner):
    folder = owner("POST", "/folders", json={"parent_id": owner.root, "name": "F"})
    owner.upload("a.txt", b"aaa", parent=folder["id"])
    b = owner.upload("b.bin", bytes(700_000))
    with zipfile.ZipFile(io.BytesIO(owner("GET", f"/zip?ids={folder['id']},{b['id']}"))) as z:
        assert z.testzip() is None and sorted(z.namelist()) == ["F/", "F/a.txt", "b.bin"]


def test_previews(owner, png):
    pic = owner.upload("p.png", png)
    assert owner("GET", f"/nodes/{pic['id']}/thumb")[:2] == b"\xff\xd8"
    fake = owner.upload("fake.jpg", b"not a picture")
    owner("GET", f"/nodes/{fake['id']}/thumb", 415)
    from openpyxl import Workbook

    book, out = Workbook(), io.BytesIO()
    book.active.append(["<script>alert(1)</script>", 42])
    book.save(out)
    sheet = owner.upload("s.xlsx", out.getvalue())
    from strontium.server import previews

    previews._find_office, saved = lambda: None, previews._find_office
    try:
        html = owner("GET", f"/nodes/{sheet['id']}/preview")
    finally:
        previews._find_office = saved
    assert b"42" in html and b"<script>" not in html


def test_range_requests(owner):
    v = owner.upload("v.mp4", bytes(range(100)))
    r = owner.client.get(f"/api/nodes/{v['id']}/content", headers={**owner.headers, "Range": "bytes=10-19"})
    assert r.status_code == 206 and r.content == bytes(range(10, 20))


def test_closing_while_another_thread_reads(tmp_path):
    """SQLite crashes the whole program if a connection is closed under a running query."""
    import sqlite3
    import threading

    from strontium.server.context import Cloud

    for i in range(20):
        cloud = Cloud(tmp_path / str(i))
        started = threading.Event()

        def busy(db=cloud.db, started=started):
            try:
                for _ in range(100):
                    db.all("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<20000) SELECT * FROM n")
                    started.set()
            except sqlite3.ProgrammingError:
                pass

        thread = threading.Thread(target=busy)
        thread.start()
        started.wait(10)
        cloud.close()
        thread.join(10)
        assert not thread.is_alive()


def test_an_upload_can_go_to_another_folder_at_the_end(owner, bob):
    first, second = (owner("POST", "/folders", json={"parent_id": owner.root, "name": n})["id"] for n in ("First", "Second"))

    def send(name, data, target, expect=200, **body):
        up = owner("POST", "/uploads", json={"name": name, "size": len(data), "parent_id": first, **body})
        owner("PUT", f"/uploads/{up['id']}?offset=0", content=data)
        assert owner.names(first) == []  # it only shows up when it's complete
        return owner("POST", f"/uploads/{up['id']}/finish", expect, json={"sha256": hashlib.sha256(data).hexdigest(), "parent_id": target})

    file = send("a.txt", b"hello", second)
    assert owner.names(second) == ["a.txt"] and owner.names(first) == []
    send("b.txt", b"hello", bob.root, expect=404)
    send("b.txt", b"hello", file["id"], expect=400)
    job = send("Trip", make_zip({"x/y.txt": b"y"}), second, unpack=True)["job"]
    wait_for = [owner("GET", f"/jobs/{job}")]
    while wait_for[-1]["state"] == "working":
        wait_for.append(owner("GET", f"/jobs/{job}"))
    assert wait_for[-1]["state"] == "done" and sorted(owner.names(second)) == ["Trip", "a.txt"] and owner.names(first) == []


def test_search_follows_changed_and_deleted_files(owner, cloud):
    node = owner.upload("a.txt", b"walrus")
    owner.upload("a.txt", b"penguin")
    found = lambda word: [n["name"] for n in owner("GET", f"/search?q={word}")]  # noqa: E731
    assert found("penguin") == ["a.txt"] and found("walrus") == []
    cloud.files._purge(node["id"])
    assert found("penguin") == [] and cloud.db.one("SELECT COUNT(*) AS n FROM search_rows")["n"] == 0


def test_search_of_an_older_cloud_still_works(tmp_path):
    from strontium.server.db import Database

    db = Database(tmp_path / "cloud.db")
    db.conn.executescript("""PRAGMA foreign_keys=OFF; DROP TABLE search_rows;
        INSERT INTO nodes(id,drive_id,kind,name,name_key,created_at,modified_at) VALUES ('n','d','file','a','a',0,0);
        INSERT INTO search_index(rowid, node_id, body) VALUES (7, 'n', 'walrus')""")
    db.close()
    db = Database(tmp_path / "cloud.db")
    assert [tuple(r) for r in db.all("SELECT * FROM search_rows")] == [("n", 7)]
    db.close()
