"""Signing in with Google and Microsoft, against a stand-in for both."""

import base64
import hashlib
import json
import time
from urllib.parse import parse_qs, urlsplit

import pyotp
import pytest
from conftest import PASSWORD, Api

from strontium.server import routes_login

TENANT = "9188040d-6c67-4c5b-b112-36a304b66dad"


class Provider:
    """What the real token pages answer. Which person signs in is chosen by the code."""

    def __init__(self):
        self.nonces, self.challenges, self.changes = {}, {}, {}

    def approve(self, url, who="bea"):
        """Someone signs in on the provider's page. Returns the address it sends the browser to."""
        parts = urlsplit(url)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        assert parts.scheme == "https" and query["scope"] == "openid email profile", "more would bring up a warning"
        code = f"{who}-{len(self.nonces)}"
        self.nonces[code], self.challenges[code] = query["nonce"], query["code_challenge"]
        return f"{urlsplit(query['redirect_uri']).path}?state={query['state']}&code={code}"

    def __call__(self, provider, saved, *, code, redirect_uri, code_verifier):
        if saved["secret"] != "right":
            return {"error": "invalid_client"}
        if code not in self.nonces:
            return {"error": "invalid_grant"}
        assert base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode()).digest()).decode().rstrip("=") == self.challenges[code]
        who = code.split("-")[0]
        claims = {"aud": saved["id"], "nonce": self.nonces.pop(code), "exp": time.time() + 600, "email": f"{who}@example.com", "name": who.title(), "sub": who}
        if provider == "google":
            claims["iss"] = "https://accounts.google.com"
        else:
            claims |= {"iss": f"https://login.microsoftonline.com/{TENANT}/v2.0", "tid": TENANT, "oid": who}
        body = base64.urlsafe_b64encode(json.dumps({**claims, **self.changes}).encode()).decode().rstrip("=")
        return {"id_token": f"x.{body}.x"}


@pytest.fixture
def provider(monkeypatch):
    fake = Provider()
    monkeypatch.setattr(routes_login, "ask_provider", fake)
    return fake


@pytest.fixture
def ready(cloud, owner, provider):
    cloud.funnel.url, cloud.lan_url = "https://outside", "https://home"
    for name in ("google", "microsoft"):
        owner("PUT", f"/admin/providers/{name}", json={"client_id": "app-id", "secret": "right"})
    return provider


def begin(client, name="google", headers=None, **body):
    secret = "s" * 40
    start = {"return_to": "https://home/", "challenge": hashlib.sha256(secret.encode()).hexdigest(), **body}
    return client.post(f"/api/auth/{name}/start", json=start, headers=headers), secret


def sign_in(client, provider, who="bea", name="google", headers=None, code="", **body):
    started, secret = begin(client, name, headers, **body)
    assert started.status_code == 200, started.text
    back = client.get(provider.approve(started.json()["url"], who), follow_redirects=False)
    assert back.status_code == 303, back.text
    address, _, ticket = back.headers["location"].partition("#login=")
    assert address == "https://home/"
    finish = {"ticket": ticket, "secret": secret, "code": code, "device": "Test"}
    return client.post("/api/auth/finish", json=finish, headers=headers), finish


def test_buttons_are_hidden_until_they_are_set_up(cloud, home, owner, provider):
    cloud.funnel.url = "https://outside"
    assert home.get("/api/info").json()["providers"] == []
    assert begin(home)[0].status_code == 404
    assert "doesn't accept" in owner("PUT", "/admin/providers/google", 400, json={"client_id": "x", "secret": "wrong"})["message"]
    owner("PUT", "/admin/providers/google", json={"client_id": "x", "secret": "right"})
    assert home.get("/api/info").json()["providers"] == ["google"]
    shown = owner("GET", "/admin/providers")
    assert "right" not in json.dumps(shown)
    assert shown["providers"][0]["addresses"] == ["http://localhost:8765/api/auth/google/callback", "https://outside/api/auth/google/callback"]
    cloud.funnel.url = None  # neither provider accepts a home network address
    assert home.get("/api/info").json()["providers"] == []
    owner("DELETE", "/admin/providers/google")
    assert not owner("GET", "/admin/providers")["providers"][0]["on"]


