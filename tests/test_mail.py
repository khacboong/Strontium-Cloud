"""Two-factor codes by email, through a mail server that runs only for the tests."""

import json
import logging

import pytest
from conftest import PASSWORD

from strontium.server import mail

BEA = "bea@example.com"


@pytest.fixture
def post(cloud, owner, mailbox, monkeypatch):
    monkeypatch.setenv("SSL_CERT_FILE", mailbox.cert)
    mailbox.emails.clear()
    owner("PUT", "/admin/mail", json=mailbox.account)
    return mailbox


def login(client, expect=200, code="", username="bea"):
    response = client.post("/api/login", json={"username": username, "password": PASSWORD, "code": code})
    assert response.status_code == expect, response.text
    return response.json()


def turn_on(api, post, email=BEA):
    api("POST", "/me/2fa/start", json={"password": PASSWORD, "email": email})
    return api("POST", "/me/2fa/confirm", json={"code": post.code(email)})["recovery_codes"]


def later(monkeypatch, seconds):
    then = mail.now() + seconds
    monkeypatch.setattr(mail, "now", lambda: then)


def test_sign_in_with_a_code_from_the_email(home, owner, join, post, monkeypatch):
    bea = join("bea")
    recovery = turn_on(bea, post)
    assert bea.me["two_factor"] and bea.me["codes_to"] == BEA
    asked = login(home, 401)
    assert asked["code"] == "need_code" and asked["by"] == "email" and BEA not in json.dumps(asked)
    code = post.code(BEA)
    assert login(home, 401, "000000" if code != "000000" else "111111")["code"] == "wrong_code"
    login(home, code=f" {code[:3]} {code[3:]} ")
    assert login(home, 401, code)["code"] == "wrong_code", "a code works once"
    login(home, code=recovery[0])
    login(home, 401, recovery[0])
    login(home, 401)
    code = post.code(BEA)
    later(monkeypatch, 601)
    assert login(home, 401, code)["code"] == "wrong_code", "too old"


def test_guessing_and_flooding_are_limited(home, join, post, monkeypatch):
    bea = join("bea")
    turn_on(bea, post)
    login(home, 401)
    code, count = post.code(BEA), len(post.emails)
    assert "just sent" in login(home, 401)["message"] and len(post.emails) == count
    wrong = f"{(int(code) + 1) % 10**6:06}"
    for _ in range(5):
        login(home, 401, wrong)
    assert login(home, 401, code)["code"] == "wrong_code", "five wrong ones end it"
    for i in range(1, 13):
        later(monkeypatch, 40 if i > 1 else 0)
        said = login(home, 401)
    assert "Too many codes" in said["message"] and "backup code" in said["message"]
    assert len(post.emails) == count + 8  # ten in an hour, with the one from turning it on


def test_an_older_code_still_works_when_emails_are_slow(home, join, post, monkeypatch):
    turn_on(join("bea"), post)
    login(home, 401)
    first = post.code(BEA)
    later(monkeypatch, 40)
    login(home, 401)
    login(home, code=first)
    assert login(home, 401, post.code(BEA))["code"] == "wrong_code", "using one ends the others"


def test_a_code_proves_only_the_address_it_went_to(join, post):
    bea = join("bea")
    start = lambda email, expect=200: bea("POST", "/me/2fa/start", expect, json={"password": PASSWORD, "email": email})  # noqa: E731
    start(BEA)
    code = post.code(BEA)
    start("someone@example.com")
    bea("POST", "/me/2fa/confirm", 400, json={"code": code})
    bea("POST", "/me/2fa/start", json={"password": PASSWORD})  # an app after all
    bea("POST", "/me/2fa/confirm", 400, json={"code": post.code("someone@example.com")})
    bea("POST", "/me/2fa/start", 403, json={"password": "nope", "email": BEA})
    for bad in ("bea", "bea@example", "a@b.c\r\nBcc: x@y.z", "a@b.c, x@y.z", "<a@b.c>"):
        assert start(bad, 400)["code"] == "bad_email"
    assert not bea.me["two_factor"]


def test_other_ways_in_ask_for_it_too(cloud, home, outside, owner, join, post):
    cloud.db.set_setting("funnel", {"provider": "custom", "access": "anyone", "url": "https://outside", "token": ""})
    cloud.db.set_setting("outside_needs_2fa", True)
    bea = join("bea")
    assert login(outside, 403)["code"] == "need_2fa"
    turn_on(bea, post)
    login(outside, 401)
    login(outside, code=post.code(BEA))
    bea("POST", "/me/verify", 401)
    bea("POST", "/me/verify", json={"code": post.code(BEA)})
    bea("POST", "/me/2fa/off", json={"password": PASSWORD})
    assert not bea.me["two_factor"] and bea.me["codes_to"] is None
    login(home)


