import time

import pyotp
import pytest
from conftest import PASSWORD, Api

from strontium.server.app import is_home_address


def login(client, expect=200, **body):
    response = client.post("/api/login", json={"username": "ada", "password": PASSWORD, **body})
    assert response.status_code == expect, response.text
    return response.json()


def test_setup_works_once_and_needs_the_code(cloud, home):
    body = {"username": "eve", "password": PASSWORD}
    assert home.post("/api/setup", json=body).status_code == 403
    assert home.post("/api/setup", json={**body, "setup_code": cloud.setup_code}).status_code == 200
    assert home.post("/api/setup", json={**body, "username": "eve2", "setup_code": cloud.setup_code}).status_code == 409


def test_login_throttle(home, owner):
    login(home)
    for _ in range(10):
        login(home, 401, password="wrong password")
    login(home, 429)


def test_unknown_user_looks_the_same(home, owner):
    a = login(home, 401, username="nobody", password="x")
    b = login(home, 401, password="x")
    assert a == b


def test_two_factor(home, owner, monkeypatch):
    owner("POST", "/me/2fa/start", 403, json={"password": "nope"})
    secret = owner("POST", "/me/2fa/start", json={"password": PASSWORD})["secret"]
    totp = pyotp.TOTP(secret)
    owner("POST", "/me/2fa/confirm", 400, json={"code": "000000" if totp.now() != "000000" else "111111"})
    first = totp.now()
    recovery = owner("POST", "/me/2fa/confirm", json={"code": first})["recovery_codes"]
    assert login(home, 401)["code"] == "need_code"
    assert login(home, 401, code=first)["code"] == "wrong_code"  # each code works once
    login(home, code=totp.at(time.time() + 30))
    login(home, code=recovery[0].lower())
    login(home, 401, code=recovery[0])


def test_every_route_needs_a_login(home, owner):
    open_routes = {"/api/info", "/api/setup", "/api/login", "/api/join", "/api/pair", "/", "/s/{token}", "/web/{name}"}
    checked = 0
    for path, methods in all_routes(home.app.app):
        if path in open_routes or path.startswith(("/api/public/", "/dav")):
            continue
        for method in methods:
            url = path.replace("{number}", "1")
            for name in ("node_id", "user_id", "drive_id", "session_id", "share_id", "key_id", "link_id", "group_id",
                         "invite_id", "upload_id", "job_id", "comment_id"):  # fmt: skip
                url = url.replace("{" + name + "}", "x")
            response = home.request(method, url, params={"offset": 0, "q": "x", "ids": "x"})
            assert response.status_code == 401, f"{method} {path} gave {response.status_code}"
            checked += 1
    assert checked > 60


def all_routes(app):
    from strontium.server import dav, routes_accounts, routes_files, routes_sharing

    for module in (routes_accounts, routes_files, routes_sharing, dav):
        for route in module.router.routes:
            if getattr(route, "methods", None):
                yield route.path, route.methods - {"HEAD"}


def test_members_cannot_use_owner_routes(home, bob):
    for method, path in [("GET", "/admin/users"), ("GET", "/admin/funnel"), ("POST", "/admin/invites"), ("GET", "/admin/invites")]:
        bob(method, path, 403, **({"json": {}} if method == "POST" else {}))
    bob("PUT", "/admin/funnel", 403, json={"provider": "ngrok", "access": "anyone"})


def test_private_files_stay_private(owner, bob):
    node = owner.upload("secret.txt", b"secret")
    for path in ("", "/content", "/children", "/tree", "/thumb", "/preview", "/versions", "/comments", "/activity", "/sharing"):
        bob("GET", f"/nodes/{node['id']}{path}", 404)
    bob("PATCH", f"/nodes/{node['id']}", 404, json={"name": "x"})
    bob("DELETE", f"/nodes/{node['id']}", 404)
    bob("POST", f"/nodes/{node['id']}/copy", 404, json={"parent_id": bob.root})
    bob("GET", f"/zip?ids={node['id']}", 404)
    bob("POST", "/uploads", 404, json={"parent_id": owner.root, "name": "x", "size": 1})
    bob("POST", "/uploads", 404, json={"node_id": node["id"], "size": 1})
    up = owner("POST", "/uploads", json={"parent_id": owner.root, "name": "x", "size": 1})
    bob("PUT", f"/uploads/{up['id']}?offset=0", 404, content=b"x")


def test_cookies_need_the_extra_header(home, owner):
    response = home.post("/api/login", json={"username": "ada", "password": PASSWORD}, headers={"X-Strontium": "1"})
    assert "token" not in response.json()
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "secure" in cookie
    assert home.get("/api/me").status_code == 200
    assert home.post("/api/folders", json={"parent_id": "x", "name": "y"}).json()["code"] == "csrf"
    home.cookies.clear()