@pytest.mark.parametrize("name", ["google", "microsoft"])
def test_new_people_wait_and_known_people_get_in(home, owner, ready, name):
    assert sign_in(home, ready, name=name)[0].json() == {"waiting": True}
    again, _ = sign_in(home, ready, name=name)
    assert again.status_code == 403 and again.json()["code"] == "waiting"
    waiting = owner("GET", "/admin/signups")["waiting"]
    assert [(w["display_name"], w["username"], w["provider"], w["email"]) for w in waiting] == [("Bea", "bea", name, "bea@example.com")]
    owner("POST", f"/admin/signups/{waiting[0]['id']}/approve")
    bea = Api(home, sign_in(home, ready, name=name)[0].json()["token"])
    assert bea.me["username"] == "bea" and bea.me["quota"] == 30 * 10**9
    # No password opens it, not even the mark that stands for "none".
    for password in ("", "!", "!" * 10):
        assert home.post("/api/login", json={"username": "bea", "password": password}).status_code == 401


def test_a_declined_person_can_ask_again(home, owner, ready):
    sign_in(home, ready)
    owner("DELETE", f"/admin/signups/{owner('GET', '/admin/signups')['waiting'][0]['id']}")
    assert sign_in(home, ready)[0].json() == {"waiting": True}


def test_sign_up_rules_hold(home, owner, ready):
    owner("PUT", "/admin/signups", json={"mode": "off", "quota": None})
    refused, _ = sign_in(home, ready)
    assert refused.status_code == 403 and refused.json()["code"] == "signup_off"
    invite = owner("POST", "/admin/invites", json={})["code"]
    assert "token" in sign_in(home, ready, invite=invite)[0].json()
    assert sign_in(home, ready, who="cem", invite=invite)[0].status_code == 404, "used up"
    owner("PUT", "/admin/signups", json={"mode": "open", "quota": 5})
    assert Api(home, sign_in(home, ready, who="dan")[0].json()["token"]).me["quota"] == 5


def test_a_matching_email_or_name_opens_nothing(home, owner, join, ready):
    bea = join("bea")
    bea("PATCH", "/me", json={"display_name": "bea@example.com"})
    assert sign_in(home, ready)[0].json() == {"waiting": True}
    assert owner("GET", "/admin/signups")["waiting"][0]["username"] == "bea2"


def test_connect_and_disconnect(home, owner, join, ready):
    bea, cem = join("bea"), join("cem")
    assert sign_in(home, ready, headers=bea.headers, link=True)[0].json() == {"linked": "google"}
    assert bea("GET", "/me/providers")["providers"][0]["email"] == "bea@example.com"
    assert Api(home, sign_in(home, ready)[0].json()["token"]).me["id"] == bea.me["id"]
    taken, _ = sign_in(home, ready, headers=cem.headers, link=True)
    assert taken.status_code == 409
    # Someone else's sign-in can't be connected to the account that started.
    started, secret = begin(home, headers=bea.headers, link=True)
    back = home.get(ready.approve(started.json()["url"], "eve"), follow_redirects=False).headers["location"]
    wrong = {"ticket": back.partition("login=")[2], "secret": secret}
    assert home.post("/api/auth/finish", json=wrong, headers=cem.headers).status_code == 403
    assert begin(home, link=True)[0].status_code == 401
    bea("DELETE", "/me/providers/google")
    assert sign_in(home, ready)[0].json() == {"waiting": True}


def test_accounts_without_a_password(cloud, home, owner, ready):
    owner("PUT", "/admin/signups", json={"mode": "open", "quota": None})
    bea = Api(home, sign_in(home, ready)[0].json()["token"])
    assert not bea("GET", "/me/providers")["has_password"]
    assert bea("DELETE", "/me/providers/google", 409)["code"] == "last_way"
    # A device that was paired later didn't prove anything, so it can't take over the account.
    paired = Api(home, home.post("/api/pair", json={"code": bea("POST", "/me/pair")["code"]}).json()["token"])
    assert paired("POST", "/me/password", 403, json={"new": PASSWORD})["code"] == "sign_in_again"
    assert paired("POST", "/me/2fa/start", 403, json={})["code"] == "sign_in_again"
    cloud.confirmed = {k: v - 601 for k, v in cloud.confirmed.items()}
    bea("POST", "/me/password", 403, json={"new": PASSWORD})
    bea = Api(home, sign_in(home, ready)[0].json()["token"])
    bea("POST", "/me/password", json={"new": PASSWORD})
    assert home.post("/api/login", json={"username": "bea", "password": PASSWORD}).status_code == 200
    bea("POST", "/me/password", 403, json={"new": PASSWORD + "2"})  # from now on it needs the old one
    bea("DELETE", "/me/providers/google")


