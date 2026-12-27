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


def test_account_changes_need_a_code(cloud, home, owner, monkeypatch):
    secret = owner("POST", "/me/2fa/start", json={"password": PASSWORD})["secret"]
    backup = owner("POST", "/me/2fa/confirm", json={"code": pyotp.TOTP(secret).now()})["recovery_codes"]
    changes = [
        ("POST", "/me/password", {"old": PASSWORD, "new": "another long password"}),
        ("POST", "/me/2fa/start", {"password": PASSWORD}),
        ("POST", "/me/2fa/start", {"password": PASSWORD, "email": "ada@example.com"}),
        ("POST", "/me/2fa/off", {"password": PASSWORD}),
        ("POST", "/me/pair", None), ("POST", "/me/app-passwords", {"name": "x"}), ("DELETE", "/me/providers/google", None),
    ]  # fmt: skip
    for method, path, body in changes:
        assert owner(method, path, 403, json=body)["code"] == "verify", path
    asked = owner("POST", "/me/verify", 401)
    assert asked["code"] == "need_code" and asked["by"] == "app"
    owner("POST", "/me/verify", 400, json={"code": "nonsense"})
    other = Api(home, login(home, code=backup[1])["token"])
    owner("POST", "/me/verify", json={"code": backup[0]})
    owner("GET", "/me/verified")
    other("GET", "/me/verified", 403)  # it counts for one device only
    owner("POST", "/me/verify", json={"code": pyotp.TOTP(secret).at(time.time() + 30)})
    cloud.verified = {k: v - 61 for k, v in cloud.verified.items()}
    owner("POST", "/me/pair", 403)

    # Another phone: the old one works until the new one is confirmed.
    owner("POST", "/me/verify", json={"code": backup[2]})
    new = owner("POST", "/me/2fa/start", json={"password": PASSWORD})["secret"]
    login(home, code=backup[3])
    assert cloud.db.one("SELECT totp_secret FROM users")["totp_secret"] == secret
    owner("POST", "/me/2fa/confirm", json={"code": pyotp.TOTP(new).now()})
    assert cloud.db.one("SELECT totp_secret FROM users")["totp_secret"] == new
    login(home, 401, code=backup[4])
    owner("POST", "/me/2fa/off", json={"password": PASSWORD})
    login(home)
    for _ in range(12):
        owner("POST", "/me/pair")


def test_every_route_needs_a_login(home, owner):
    open_routes = {"/api/info", "/api/setup", "/api/login", "/api/join", "/api/signup", "/api/pair", "/", "/s/{token}", "/web/{name}"}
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
    for method, path in [("GET", "/admin/signups"), ("DELETE", "/admin/signups"), ("POST", "/admin/signups/x/approve"), ("DELETE", "/admin/signups/x")]:
        bob(method, path, 403)
    bob("PUT", "/admin/signups", 403, json={"mode": "open"})
    assert bob.me["waiting"] == 0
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


def sign_up(client, username="carol", password=PASSWORD, **more):
    return client.post("/api/signup", json={"username": username, "password": password, "display_name": "Carol", **more})


def test_new_accounts_wait_for_the_owner(home, owner, cloud):
    before = owner("GET", "/revision")
    made = sign_up(home)
    assert made.json() == {"waiting": True} and "set-cookie" not in made.headers
    assert login(home, 403, username="carol")["code"] == "waiting"
    assert login(home, 401, username="carol", password="wrong wrong wrong")["code"] == "wrong_login"
    assert "Carol" not in str(owner("GET", "/admin/users")) and "$argon2" not in str(owner("GET", "/admin/signups"))
    assert sign_up(home, "CAROL").status_code == 409 and sign_up(home, "ada").status_code == 409
    assert owner.me["waiting"] == 1 and owner("GET", "/revision") != before
    asked = owner("GET", "/admin/signups")["waiting"][0]
    owner("POST", f"/admin/signups/{asked['id']}/approve")
    owner("POST", f"/admin/signups/{asked['id']}/approve", 404)
    carol = Api(home, login(home, 200, username="carol")["token"])
    assert carol.me["role"] == "member" and carol.me["quota"] == 30 * 10**9 and owner.me["waiting"] == 0

    sign_up(home, "dave")
    owner("DELETE", f"/admin/signups/{owner('GET', '/admin/signups')['waiting'][0]['id']}")
    login(home, 401, username="dave")


