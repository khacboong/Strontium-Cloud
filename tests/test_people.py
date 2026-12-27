"""Usernames stay private, and people decide who can share with them."""

import json
import time

import pytest
from starlette.websockets import WebSocketDisconnect


def item(person, name="Photos"):
    return person("POST", "/folders", json={"parent_id": person.root, "name": name})["id"]


def share(person, node, expect=200, **to):
    return person("POST", f"/nodes/{node}/shares", expect, json={"role": "viewer", **to})


def shared(person):
    return [n["name"] for n in person("GET", "/shared")]


def contact(person, kind, username, expect=200):
    return person("POST", "/me/contacts", expect, json={"kind": kind, "username": username})


def undo(person, kind):
    for c in person("GET", "/me/sharing")[kind]:
        person("DELETE", f"/me/contacts/{c['id']}")


@pytest.fixture
def carol(join):
    return join("carol")


def test_nobody_gets_other_usernames(owner, bob, carol, home):
    # A name that is nothing like the username, so that finding the username means it leaked.
    carol("PATCH", "/me", json={"display_name": "Someone"})
    node, drive = item(bob), owner("POST", "/drives", json={"name": "Team"})
    share(bob, node, username="Carol")
    group = bob("POST", "/groups", json={"name": "Friends"})["id"]
    bob("POST", f"/groups/{group}/members", json={"username": "carol"})
    for name in ("bob", "carol"):
        owner("POST", f"/drives/{drive['id']}/members", json={"username": name})
    f = carol.upload("a.txt", b"x", parent=drive["root_id"])["id"]
    carol("POST", f"/nodes/{f}/comments", json={"body": "hi"})
    bob("GET", "/people", 404)
    bob("GET", "/admin/users", 403)
    seen = [bob("GET", p) for p in (f"/nodes/{node}/sharing", "/groups", f"/drives/{drive['id']}/members", f"/nodes/{f}", f"/nodes/{f}/comments",
                                    f"/nodes/{f}/activity", f"/nodes/{f}/versions", "/recent", "/me", "/me/sharing")]  # fmt: skip
    assert "Someone" in str(seen) and "carol" not in str(seen).lower()
    assert carol("GET", "/groups") == [{"id": group, "name": "Friends", "manages": False, "member": True, "count": 1, "members": []}]


def test_the_answer_is_the_same_for_every_reason(owner, bob, carol, join):
    dave, node = join("dave"), item(bob)
    contact(carol, "blocked", "bob")
    dave("PUT", "/me/sharing", json={"trusted_only": True})
    answers = [share(bob, node, 404, username=name) for name in ("carol", "dave", "nobody", "car", "d*")]
    assert all(a == answers[0] for a in answers)
    contact(bob, "blocked", "ada")
    assert share(bob, node, 403, username="ada")["code"] == "you_blocked"
    # Neither do the lists tell whether a name exists.
    assert contact(bob, "trusted", "nobody") == contact(bob, "trusted", "carol")
    assert {c["name"] for c in bob("GET", "/me/sharing")["trusted"]} == {"nobody", "carol"}


def test_guessing_names_is_throttled(bob, carol):
    node = item(bob)
    for i in range(5):
        share(bob, node, 404, username=f"guess{i}")
        share(bob, node, 404, group=f"guess{i}")
    share(bob, node, 429, username="carol")
    share(bob, node, 429, group="Family")


def test_blocking(bob, carol):
    share(bob, item(bob, "From Bob"), username="carol")
    share(carol, item(carol, "From Carol"), username="bob")
    key = bob("POST", f"/nodes/{item(bob, 'With a key')}/keys", json={})["code"]
    later = bob("POST", f"/nodes/{item(bob, 'Later')}/keys", json={})["code"]
    carol("POST", "/keys/redeem", json={"code": key})
    assert set(shared(carol)) == {"From Bob", "With a key"} and shared(bob) == ["From Carol"]
    revision = carol("GET", "/revision")

    contact(carol, "blocked", "BOB")
    assert shared(carol) == [] == shared(bob)
    assert carol("GET", "/revision") != revision
    share(bob, item(bob, "New"), 404, username="carol")
    share(carol, item(carol, "New"), 403, username="bob")
    carol("POST", "/keys/redeem", 404, json={"code": later})
    carol("POST", "/keys/redeem", 404, json={"code": key})
    group = bob("POST", "/groups", json={"name": "Trap"})["id"]
    bob("POST", f"/groups/{group}/members", 404, json={"username": "carol"})
    # Bob isn't told. Carol sees why Bob has no access.
    assert "blocked': True" not in str(bob("GET", f"/nodes/{bob('GET', f'/nodes/{bob.root}/children')[0]['id']}/sharing"))
    mine = next(n for n in carol("GET", f"/nodes/{carol.root}/children") if n["name"] == "From Carol")
    assert carol("GET", f"/nodes/{mine['id']}/sharing")["shares"][0]["blocked"]
    contact(carol, "blocked", "carol", 400)

    undo(carol, "blocked")
    assert set(shared(carol)) == {"From Bob", "With a key"} and shared(bob) == ["From Carol"]