def test_two_factor_still_applies(cloud, home, outside, owner, join, ready):
    cloud.db.set_setting("funnel", {"provider": "custom", "access": "anyone", "url": "https://outside", "token": ""})
    cloud.db.set_setting("outside_needs_2fa", True)
    bea = join("bea")
    sign_in(home, ready, headers=bea.headers, link=True)
    refused, _ = sign_in(outside, ready)
    assert refused.status_code == 403 and refused.json()["code"] == "need_2fa"
    secret = bea("POST", "/me/2fa/start", json={"password": PASSWORD})["secret"]
    bea("POST", "/me/2fa/confirm", json={"code": pyotp.TOTP(secret).now()})
    asked, body = sign_in(outside, ready)
    assert asked.status_code == 401 and asked.json()["code"] == "need_code"
    assert outside.post("/api/auth/finish", json={**body, "code": "000000"}).json()["code"] == "wrong_code"
    later = pyotp.TOTP(secret).at(time.time() + 30)
    assert "token" in outside.post("/api/auth/finish", json={**body, "code": later}).json()
    assert outside.post("/api/auth/finish", json={**body, "code": later}).status_code == 400, "a ticket works once"
    for _ in range(10):
        _, body = sign_in(home, ready)
        home.post("/api/auth/finish", json={**body, "code": "000000"})
    assert sign_in(home, ready)[0].status_code == 429


def test_a_sign_in_belongs_to_the_device_that_started_it(home, owner, ready):
    owner("PUT", "/admin/signups", json={"mode": "open", "quota": None})
    started, secret = begin(home)
    location = home.get(ready.approve(started.json()["url"]), follow_redirects=False).headers["location"]
    ticket = location.partition("login=")[2]
    assert home.post("/api/auth/finish", json={"ticket": ticket, "secret": "other"}).status_code == 400
    assert home.post("/api/auth/finish", json={"ticket": ticket, "secret": secret}).status_code == 400, "one try"
    for address in ("https://evil.example.com/", "https://home.evil.example.com/", "https://home@evil.example.com/", "http://192.168.1.9:8765/",
                    "http://127.0.0.1:5000/x", "http://user@127.0.0.1:5000/", "javascript:alert(1)", "//home/", ""):  # fmt: skip
        assert begin(home, return_to=address)[0].status_code == 400, address
    app, _ = begin(home, return_to="http://127.0.0.1:5000/")
    location = home.get(ready.approve(app.json()["url"]), follow_redirects=False).headers["location"]
    assert location.startswith("http://127.0.0.1:5000/?login=")


def test_answers_that_are_not_for_us(home, owner, ready):
    assert home.get("/api/auth/google/callback?state=made-up&code=x").status_code == 400
    for change in ({"aud": "other-app"}, {"nonce": "other"}, {"exp": 1}, {"iss": "https://evil.example.com"}, {"aud": ["app-id", "other"]}):
        ready.changes = change
        assert sign_in(home, ready)[0].json()["code"] == "provider", change
    ready.changes = {"tid": "x/../y"}
    assert sign_in(home, ready, name="microsoft")[0].json()["code"] == "provider"
    ready.changes = {}
    url = begin(home)[0].json()["url"]
    state = parse_qs(urlsplit(url).query)["state"][0]
    assert home.get(f"/api/auth/microsoft/callback?state={state}&code=x").status_code == 400, "another provider's answer"
    started, secret = begin(home)
    state = parse_qs(urlsplit(started.json()["url"]).query)["state"][0]
    back = home.get(f"/api/auth/google/callback?state={state}&error=access_denied", follow_redirects=False)
    said = home.post("/api/auth/finish", json={"ticket": back.headers["location"].partition("login=")[2], "secret": secret})
    assert "cancelled" in said.json()["message"]


def test_only_the_owner_sets_it_up(join, ready):
    bea = join("bea")
    bea("GET", "/admin/providers", 403)
    bea("PUT", "/admin/providers/google", 403, json={"client_id": "x", "secret": "right"})