def test_a_waiting_name_does_not_block_an_invite(home, owner, join):
    sign_up(home, "erin", "some other password")
    join("erin")
    login(home, 200, username="erin")
    login(home, 401, username="erin", password="some other password")
    asked = owner("GET", "/admin/signups")["waiting"][0]
    owner("POST", f"/admin/signups/{asked['id']}/approve", 409)
    assert owner.me["waiting"] == 1  # still there to decline
    owner("DELETE", "/admin/signups")
    assert owner.me["waiting"] == 0


def test_owner_can_open_or_close_sign_up(home, owner):
    owner("PUT", "/admin/signups", 400, json={"mode": "everyone"})
    owner("PUT", "/admin/signups", json={"mode": "open", "quota": 5000})
    assert home.get("/api/info").json()["signup"] == "open"
    carol = Api(home, sign_up(home, role="owner", quota=None).json()["token"])
    assert carol.me["quota"] == 5000 and carol.me["role"] == "member"
    owner("PUT", "/admin/signups", json={"mode": "off"})
    assert home.get("/api/info").json()["signup"] == "off" and sign_up(home, "dave").status_code == 403


def test_sign_up_is_limited(home, cloud, owner):
    from strontium.server.routes_accounts import MAX_WAITING

    assert sign_up(home, "x y").status_code == 400 and sign_up(home, password="short").status_code == 400
    codes = [sign_up(home, f"bot{i}").status_code for i in range(9)]
    assert codes == [200] * 8 + [429]
    with cloud.db.tx() as c:
        for i in range(MAX_WAITING):
            c.execute("INSERT INTO signups VALUES (?,?,'','',0,0)", (f"i{i}", f"n{i}"))
    cloud.throttle.clear("signup 192.168.1.5")
    assert sign_up(home, "late").json()["code"] == "full"


def test_sign_up_before_setup_and_from_outside(home, outside, cloud):
    assert sign_up(home).status_code == 403  # the first account is always the owner's, made with the setup code
    body = {"username": "ada", "password": PASSWORD, "setup_code": cloud.setup_code}
    owner = Api(home, home.post("/api/setup", json=body).json()["token"])
    for access, two_factor, works in [("devices", False, False), ("anyone", True, False), ("anyone", False, True)]:
        set_access(cloud, access)
        cloud.db.set_setting("outside_needs_2fa", two_factor)
        assert (outside.get("/api/info").json()["signup"] != "off") == works
        assert sign_up(outside).status_code == (200 if works else 403)
    assert owner("GET", "/admin/signups")["waiting"][0]["outside"]


@pytest.mark.parametrize("password", ["short", "aaaaaaaaaaaa", "1234567890", "carol12345"])
def test_weak_passwords(home, owner, password):
    code = owner("POST", "/admin/invites", json={})["code"]
    body = {"invite": code, "username": "carol", "password": password}
    assert home.post("/api/join", json=body).status_code == 400


def test_secrets_are_not_stored_in_clear(cloud, owner):
    dump = "\n".join(cloud.db.conn.iterdump())
    assert PASSWORD not in dump and owner.token not in dump


def test_a_tunnel_that_was_left_on_is_turned_off(cloud, monkeypatch):
    """The program was stopped by force, and the Funnel was turned off or changed since."""
    ran = []
    monkeypatch.setattr(cloud.funnel, "_quick", lambda command, timeout=20: (ran.append(command), (0, ""))[1])
    cloud.db.set_setting("funnel_undo", ["tailscale", "funnel", "off"])
    cloud.funnel.start()
    cloud.funnel._starting.join(5)
    assert ran == [["tailscale", "funnel", "off"]] and cloud.db.get_setting("funnel_undo") is None and cloud.funnel.state == "off"