def test_changing_the_address_needs_the_old_and_the_new_one(home, join, post, monkeypatch):
    bea, new = join("bea"), "new@example.com"
    old_backup = turn_on(bea, post)
    change = {"password": PASSWORD, "email": new}
    count = len(post.emails)
    assert bea("POST", "/me/2fa/start", 403, json=change)["code"] == "verify" and len(post.emails) == count
    asked = bea("POST", "/me/verify", 401)
    assert asked["by"] == "email" and "b•••@example.com" in asked["message"]
    bea("POST", "/me/verify", json={"code": post.code(BEA)})
    bea("POST", "/me/2fa/start", json=change)
    code = post.code(new)
    login(home, 401)
    assert post.emails[-1][0] == BEA, "the old address counts until the new one is confirmed"
    assert login(home, 401, code)["code"] == "wrong_code", "a code for the setup doesn't sign in"
    bea("POST", "/me/2fa/confirm", 400, json={"code": post.code(BEA)})
    backup = bea("POST", "/me/2fa/confirm", json={"code": code})["recovery_codes"]
    assert bea.me["codes_to"] == new
    later(monkeypatch, 40)
    login(home, 401)
    login(home, code=post.code(new))
    login(home, 401, old_backup[0])
    login(home, code=backup[0])


def test_mail_that_stops_working_leaves_recovery_codes(cloud, home, owner, join, post):
    recovery = turn_on(join("bea"), post)
    assert "Bea" in owner("DELETE", "/admin/mail", 409)["message"]
    cloud.db.set_setting("mail", {**post.account, "sender": BEA, "password": "changed"})
    asked = login(home, 401)
    assert asked["code"] == "need_code" and "backup code" in asked["message"]
    login(home, code=recovery[0])
    user = next(u for u in owner("GET", "/admin/users") if u["username"] == "bea")
    owner("PATCH", f"/admin/users/{user['id']}", json={"reset_2fa": True})
    login(home)
    owner("DELETE", "/admin/mail")
    assert owner("GET", "/admin/mail") == {"on": False, "used_by": []}


def test_setup_checks_the_account_and_hides_the_password(cloud, owner, bob, mailbox, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    put = lambda expect=200, **change: owner("PUT", "/admin/mail", expect, json={**mailbox.account, **change})  # noqa: E731
    assert "safe connection" in put(400)["message"], "nobody vouches for this certificate"
    monkeypatch.setenv("SSL_CERT_FILE", mailbox.cert)
    assert "doesn't accept" in put(400, password="secret-guess")["message"]
    assert "can't be reached" in put(400, port=1)["message"]
    assert not owner("GET", "/admin/mail")["on"] and not owner.me["can_mail"]
    shown = put()
    assert shown["on"] and shown["sender"] == "cloud@example.com" and "password" not in shown
    assert mailbox.emails[-1][0] == "cloud@example.com"
    put(password="")  # keeps the saved one
    # A saved password never goes to another server.
    put(400, password="", host="127.0.0.1")
    put(400, password="", username="other@example.com")
    ours = [r.getMessage() for r in caplog.records if r.name == "strontium"]
    assert len(ours) == 3 and not any(p in line for line in ours for p in ("right pass word", "secret-guess", "cloud@example.com"))
    for method in ("GET", "PUT", "DELETE"):
        bob(method, "/admin/mail", 403, **({"json": mailbox.account} if method == "PUT" else {}))


def test_a_server_without_encryption_never_gets_the_password(owner):
    from aiosmtpd.controller import Controller
    from conftest import free_port

    seen = []

    class Plain:
        async def handle_EHLO(self, server, session, envelope, hostname, responses):
            seen.append(hostname)
            return responses

    port = free_port()
    controller = Controller(Plain(), "localhost", port, server_hostname="localhost", ready_timeout=30, authenticator=lambda *a: seen.append(a), auth_require_tls=False)
    controller.start()
    try:
        body = {"host": "localhost", "port": port, "username": "a@example.com", "password": "x"}
        assert "encrypted" in owner("PUT", "/admin/mail", 400, json=body)["message"]
    finally:
        controller.stop()
    assert seen == ["localhost"], "only a greeting, without the name of this computer"
