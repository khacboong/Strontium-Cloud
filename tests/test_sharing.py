import json
import time

import pytest
from starlette.websockets import WebSocketDisconnect


@pytest.fixture
def folder(owner):
    f = owner("POST", "/folders", json={"parent_id": owner.root, "name": "Shared"})
    f["file"] = owner.upload("a.txt", b"hello", parent=f["id"])["id"]
    return f


def test_roles(owner, bob, folder):
    fid, file = folder["id"], folder["file"]
    share = {"username": "bob"}
    owner("POST", f"/nodes/{fid}/shares", json={**share, "role": "viewer"})
    assert [n["name"] for n in bob("GET", "/shared")] == ["Shared"]
    assert bob("GET", f"/nodes/{file}/content") == b"hello"
    assert [p["name"] for p in bob("GET", f"/nodes/{file}")["path"]] == ["Shared", "a.txt"]
    bob("POST", f"/nodes/{file}/comments", 403, json={"body": "hi"})
    owner("POST", f"/nodes/{fid}/shares", json={**share, "role": "commenter"})
    bob("POST", f"/nodes/{file}/comments", json={"body": "hi"})
    bob("PATCH", f"/nodes/{file}", 403, json={"name": "b.txt"})
    owner("POST", f"/nodes/{fid}/shares", json={**share, "role": "editor"})
    bob("PATCH", f"/nodes/{file}", json={"name": "b.txt"})
    bob("DELETE", f"/nodes/{fid}", 403)  # it's the owner's folder
    bob("PATCH", f"/nodes/{file}", 403, json={"parent_id": bob.root})  # would take it away from the owner
    bob("GET", f"/nodes/{fid}/sharing", 403)
    shares = owner("GET", f"/nodes/{fid}/sharing")["shares"]
    assert len(shares) == 1
    assert owner("GET", f"/nodes/{file}/sharing")["shares"][0]["inherited_from"] == "Shared"
    owner("DELETE", f"/shares/{shares[0]['id']}")
    bob("GET", f"/nodes/{file}", 404)


def test_groups(owner, bob, folder):
    group = owner("POST", "/groups", json={"name": "Family"})["id"]
    owner("POST", f"/groups/{group}/members", json={"username": "BOB"})
    owner("POST", f"/nodes/{folder['id']}/shares", json={"group": "family", "role": "viewer"})
    bob("GET", f"/nodes/{folder['file']}")
    bob("PUT", f"/groups/{group}", 403, json={"name": "Mine"})
    bob("DELETE", f"/groups/{group}/members/{bob.me['id']}")  # leaves it
    bob("GET", f"/nodes/{folder['file']}", 404)


def test_keys(cloud, owner, join, folder):
    bob, carol = join("bob"), join("carol")
    key = owner("POST", f"/nodes/{folder['id']}/keys", json={"max_uses": 1, "role": "editor"})
    typed = key["code"].lower().replace("-", " ")
    assert bob("POST", "/keys/redeem", json={"code": typed})["name"] == "Shared"
    bob("POST", "/keys/redeem", json={"code": typed})  # again, doesn't count
    carol("POST", "/keys/redeem", 404, json={"code": typed})
    share = owner("GET", f"/nodes/{folder['id']}/sharing")["shares"][0]
    owner("DELETE", f"/shares/{share['id']}")
    bob("POST", "/keys/redeem", 403, json={"code": typed})

    key = owner("POST", f"/nodes/{folder['id']}/keys", json={"days": 1})
    carol("POST", "/keys/redeem", json={"code": key["code"]})
    carol("GET", f"/nodes/{folder['file']}")
    cloud.db.conn.execute("UPDATE share_keys SET expires_at=? WHERE id=?", (time.time() - 1, key["id"]))
    carol("GET", f"/nodes/{folder['file']}", 404)

    key = owner("POST", f"/nodes/{folder['id']}/keys", json={})
    carol("POST", "/keys/redeem", json={"code": key["code"]})
    owner("DELETE", f"/keys/{key['id']}")
    carol("GET", f"/nodes/{folder['file']}", 404)


def test_key_guessing_is_throttled(owner, bob):
    for _ in range(10):
        bob("POST", "/keys/redeem", 404, json={"code": "AAAA-AAAA-AAAA"})
    bob("POST", "/keys/redeem", 429, json={"code": "AAAA-AAAA-AAAA"})


def test_public_link(cloud, home, owner, folder):
    other = owner.upload("private.txt", b"private")
    link = owner("POST", f"/nodes/{folder['id']}/links", json={"password": "swordfish"})
    base = "/api/public/" + link["path"].split("/")[-1]
    assert home.get(base).json()["code"] == "need_password"
    assert home.get(f"{base}/content?node={folder['file']}").status_code == 401
    assert home.post(f"{base}/unlock", json={"password": "wrong"}).status_code == 403
    assert home.post(f"{base}/unlock", json={"password": "swordfish"}).status_code == 200
    assert [c["name"] for c in home.get(base).json()["children"]] == ["a.txt"]
    assert home.get(f"{base}/content?node={folder['file']}").content == b"hello"
    for node in (other["id"], owner.root):
        assert home.get(f"{base}?node={node}").status_code == 404
        assert home.get(f"{base}/content?node={node}").status_code == 404
    cloud.db.conn.execute("UPDATE links SET expires_at=1")
    assert home.get(base).status_code == 404


