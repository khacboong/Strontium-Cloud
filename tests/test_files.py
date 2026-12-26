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