def test_uploaded_pages_cannot_run(home, owner):
    for name in ("evil.html", "evil.svg", "evil.xhtml", "evil.js"):
        node = owner.upload(name, b"<script>alert(1)</script>")
        r = home.get(f"/api/nodes/{node['id']}/content", headers=owner.headers)
        assert "sandbox" in r.headers["content-security-policy"]
        assert r.headers["content-type"].startswith("text/plain") or "attachment" in r.headers["content-disposition"]
        assert r.headers["x-content-type-options"] == "nosniff"


def test_home_addresses():
    for host in ("192.168.1.2", "10.0.0.1", "172.16.3.4", "127.0.0.1", "::1", "fe80::1%eth0", "::ffff:192.168.1.2"):
        assert is_home_address(host), host
    for host in ("8.8.8.8", "100.64.0.1", "2001:4860::1", "::ffff:8.8.8.8", "0.0.0.0", "nonsense", ""):
        assert not is_home_address(host), host


def test_internet_addresses_are_refused_on_the_home_port(cloud, home):
    from starlette.testclient import TestClient

    stranger = TestClient(home.app, base_url="https://home", client=("8.8.8.8", 1))
    assert stranger.get("/api/info", headers={"X-Forwarded-For": "192.168.1.2"}).status_code == 403


def test_plain_http_only_works_on_the_home_computer(home):
    from starlette.testclient import TestClient

    phone = TestClient(home.app, base_url="http://192.168.1.2:8765", client=("192.168.1.5", 1), follow_redirects=False)
    r = phone.get("/?a=1")
    assert r.status_code == 307 and r.headers["location"] == "https://192.168.1.2:8765/?a=1"
    assert phone.post("/api/login", json={}).status_code == 426
    here = TestClient(home.app, base_url="http://localhost:8765", client=("127.0.0.1", 1))
    assert here.get("/api/info").status_code == 200


def set_access(cloud, access):
    cloud.db.set_setting("funnel", {"provider": "custom", "access": access, "url": "https://x.example", "token": ""})


def test_funnel_modes(cloud, home, outside, owner):
    node = owner.upload("a.txt", b"x")
    link = owner("POST", f"/nodes/{node['id']}/links", json={})["path"].split("/")[-1]
    away = Api(outside, owner.token)

    away("GET", "/info", 403)  # home only

    set_access(cloud, "devices")
    away("GET", "/me")  # this device signed in at home
    assert login(outside, 403)["code"] == "home_only"
    assert outside.get(f"/api/public/{link}").status_code == 403
    code = owner("POST", "/me/pair")["code"]
    phone = Api(outside, outside.post("/api/pair", json={"code": code}).json()["token"])
    phone("GET", "/me")
    assert outside.post("/api/pair", json={"code": code}).status_code == 404

    set_access(cloud, "anyone")
    stranger = Api(outside, login(outside)["token"])
    stranger("GET", "/me")
    assert outside.get(f"/api/public/{link}").status_code == 200

    set_access(cloud, "devices")
    stranger("GET", "/me", 403)  # signed in from outside, so not one of the home devices
    code = None
    set_access(cloud, "anyone")
    code = stranger("POST", "/me/pair")["code"]
    set_access(cloud, "devices")
    assert outside.post("/api/pair", json={"code": code}).status_code == 403


def test_outside_can_require_two_factor(cloud, outside, owner):
    set_access(cloud, "anyone")
    cloud.db.set_setting("outside_needs_2fa", True)
    assert login(outside, 403)["code"] == "need_2fa"


def test_disabling_and_password_change_end_sessions(home, owner, bob):
    second = Api(home, login(home, username="bob")["token"])
    bob("POST", "/me/password", json={"old": PASSWORD, "new": "another fine password"})
    second("GET", "/me", 401)
    owner("PATCH", f"/admin/users/{bob.me['id']}", json={"disabled": True})
    bob("GET", "/me", 401)
    login(home, 403, username="bob", password="another fine password")


@pytest.mark.parametrize("password", ["short", "aaaaaaaaaaaa", "1234567890", "carol12345"])
def test_weak_passwords(home, owner, password):
    code = owner("POST", "/admin/invites", json={})["code"]
    body = {"invite": code, "username": "carol", "password": password}
    assert home.post("/api/join", json=body).status_code == 400


def test_secrets_are_not_stored_in_clear(cloud, owner):
    dump = "\n".join(cloud.db.conn.iterdump())
    assert PASSWORD not in dump and owner.token not in dump