def test_link_stops_when_item_is_trashed(home, owner, folder):
    base = "/api/public/" + owner("POST", f"/nodes/{folder['id']}/links", json={})["path"].split("/")[-1]
    assert home.get(base).status_code == 200
    owner("DELETE", f"/nodes/{folder['id']}")
    assert home.get(base).status_code == 404


def test_shared_drive(owner, join):
    bob, carol = join("bob"), join("carol")
    bob("POST", "/drives", 403, json={"name": "Mine"})
    drive = owner("POST", "/drives", json={"name": "Family"})
    owner("PUT", f"/drives/{drive['id']}/members/{bob.me['id']}", 404, json={"role": "editor"})  # only with the username
    owner("POST", f"/drives/{drive['id']}/members", json={"username": "bob"})
    f = bob.upload("a.txt", b"x", parent=drive["root_id"])
    assert [d["name"] for d in bob("GET", "/drives")] == ["My files", "Family"]
    carol("GET", f"/nodes/{f['id']}", 404)
    bob("POST", f"/drives/{drive['id']}/members", 403, json={"username": "carol"})
    owner("PUT", f"/drives/{drive['id']}/members/{owner.me['id']}", 400, json={"role": "viewer"})
    owner("DELETE", f"/drives/{drive['id']}", 409)
    bob("PUT", f"/drives/{drive['id']}/members/{bob.me['id']}", json={"role": "none"})
    bob("GET", f"/nodes/{f['id']}", 404)


def next_of(ws, kind):
    while True:
        message = json.loads(ws.receive_text())
        if message["t"] == kind:
            return message


def test_live_editing(cloud, home, owner, bob, folder):
    owner("POST", f"/nodes/{folder['id']}/shares", json={"username": "bob", "role": "editor"})
    url = f"wss://home/api/live/{folder['file']}"
    with home.websocket_connect(url, headers=owner.headers) as a, home.websocket_connect(url, headers=bob.headers) as b:
        assert next_of(a, "init")["text"] == "hello" and next_of(b, "init")["can_edit"]
        a.send_json({"t": "op", "rev": 0, "op": [5, " world"], "id": "1"})
        assert next_of(a, "ack")["rev"] == 1
        # b hadn't seen that yet
        b.send_json({"t": "op", "rev": 0, "op": ["Oh, ", 5], "id": "2"})
        assert next_of(b, "op")["op"] == [5, " world"]
        assert next_of(a, "op")["op"] == ["Oh, ", 11]
        next_of(a, "saved")
        assert owner("GET", f"/nodes/{folder['file']}/content") == b"Oh, hello world"
        # access removed while typing
        share = owner("GET", f"/nodes/{folder['id']}/sharing")["shares"][0]
        owner("DELETE", f"/shares/{share['id']}")
        b.send_json({"t": "op", "rev": 2, "op": [15, "!"], "id": "3"})
        with pytest.raises(WebSocketDisconnect):
            while True:
                b.receive_text()


def test_live_needs_access(home, owner, bob, folder):
    with pytest.raises(WebSocketDisconnect), home.websocket_connect(f"wss://home/api/live/{folder['file']}", headers=bob.headers) as ws:
        ws.receive_text()


def test_webdav(home, owner):
    app = owner("POST", "/me/app-passwords", json={"name": "Phone"})
    auth = (app["username"], app["password"])
    assert home.request("PROPFIND", "/dav/").status_code == 401
    assert home.request("PROPFIND", "/dav/", auth=("ada", "wrong")).status_code == 401
    assert "My%20files/" in home.request("PROPFIND", "/dav/", auth=auth).text
    assert home.request("MKCOL", "/dav/My files/Cam", auth=auth).status_code == 201
    headers = {"X-OC-Mtime": "1500000000"}
    assert home.put("/dav/My files/Cam/a&b.jpg", content=b"pic", auth=auth, headers=headers).status_code == 201
    listing = home.request("PROPFIND", "/dav/My files/Cam", auth=auth, headers={"Depth": "1"}).text
    assert "a%26b.jpg" in listing and "a&amp;b.jpg" in listing
    to = {"Destination": "https://home/dav/My%20files/c.jpg"}
    assert home.request("MOVE", "/dav/My files/Cam/a&b.jpg", auth=auth, headers=to).status_code == 201
    assert home.get("/dav/My files/c.jpg", auth=auth).content == b"pic"
    assert home.delete("/dav/My files/c.jpg", auth=auth).status_code == 204
    assert home.get("/api/me", headers={"Authorization": f"Bearer {app['password']}"}).status_code == 401