def test_blocking_inside_a_group(owner, bob, carol):
    group = owner("POST", "/groups", json={"name": "Family"})["id"]
    for name in ("ada", "bob", "carol"):
        owner("POST", f"/groups/{group}/members", json={"username": name})
    share(owner, item(owner, "From Ada"), group="Family")
    share(bob, item(bob, "From Bob"), group="Family")
    share(carol, item(carol, "From Carol"), group="Family")
    contact(carol, "blocked", "bob")
    assert shared(carol) == ["From Ada"] == shared(bob)
    assert set(shared(owner)) == {"From Bob", "From Carol"}


def test_blocking_whoever_shared_something(bob, carol, home):
    node = item(bob)
    share(bob, node, username="carol")
    carol("POST", "/me/contacts", 404, json={"kind": "blocked", "node_id": carol.root})
    carol("POST", "/me/contacts", json={"kind": "blocked", "node_id": node})
    assert shared(carol) == [] and [c["name"] for c in carol("GET", "/me/sharing")["blocked"]] == ["Bob"]
    contact(carol, "blocked", "bob")  # the same account, not a second entry
    assert len(carol("GET", "/me/sharing")["blocked"]) == 1
    contact(carol, "trusted", "bob")  # not both
    assert carol("GET", "/me/sharing")["blocked"] == [] and shared(carol) == ["Photos"]


def test_only_trusted_accounts(owner, bob, carol):
    group = bob("POST", "/groups", json={"name": "Family"})["id"]
    bob("POST", f"/groups/{group}/members", json={"username": "carol"})
    share(bob, item(bob, "For Carol"), username="carol")
    share(bob, item(bob, "For the group"), group="Family")
    key = bob("POST", f"/nodes/{item(bob, 'With a key')}/keys", json={})["code"]
    carol("PUT", "/me/sharing", json={"trusted_only": True})
    assert carol("GET", "/me/sharing")["trusted_only"] and shared(carol) == []
    share(bob, item(bob, "New"), 404, username="carol")
    carol("POST", "/keys/redeem", json={"code": key})  # typed in by Carol, so it's wanted
    assert shared(carol) == ["With a key"]
    contact(carol, "trusted", "bob")
    assert set(shared(carol)) == {"For Carol", "For the group", "With a key"}
    share(bob, item(bob, "Newer"), username="carol")
    undo(carol, "trusted")
    carol("PUT", "/me/sharing", json={"trusted_only": False})
    assert len(shared(carol)) == 4


def test_a_name_that_is_taken_later_is_not_trusted(owner, bob, join):
    bob("PUT", "/me/sharing", json={"trusted_only": True})
    contact(bob, "trusted", "carol")
    carol = join("carol")
    share(carol, item(carol), 404, username="bob")
    contact(bob, "trusted", "carol")
    assert len(bob("GET", "/me/sharing")["trusted"]) == 1
    share(carol, item(carol, "Now"), username="bob")
    owner("DELETE", f"/admin/users/{carol.me['id']}")
    share(join("carol"), item(owner), 404, username="bob")


def test_only_those_who_manage_a_group_change_it(owner, bob, carol):
    group = bob("POST", "/groups", json={"name": "Friends"})["id"]
    bob("POST", "/groups", 409, json={"name": "friends"})
    carol("POST", f"/groups/{group}/members", 403, json={"username": "carol"})
    bob("POST", f"/groups/{group}/members", json={"username": "carol"})
    bob("DELETE", f"/groups/{group}/members/{carol.me['id']}")
    owner("DELETE", f"/groups/{group}")
    assert bob("GET", "/groups") == []


def test_a_block_closes_an_open_document(home, bob, carol):
    node = item(bob)
    file = bob.upload("a.txt", b"hello", parent=node)["id"]
    share(bob, node, username="carol")
    with home.websocket_connect(f"wss://home/api/live/{file}", headers=carol.headers) as ws:
        assert json.loads(ws.receive_text())["t"] == "init"
        contact(bob, "blocked", "carol")
        end = time.monotonic() + 10
        with pytest.raises(WebSocketDisconnect):  # without sending anything
            while time.monotonic() < end:
                ws.receive_text()
