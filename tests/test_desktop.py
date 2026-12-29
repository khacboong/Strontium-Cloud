"""The desktop app, driven through its own buttons and fields against a real server."""

import hashlib
import os
import subprocess
import sys
import time
import traceback

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from conftest import PASSWORD, free_port  # noqa: E402
from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QMimeData, QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QDropEvent, QMouseEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QAbstractButton,
    QApplication,
    QDialog,
    QFileDialog,
    QLabel,
    QLineEdit,
    QRadioButton,
    QTreeWidget,
)

import strontium  # noqa: E402
from strontium.client.api import CloudClient  # noqa: E402
from strontium.desktop import app as desktop_app  # noqa: E402
from strontium.desktop import host as desktop_host  # noqa: E402
from strontium.desktop import theme  # noqa: E402
from strontium.desktop.config import Config  # noqa: E402
from strontium.desktop.connect import split_link  # noqa: E402
from strontium.desktop.files import natural  # noqa: E402
from strontium.desktop.preview import Editor, Player  # noqa: E402

CLIENT = {"url": "", "cert": None, "fixed": False}


def wait(check, seconds=20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        found = check()
        if found:
            return found
        time.sleep(0.005)
    raise AssertionError("it didn't happen in time")


def shown(root, kind, text=""):
    return [w for w in root.findChildren(kind) if w.isVisible() and (not text or text in (w.text(), w.toolTip()))]


def press(root, text):
    wait(lambda: shown(root, QAbstractButton, text))[0].click()


def fill(root, **values):
    """Fill in fields by their label."""
    for name, value in values.items():
        name = name.replace("_", " ").lower()
        next(e for e in shown(root, QLineEdit) if e.accessibleName().lower().replace("-", " ") == name).setText(value)


def dialog():
    return wait(lambda: [w for w in QApplication.topLevelWidgets() if isinstance(w, QDialog) and w.isVisible()])[-1]


@pytest.fixture(scope="module")
def qt():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def mistakes(monkeypatch):
    """Qt goes on after an error in a button's code, so without this a broken button wouldn't fail its test."""
    seen = []
    monkeypatch.setattr(sys, "excepthook", lambda kind, error, trace: seen.append("".join(traceback.format_exception(kind, error, trace))))
    yield seen
    assert not seen, "\n".join(seen)


@pytest.fixture
def start(qt, tmp_path, monkeypatch):
    monkeypatch.setenv("STRONTIUM_CONFIG", str(tmp_path / "settings"))
    running = []

    def make(link="", server=CLIENT):
        desktop = desktop_app.Desktop(qt, link, server=server)
        running.append(desktop)
        desktop.start()
        return desktop

    yield make
    for desktop in running:
        desktop.quitting = True
        desktop.close_window()
        desktop.close_gate()
        if desktop.host:
            desktop.host.stop()


@pytest.fixture
def window(start, server):
    """Signed in, with an empty folder of its own open."""
    root = server.get("/me")["root_id"]
    folder = server.post("/folders", parent_id=root, name=f"W{time.time_ns()}")
    Config().set(home_url=server.home_url, cert=server.cert, token=server.token)
    desktop = start()
    made = wait(lambda: desktop.window)
    made.go(folder["id"])
    wait(lambda: made.folder and made.folder["id"] == folder["id"])
    made.desktop = desktop
    return made


def names(window):
    return [n["name"] for n in window.model.nodes]


def test_links_are_understood():
    assert split_link(" https://a.example/#join=AB-CD ") == ("https://a.example/", "join", "AB-CD")
    assert split_link("192.168.1.4") == ("192.168.1.4", "", "")
    assert sorted(["b10", "b9", "A"], key=natural) == ["A", "b9", "b10"]


def server_name(gate):
    return wait(lambda: gate.findChild(QLabel, "server-name")).text()


def test_first_start_asks_for_the_server_and_checks_its_name(start, server):
    server.patch("/admin/settings", name="Bond Local Cloud")
    port = server.home_url.rsplit(":")[-1]
    desktop = start()
    gate = desktop.gate
    wait(lambda: shown(gate, QAbstractButton, "Next"))
    fill(gate, server_address=f"localhost:{free_port()}")
    press(gate, "Next")
    wait(lambda: gate.error.isVisible())
    assert "No cloud answered" in gate.error.text()
    fill(gate, server_address=f"http://localhost:{port}/")
    press(gate, "Next")
    assert server_name(gate) == "Bond Local Cloud"
    press(gate, "No, change it")
    wait(lambda: shown(gate, QAbstractButton, "Next"))
    assert Config()["home_url"] == ""  # nothing is kept without a yes
    press(gate, "Next")
    press(gate, "Yes")
    wait(lambda: shown(gate, QAbstractButton, "Sign in"))
    fill(gate, username="ada", password="not the password")
    press(gate, "Sign in")
    wait(lambda: gate.error.isVisible())
    assert "Wrong" in gate.error.text()
    fill(gate, password=PASSWORD)
    press(gate, "Sign in")
    wait(lambda: desktop.window)
    assert desktop.config["token"] and oct(desktop.config.path.stat().st_mode)[-3:] in ("600", "666")
    desktop.window.sign_out()
    wait(lambda: desktop.gate and shown(desktop.gate, QAbstractButton, "Sign in"))  # the server is remembered
    assert desktop.window is None and Config()["token"] == "" and Config()["home_url"]


def test_server_from_the_build_is_shown_first(start, server):
    server.patch("/admin/settings", name="Bond Local Cloud")
    desktop = start("", {"url": server.home_url, "cert": None, "fixed": False})
    assert server_name(desktop.gate) == "Bond Local Cloud"
    press(desktop.gate, "No, change it")
    wait(lambda: shown(desktop.gate, QAbstractButton, "Next"))
    press(desktop.gate, "Next")
    press(desktop.gate, "Yes")
    wait(lambda: shown(desktop.gate, QAbstractButton, "Sign in"))
    assert Config()["home_url"] == server.home_url


def test_change_server_later(window, monkeypatch):
    desktop, old = window.desktop, dict(window.config.values)
    window.change_wanted.emit()
    gate = wait(lambda: desktop.gate)
    press(gate, "Cancel")
    wait(lambda: desktop.window)
    assert desktop.config["token"] == old["token"]

    desktop.window.change_wanted.emit()
    gate = wait(lambda: desktop.gate)
    fill(gate, server_address=old["home_url"].replace("127.0.0.1", "localhost"))
    press(gate, "Next")
    server_name(gate)
    assert Config()["token"] == old["token"]  # still nothing changed
    press(gate, "Yes")
    wait(lambda: shown(gate, QAbstractButton, "Sign in"))
    assert "localhost" in Config()["home_url"] and Config()["token"] == ""


def test_fixed_client_never_asks_and_accepts_no_other_server(start, server):
    code = server.post("/admin/invites")["code"]
    fixed = {"url": server.home_url, "cert": server.cert, "fixed": True}
    Config().set(home_url="https://other.example", token="for the other one")
    desktop = start(f"https://evil.example/#join={code}", fixed)
    wait(lambda: shown(desktop.gate, QAbstractButton, "Create account"))
    assert Config()["home_url"] == server.home_url and Config()["token"] == ""
    press(desktop.gate, "I already have an account")
    wait(lambda: shown(desktop.gate, QAbstractButton, "Sign in"))
    assert not shown(desktop.gate, QAbstractButton, "Change server")

    from strontium.server.tls import ensure_certificate

    other = ensure_certificate(desktop.config.path.parent)[0].read_text()
    desktop = start("", {**fixed, "cert": other})
    wait(lambda: shown(desktop.gate, QAbstractButton, "Try again"))
    assert "isn't the server" in " ".join(w.text() for w in shown(desktop.gate, QLabel))
    assert not shown(desktop.gate, QAbstractButton, "Change server")


def test_invite_link_and_pairing_link(start, server):
    code = server.post("/admin/invites")["code"]
    desktop = start(f"{server.home_url}/#join={code}")
    press(desktop.gate, "Yes")
    wait(lambda: shown(desktop.gate, QAbstractButton, "Create account"))
    name = f"eve{time.time_ns() % 10**9}"
    fill(desktop.gate, your_name="Eve", username=name, password=PASSWORD, invite_code_or_link=f"https://x.example/#join={code}")
    press(desktop.gate, "Create account")
    wait(lambda: desktop.window)
    assert desktop.window.me["username"] == name

    code = server.post("/me/pair")["path"]
    Config().set(sync_on=True, sync_folder="/somewhere")  # Eve's, so it must not become Ada's
    other = start(server.home_url + code)
    press(other.gate, "Yes")
    wait(lambda: other.window)
    assert other.window.me["username"] == "ada" and not Config()["sync_on"]


def test_create_an_account_and_approve_it(start, server, request):
    desktop = start(server.home_url)
    press(desktop.gate, "Yes")
    wait(lambda: shown(desktop.gate, QAbstractButton, "Create an account"))
    press(desktop.gate, "Create an account")
    wait(lambda: shown(desktop.gate, QAbstractButton, "Create account"))
    name = f"new{time.time_ns() % 10**9}"
    fill(desktop.gate, your_name="Newcomer", username=name, password=PASSWORD)
    press(desktop.gate, "Create account")
    wait(lambda: "Once the owner has approved it" in " ".join(w.text() for w in shown(desktop.gate, QLabel)))
    fill(desktop.gate, username=name, password=PASSWORD)
    press(desktop.gate, "Sign in")
    wait(lambda: "hasn't approved" in desktop.gate.error.text())

    window = request.getfixturevalue("window")
    wait(lambda: window.pages["settings"].count == 1)
    window.open_settings("people")
    wait(lambda: shown(window.settings, QAbstractButton, "Approve"))[0].click()
    wait(lambda: window.pages["settings"].count == 0 and not shown(window.settings, QAbstractButton, "Approve"))
    press(desktop.gate, "Sign in")
    wait(lambda: desktop.window)
    assert desktop.window.me["username"] == name


def test_google_sign_in_comes_back_to_the_app(start, server, request, monkeypatch):
    """Everything but Google itself: its page is a redirect here, and its answer is made up."""
    import httpx
    from PySide6.QtGui import QDesktopServices

    from strontium.desktop import browser_login

    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    window = request.getfixturevalue("window")
    window.open_settings("providers")
    wait(lambda: shown(window.settings, QAbstractButton, "Check and turn on"))
    press(window.settings, "Check and turn on")
    wait(lambda: "Paste both" in window.settings.error.text())

    class Client:
        """Stands in for the server's start page."""

        def post(self, path, **body):
            assert path == "/auth/google/start" and body["return_to"].startswith("http://127.0.0.1:")
            self.body = body
            return {"url": "https://accounts.example.com/"}

    client, got = Client(), []
    browser_login.BrowserLogin(window, client, "google", got.append, got.append)
    wait(lambda: opened == ["https://accounts.example.com/"])
    back = client.body["return_to"]
    assert httpx.get(back + "favicon.ico", trust_env=False).status_code == 404 and not got
    assert "go back" in httpx.get(back + "?login=ticket", trust_env=False).text.lower()
    wait(lambda: got)
    assert got[0]["ticket"] == "ticket" and hashlib.sha256(got[0]["secret"].encode()).hexdigest() == client.body["challenge"]
    stopped = browser_login.BrowserLogin(window, client, "google", got.append, got.append)
    stopped.cancel.set()
    wait(lambda: len(got) == 2)


def test_a_normal_start_shows_only_the_cloud(start, server, monkeypatch):
    from strontium.desktop.connect import Gate

    seen = []
    monkeypatch.setattr(Gate, "showEvent", lambda self, event: seen.append(self))
    Config().set(home_url=server.home_url, cert=server.cert, token=server.token)
    desktop = start()
    wait(lambda: desktop.window and desktop.window.isVisible())
    assert not seen and desktop.gate is None and desktop.up_to_date, "it looked for updates without a window"
    # Without an answer, the window comes and says so.
    Config().set(home_url=f"https://localhost:{free_port()}")
    other = start()
    wait(lambda: shown(other.gate, QAbstractButton, "Try again"))
    # If it takes long, it says what it is waiting for.
    gate = Gate("client")
    waited = []
    gate.wanted.connect(lambda: waited.append(1))
    gate.patience.setInterval(50)
    gate.waiting("Opening your cloud")
    assert not waited
    wait(lambda: waited)


def test_two_factor_sign_in(start, server):
    import pyotp

    code = server.post("/admin/invites")["code"]
    name = f"two{time.time_ns() % 10**9}"
    person = CloudClient(server.home_url, server.cert)
    person.token = person.post("/join", invite=code, username=name, password=PASSWORD)["token"]
    secret = person.post("/me/2fa/start", password=PASSWORD)["secret"]
    recovery = person.post("/me/2fa/confirm", code=pyotp.TOTP(secret).now())["recovery_codes"]
    desktop = start(server.home_url)
    press(desktop.gate, "Yes")
    wait(lambda: shown(desktop.gate, QAbstractButton, "Sign in"))
    assert len(shown(desktop.gate, QLineEdit)) == 2
    fill(desktop.gate, username=name, password=PASSWORD)
    press(desktop.gate, "Sign in")
    wait(lambda: len(shown(desktop.gate, QLineEdit)) == 3)
    fill(desktop.gate, two_factor_code=recovery[0])
    press(desktop.gate, "Sign in")
    wait(lambda: desktop.window)


def test_codes_by_email(start, server, mailbox, request):
    window = request.getfixturevalue("window")
    window.open_settings("mail")
    wait(lambda: shown(window.settings, QAbstractButton, "Test and turn on"))
    account = mailbox.account
    fill(window.settings, **{"mail_server_(smtp)": account["host"]}, port=str(account["port"]), username=account["username"], password="wrong")
    press(window.settings, "Test and turn on")
    wait(lambda: "doesn't accept this username" in window.settings.error.text())
    fill(window.settings, password=account["password"])
    press(window.settings, "Test and turn on")
    wait(lambda: shown(window.settings, QAbstractButton, "Test and save"))

    code = server.post("/admin/invites")["code"]
    name = f"mail{time.time_ns() % 10**9}"
    person = CloudClient(server.home_url, server.cert)
    person.token = person.post("/join", invite=code, username=name, password=PASSWORD)["token"]
    Config().set(token=person.token)
    desktop = start()
    theirs = wait(lambda: desktop.window)
    theirs.open_settings("security")
    press(theirs.settings, "Use email")
    box = dialog()
    fill(box, your_email_address="bea@example.com", your_password_here=PASSWORD)
    press(box, "Send code")
    wait(lambda: shown(box, QAbstractButton, "Turn on"))
    fill(box, code_from_the_email="nonsense")
    press(box, "Turn on")
    wait(lambda: "wrong" in box.error.text())
    fill(box, code_from_the_email=mailbox.code("bea@example.com"))
    press(box, "Turn on")
    press(box, "Done")
    wait(lambda: any("emailed to bea@example.com" in w.text() for w in shown(theirs.settings, QLabel)))

    # From now on, a change to the account needs a code too.
    fill(theirs.settings, current_password=PASSWORD, new_password=PASSWORD + "2")
    press(theirs.settings, "Change password")
    box = dialog()
    wait(lambda: any("b•••@example.com" in w.text() for w in shown(box, QLabel)))
    fill(box, two_factor_code="nonsense")
    press(box, "Continue")
    wait(lambda: "wrong" in box.error.text())
    fill(box, two_factor_code=mailbox.code("bea@example.com"))
    press(box, "Continue")
    wait(lambda: any("Password changed" in w.text() for w in shown(theirs.settings, QLabel)))
    theirs.client.post("/me/password", old=PASSWORD + "2", new=PASSWORD)

    Config().set(token="")
    desktop = start(server.home_url)
    press(desktop.gate, "Yes")
    wait(lambda: shown(desktop.gate, QAbstractButton, "Sign in"))
    fill(desktop.gate, username=name, password=PASSWORD)
    press(desktop.gate, "Sign in")
    wait(lambda: any("b•••@example.com" in w.text() for w in shown(desktop.gate, QLabel)))
    press(desktop.gate, "Send a new code")
    wait(lambda: any("just sent" in w.text() for w in shown(desktop.gate, QLabel)))
    wait(lambda: desktop.gate.submit.isEnabled())
    fill(desktop.gate, two_factor_code=mailbox.code("bea@example.com"))
    press(desktop.gate, "Sign in")
    wait(lambda: desktop.window)


def test_folder_goes_up_and_comes_back(window, tmp_path):
    album = tmp_path / "Album"
    (album / "2024" / "empty").mkdir(parents=True)
    for i in range(30):
        (album / "2024" / f"p{i}.bin").write_bytes(os.urandom(3000))
    big = tmp_path / "big.bin"
    big.write_bytes(os.urandom(20_000_000))
    window.dropped([], [album, big], {})
    sent = list(window.transfers.items)
    wait(lambda: len(names(window)) == 2)
    assert names(window) == ["Album", "big.bin"]
    assert [t.state for t in sent] == ["done", "done"]
    assert len(window.client.get(f"/nodes/{window.model.nodes[0]['id']}/tree")) >= 32

    target = tmp_path / "back.bin"
    window.transfers.download([window.model.nodes[1]], target)
    wait(lambda: not window.transfers.busy)
    assert target.read_bytes() == big.read_bytes()


def test_download_can_pause_resume_stop_and_try_again(window, tmp_path):
    source = tmp_path / "film.bin"
    source.write_bytes(os.urandom(150_000_000))
    window.upload([source], window.folder["id"])
    wait(lambda: names(window) == ["film.bin"], 40)
    window.transfers._close()
    target, box = tmp_path / "back.bin", window.transfers
    window.transfers.download(window.model.nodes, target)
    line, t = box.rows[0], box.items[0]
    assert line.is_open and shown(box, QAbstractButton, "Pause")
    wait(lambda: t.done)
    shown(line, QAbstractButton, "Pause")[0].click()
    wait(lambda: line.values["Status"].full == "Paused")
    time.sleep(0.2)
    done = t.done
    time.sleep(0.4)
    assert t.done == done < t.total == 150_000_000 and window.transfers.busy
    wait(lambda: line.values["Downloaded"].full.endswith(f"of 150 MB ({done * 100 // t.total}%)"))
    assert line.values["Saves to"].full == str(target) and not target.exists()
    shown(line, QAbstractButton, "Resume")[0].click()
    shown(line, QAbstractButton, "Stop")[0].click()
    wait(lambda: box.isHidden() and not box.items)  # it goes away at once
    assert not target.exists() and not list(tmp_path.glob(".strontium*"))
    window.transfers.download(window.model.nodes, target)
    line = box.rows[0]
    wait(lambda: line.values["Status"].full == "Done and checked", 30)
    assert target.stat().st_size == 150_000_000 and shown(line, QAbstractButton, "Open its folder")
    wait(lambda: box.isHidden() and not box.items)  # it closes by itself

    window.transfers.download([{**window.model.nodes[0], "id": "gone"}], target)
    wait(lambda: box.items[0].state == "error")
    end = time.monotonic() + 4
    wait(lambda: time.monotonic() > end)
    assert box.isVisible() and box.items, "an error stays until someone has seen it"


def test_the_place_of_a_running_transfer_can_change(window, tmp_path, monkeypatch):
    client, box, folder = window.client, window.transfers, window.folder
    other = client.post("/folders", parent_id=folder["id"], name="Other")
    source = tmp_path / "film.bin"
    source.write_bytes(os.urandom(60_000_000))
    album = tmp_path / "Album"
    album.mkdir()
    (album / "a.txt").write_text("a")

    window.upload([source, album], folder["id"])
    sent = list(box.items)
    for t in box.items:
        t.pause(True)
    line = box.rows[0]
    line.open_details(True)
    wait(lambda: line.values["Goes to"].full.endswith(folder["name"]))
    press(line, "Change")
    pick = dialog()
    tree = pick.findChild(QTreeWidget)
    top = tree.topLevelItem(0)
    top.setExpanded(True)
    mine = wait(lambda: [top.child(i) for i in range(top.childCount()) if top.child(i).text(0) == folder["name"]])[0]
    mine.setExpanded(True)
    tree.setCurrentItem(wait(lambda: mine.childCount() and mine.child(0)))
    press(pick, "Use this folder")
    wait(lambda: line.values["Goes to"].full.endswith(f"{folder['name']} / Other"))
    assert box.items[1].change_target(other["id"])
    for t in box.items:
        t.pause(False)
    wait(lambda: not box.busy, 40)
    assert [t.state for t in sent] == ["done", "done"] and not sent[0].change_target(folder["id"])
    assert [n["name"] for n in client.get(f"/nodes/{folder['id']}/children")] == ["Other"]
    found = {n["name"]: n for n in client.get(f"/nodes/{other['id']}/children")}
    assert set(found) == {"Album", "film.bin"}

    box._close()
    (tmp_path / "New").mkdir()
    target, moved = tmp_path / "back.bin", tmp_path / "New" / "again.bin"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(moved), ""))
    box.download([found["film.bin"]], target)
    line, t = box.rows[0], box.items[0]
    wait(lambda: t.done)
    press(line, "Pause")
    assert len(list((tmp_path / "settings" / "unfinished").iterdir())) == 1
    assert not list(tmp_path.glob("*back*")) and not list(tmp_path.glob(".strontium*"))
    press(line, "Change")
    assert line.values["Saves to"].full == str(moved)
    press(line, "Resume")
    wait(lambda: not box.busy, 30)
    assert moved.read_bytes() == source.read_bytes() and not target.exists()
    assert not list((tmp_path / "settings" / "unfinished").iterdir())


def test_each_transfer_leaves_the_panel_by_itself(window, tmp_path):
    files = [tmp_path / name for name in ("stopped.bin", "done.bin", "paused.bin")]
    for file in files:
        file.write_bytes(os.urandom(30_000_000))
    box = window.transfers
    window.upload(files, window.folder["id"])
    stopped, done, paused = box.items
    paused.pause(True)
    stopped.stop()
    wait(lambda: box.items == [paused] and done.state == "done" and box.isVisible() and "1 left" in box.title.text())
    box.download([{"id": "gone", "kind": "file", "name": "x", "sha256": "0"}], tmp_path / "x")
    paused.stop()
    wait(lambda: len(box.items) == 1 and box.title.text() == "Not everything worked")  # what failed stays


def test_a_finished_download_is_kept_when_its_disk_is_gone(window, tmp_path, monkeypatch):
    source = tmp_path / "a.bin"
    source.write_bytes(os.urandom(300_000))
    node = window.client.upload(source, parent_id=window.folder["id"])
    box, waiting = window.transfers, tmp_path / "settings" / "unfinished"
    box.download([node], tmp_path / "Unplugged" / "a.bin")
    line = box.rows[0]
    wait(lambda: "may be unplugged" in line.text.text() and line.text.isVisible())
    assert len(list(waiting.iterdir())) == 1
    monkeypatch.setattr(window.client, "fetch", None)  # the second try must not download again
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(tmp_path / "b.bin"), ""))
    press(line, "Change")
    wait(lambda: not box.items)
    assert (tmp_path / "b.bin").read_bytes() == source.read_bytes() and not list(waiting.iterdir())


def drag(view, start, end, keys=Qt.KeyboardModifier.NoModifier):
    port = view.viewport()
    QTest.mousePress(port, Qt.MouseButton.LeftButton, keys, start)
    for step in range(1, 6):
        at = start + (end - start) * step / 5
        event = QMouseEvent(QEvent.Type.MouseMove, QPointF(at), port.mapToGlobal(QPointF(at)), Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, keys)
        QApplication.sendEvent(port, event)
    QTest.mouseRelease(port, Qt.MouseButton.LeftButton, keys, end)


@pytest.mark.parametrize("grid", [False, True])
def test_box_selects_several(window, grid):
    for n in range(6):
        window.client.post("/files", parent_id=window.folder["id"], name=f"{n}.txt")
    window.refresh()
    wait(lambda: len(names(window)) == 6)
    window._look(grid)
    view = wait(lambda: window.grid if grid and window.grid.isVisible() else window.list if window.list.isVisible() else None)
    QCoreApplication.processEvents()
    area = lambda n: view.visualRect(window.model.index(n, 0))  # noqa: E731
    chosen = lambda: sorted(n["name"] for n in window.selection())  # noqa: E731
    if grid:
        drag(view, QPoint(view.viewport().width() - 2, area(5).bottom() + 40), area(0).center())
        assert len(chosen()) == 6
        return
    empty = lambda n: QPoint(area(n).right() - 40, area(n).center().y())  # noqa: E731
    drag(view, empty(1), empty(3))
    assert chosen() == ["1.txt", "2.txt", "3.txt"] and not view.box.isVisible()
    drag(view, empty(5), empty(5) + QPoint(-30, 5), Qt.KeyboardModifier.ControlModifier)
    assert chosen() == ["1.txt", "2.txt", "3.txt", "5.txt"]
    QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, empty(0))
    assert chosen() == ["0.txt"]
    QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier, empty(2))
    assert chosen() == ["0.txt", "1.txt", "2.txt"]

    started = []
    view.startDrag = lambda actions: started.append(chosen())  # moving files still works, with all that are selected
    drag(view, area(1).topLeft() + QPoint(40, 20), empty(4))
    assert started and started[0] == ["0.txt", "1.txt", "2.txt"]


def test_cancelled_upload_leaves_nothing(window, tmp_path):
    big = tmp_path / "big.bin"
    big.write_bytes(os.urandom(60_000_000))
    window.upload([big], window.folder["id"])
    sent = window.transfers.items[0]
    window.transfers.stop_all()
    wait(lambda: not window.transfers.items and window.transfers.isHidden())
    assert sent.stopped
    assert window.client.get(f"/nodes/{window.folder['id']}/children") == []


def test_new_rename_drag_trash_and_undo(window):
    window._new_menu()
    menu = wait(lambda: QApplication.activePopupWidget())
    next(a for a in menu.actions() if a.text() == "New folder").trigger()
    menu.close()
    box = dialog()
    fill(box, name="Letters")
    press(box, "Create")
    wait(lambda: names(window) == ["Letters"])
    letters = window.model.nodes[0]
    note = window.client.post("/files", parent_id=window.folder["id"], name="note.md")
    window.refresh()
    wait(lambda: len(names(window)) == 2)

    index = window.model.index(1, 0)
    assert window.model.flags(index) & Qt.ItemFlag.ItemIsDragEnabled
    data: QMimeData = window.model.mimeData([index])
    place = window.list.visualRect(window.model.index(0, 0)).center()
    drop = QDropEvent(QPointF(place), Qt.DropAction.MoveAction, data, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    window.list.dropEvent(drop)
    wait(lambda: names(window) == ["Letters"])
    assert [n["id"] for n in window.client.get(f"/nodes/{letters['id']}/children")] == [note["id"]]

    window.list.setCurrentIndex(window.model.index(0, 0))
    press(window, "Move to trash")
    wait(lambda: names(window) == [])
    press(window.toast_box, "Undo")
    wait(lambda: names(window) == ["Letters"])


def test_live_editing_with_someone_else(window):
    note = window.client.post("/files", parent_id=window.folder["id"], name="plan.md")
    one, two = Editor(window.client, note), Editor(window.client, note)
    try:
        wait(lambda: one.live.text is not None and two.live.text is not None and not one.area.isReadOnly())
        one.area.insertPlainText("Hello 🎉\nworld")
        wait(lambda: two.area.toPlainText() == "Hello 🎉\nworld")
        cursor = two.area.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        cursor.insertText("!")
        one.area.insertPlainText("?")  # at the same time
        both = ("Hello 🎉\nworld?!", "Hello 🎉\nworld!?")  # either order is fine, as long as they agree
        wait(lambda: one.area.toPlainText() == two.area.toPlainText() and one.area.toPlainText() in both)
        final = one.area.toPlainText()
    finally:
        one.close_media()
        two.close_media()
    wait(lambda: window.client.bytes(f"/nodes/{note['id']}/content").decode() == final)


def test_settings_pages_and_colors(window):
    window.pages["settings"].click()
    for name, pane in window.settings.panes.items():
        window.section_buttons[name].click()
        wait(lambda pane=pane: pane.column.count() > 2 and pane.isVisible())
        assert not window.settings.error.isVisible(), name
    assert {"profile", "appearance", "storage", "address"} <= set(window.settings.panes)
    window.open_settings("info")
    wait(lambda: any(f"version {strontium.__version__}" in e.text() for e in shown(window.settings, QLabel)))
    assert any("MIT license" in e.text() for e in shown(window.settings, QLabel))
    window.open_settings("profile")
    wait(lambda: any(e.accessibleName() == "Name" for e in shown(window.settings, QLineEdit)))
    fill(window.settings, name="Ada L")
    press(window.settings, "Save name")
    wait(lambda: window.client.get("/me")["display_name"] == "Ada L")
    window.open_settings("appearance")
    desktop = window.desktop
    press(window.settings, "Dark")
    wait(lambda: desktop.window is not window)
    assert desktop.window.view == "settings:appearance" and Config()["theme"] == "dark"
    press(desktop.window.settings, "Violet")
    wait(lambda: Config()["color"] == "violet")
    desktop.window.pages["folder"].click()
    wait(lambda: desktop.window.nodes and desktop.window.files.isVisible())


def test_funnel_page_applies_and_shows_errors(window):
    window.open_settings("funnel")
    page = window.settings
    wait(lambda: shown(page, QRadioButton))
    choose = lambda name: wait(lambda: [b for b in shown(page, QRadioButton) if b.accessibleName() == name])[0].click()  # noqa: E731
    choose("My devices")
    choose("My own tunnel or proxy")
    press(page, "Apply")
    wait(lambda: page.error.isVisible() and page.error.text())
    fill(page, public_address="https://cloud.example.com")
    press(page, "Apply")
    wait(lambda: window.client.get("/admin/funnel")["custom_url"] == "https://cloud.example.com")
    wait(lambda: not page.error.isVisible())
    choose("Home network only")
    press(page, "Apply")
    wait(lambda: window.client.get("/admin/funnel")["access"] == "home")


FAKE_NGROK = """#!/bin/sh
sleep 1
echo '{"addr":"http://localhost:8766","lvl":"info","msg":"started tunnel","name":"command_line","obj":"tunnels","url":"https://ada.ngrok-free.app"}'
exec sleep 60
"""


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in for ngrok is a shell script")
def test_invite_links_follow_the_tunnel(window, server, tools):
    """The app is open the whole time, so it must not go on with the address from when it started."""
    invite = server.post("/admin/invites", note="Bea")
    page = window.settings
    texts = lambda kind: " ".join(w.text() for w in page.findChildren(kind) if w.isVisible())  # noqa: E731
    try:
        window.open_settings("invites")
        wait(lambda: f"{server.home_url}/#join={invite['code']}" in texts(QLineEdit))
        assert "only work on your home network" in texts(QLabel)

        fake = tools / "ngrok"
        fake.write_text(FAKE_NGROK)
        fake.chmod(0o755)
        server.put("/admin/funnel", provider="ngrok", access="anyone")
        window.open_settings("invites")
        wait(lambda: "still starting" in texts(QLabel))
        assert "#join=" not in texts(QLineEdit), "a home address would be sent to someone outside"
        wait(lambda: server.get("/me")["funnel_state"] == "on")
        window.open_settings("invites")
        wait(lambda: f"https://ada.ngrok-free.app/#join={invite['code']}" in texts(QLineEdit))
        assert "home network" not in texts(QLabel)

        server.put("/admin/funnel", provider="custom", access="anyone", url="https://cloud.example.com")
        wait(lambda: server.get("/me")["funnel_state"] == "on")
        window.open_settings("invites")
        wait(lambda: f"https://cloud.example.com/#join={invite['code']}" in texts(QLineEdit))
    finally:
        server.put("/admin/funnel", provider="custom", access="home")
        server.delete(f"/admin/invites/{invite['id']}")


def test_a_mistake_in_the_app_is_shown(window, monkeypatch):
    monkeypatch.setattr(sys, "excepthook", window.desktop.crashed)
    window.toast("Old", "Do it", lambda: window.not_there())
    press(window, "Do it")
    wait(lambda: [x for x in shown(window, QLabel) if "mistake in the app" in x.text()])


@pytest.mark.parametrize("color", [*theme.COLORS, "#ffff00", "#000000", "#ffffff"])
def test_text_in_any_color_can_be_read(color):
    for dark, back in ((False, theme.LIGHT), (True, theme.DARK)):
        made = theme.shades(color, dark)
        assert theme._contrast(theme._parts(made["accent"]), theme._parts(back["surface"])) >= 4.5
        assert theme._contrast(theme._parts(made["accent"]), theme._parts(made["on_accent"])) >= 4.5
        assert theme._contrast(theme._parts(made["accent"]), theme._parts(made["select"])) >= 4


def test_share_dialog_makes_a_key(window):
    folder = window.client.post("/folders", parent_id=window.folder["id"], name="Recipes")
    node = window.client.get(f"/nodes/{folder['id']}")
    window.share(node)
    box = dialog()
    box.tabs.setCurrentIndex(1)
    press(box, "Create key")
    keys = wait(lambda: window.client.get(f"/nodes/{folder['id']}/sharing")["keys"])
    assert len(keys) == 1
    press(box, "Cancel key")
    wait(lambda: not window.client.get(f"/nodes/{folder['id']}/sharing")["keys"])
    box.close()


def test_sharing_by_username_and_blocking(window):
    client = window.client
    name = f"p{time.time_ns()}"
    other = CloudClient(client.home_url, client.cert)
    other.token = other.post("/join", invite=client.post("/admin/invites")["code"], username=name, password=PASSWORD, display_name="Carol")["token"]
    node = client.post("/folders", parent_id=window.folder["id"], name="Photos")
    window.share(node)
    box = dialog()
    wait(lambda: shown(box, QAbstractButton, "Share"))
    fill(box, exact_username="nobody.here")
    press(box, "Share")
    wait(lambda: box.error.isVisible())
    assert "Nobody with that username" in box.error.text()
    fill(box, exact_username=name)
    press(box, "Share")
    wait(lambda: shown(box, QLabel, "Carol"))
    assert not box.error.isVisible() and [n["name"] for n in other.get("/shared")] == ["Photos"]
    box.close()

    window.open_settings("sharing")
    page = window.settings
    wait(lambda: shown(page, QAbstractButton, "Block"))
    trust, block = (e for e in shown(page, QLineEdit) if e.accessibleName() == "Exact username")
    block.setText(name)
    press(page, "Block")
    wait(lambda: shown(page, QAbstractButton, "Unblock"))
    assert other.get("/shared") == []
    press(page, "Unblock")
    wait(lambda: other.get("/shared"))

    theirs = other.post("/folders", parent_id=other.get("/me")["root_id"], name="From Carol")
    other.post(f"/nodes/{theirs['id']}/shares", role="viewer", username="ada")
    window.go("shared")
    wait(lambda: "From Carol" in names(window))
    window.block(next(n for n in window.model.nodes if n["name"] == "From Carol"))
    press(dialog(), "Block")
    wait(lambda: "From Carol" not in names(window))
    assert [c["name"] for c in client.get("/me/sharing")["blocked"]] == ["Carol"]


def test_sync_from_the_app(window, tmp_path):
    here = tmp_path / "Synced"
    here.mkdir()
    name = f"from-pc-{time.time_ns()}.txt"
    (here / name).write_text("hi")
    window.config.set(sync_folder=str(here), sync_on=True)
    window.start_sync()
    root = window.me["root_id"]
    wait(lambda: name in [n["name"] for n in window.client.get(f"/nodes/{root}/children")])
    wait(lambda: window.sync_state[0] == "ok")
    assert (here / window.folder["name"]).is_dir()
    window.config.set(sync_on=False)
    window.start_sync()
    assert window.sync_state[0] == "off"


def test_closing_a_dead_session_asks_to_sign_in(window):
    desktop = window.desktop
    window.client.token = "nonsense"
    window.refresh()
    wait(lambda: desktop.gate)
    assert desktop.window is None


def test_host_a_cloud_from_the_app(start, tmp_path, monkeypatch):
    monkeypatch.setenv("STRONTIUM_HOME", str(tmp_path / "home"))
    port = free_port()
    monkeypatch.setattr(desktop_host, "PORT", port)
    monkeypatch.setattr(desktop_host, "ADDRESS", f"https://localhost:{port}")
    Config().set(home_url="https://other.example", token="for the other one")
    desktop = start(server=None)
    wait(lambda: shown(desktop.gate, QAbstractButton, "Create owner account"), 30)
    (tmp_path / "Disk").mkdir()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(tmp_path / "Disk"))
    press(desktop.gate, "Choose another folder")
    press(dialog(), "Move")
    wait(lambda: shown(desktop.gate, QLabel, str(tmp_path / "Disk")))
    wait(lambda: desktop.gate.submit.isEnabled())
    fill(desktop.gate, name_of_your_server="Bond Local Cloud", your_name="Ada", username="ada", password=PASSWORD)
    press(desktop.gate, "Create owner account")
    wait(lambda: desktop.window)
    assert desktop.window.me["role"] == "owner" and desktop.window.me["cloud_name"] == "Bond Local Cloud"
    (tmp_path / "Second").mkdir()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(tmp_path / "Second"))
    desktop.window.open_settings("storage")
    press(desktop.window, "Choose a folder")
    press(dialog(), "Move")
    wait(lambda: shown(desktop.window, QLabel, "Everything was moved and checked."), 30)
    assert shown(desktop.window, QLabel, str(tmp_path / "Second"))
    buttons = lambda: shown(desktop.window, QAbstractButton, "Delete the old copy")  # noqa: E731
    for left in (1, 0):  # the very first folder, and the one after it
        wait(buttons)[0].click()
        press(dialog(), "Delete for good")
        wait(lambda left=left: len(buttons()) == left)
    assert not (tmp_path / "Disk").exists() and not (tmp_path / "home" / "server").exists()
    process = desktop.host.process
    desktop.close_window()
    desktop.host.stop()
    assert process.poll() == 0  # it stopped by itself, and saved everything


def test_download_goes_to_downloads_and_download_as_asks(window, tmp_path, monkeypatch):
    from strontium.desktop import window as module

    downloads, chosen = tmp_path / "Downloads", tmp_path / "Chosen"
    downloads.mkdir()
    chosen.mkdir()
    (downloads / "a.txt").write_text("mine")
    source = tmp_path / "a.txt"
    source.write_text("from the cloud")
    node = window.client.upload(source, parent_id=window.folder["id"])
    monkeypatch.setattr(module, "downloads_folder", lambda: downloads)
    window.download([node])
    window.download([node])
    wait(lambda: not window.transfers.busy)
    assert (downloads / "a.txt").read_text() == "mine"
    assert (downloads / "a (1).txt").read_text() == (downloads / "a (2).txt").read_text() == "from the cloud"

    asked = []
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (asked.append(args[2]), (str(chosen / "b.txt"), ""))[1])
    wait(lambda: names(window) == ["a.txt"])
    next(a for a in window._actions([window.model.nodes[0]]) if a and a[1] == "Download as…")[2]()
    wait(lambda: (chosen / "b.txt").exists())
    assert asked == [str(downloads / "a.txt")] and (chosen / "b.txt").read_text() == "from the cloud"


@pytest.fixture
def film(window, server, tmp_path):
    """A video of 12 seconds, open in the preview."""
    from strontium.server.videos import find_ffmpeg

    path = tmp_path / "film.mp4"
    subprocess.run([find_ffmpeg(), "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=25:duration=12", "-c:v", "libx264",
                    "-preset", "ultrafast", "-crf", "35", "-pix_fmt", "yuv420p", str(path)], check=True)  # fmt: skip
    node = server.upload(path, parent_id=window.folder["id"])
    window.go(window.folder["id"])
    wait(lambda: names(window) == ["film.mp4"])
    window.open(node)
    return wait(lambda: window.preview and isinstance(window.preview.current, Player) and window.preview.current)


def test_quality_and_speed_of_a_video(film):
    def choose(button, text):
        next(a for a in button.menu().actions() if a.text() == text).trigger()

    assert [a.text() for a in film.qualities.menu().actions()] == ["Auto", "720p", "480p", "360p", "240p"]
    assert film.qualities.text() == "Auto (720p)" and film.level is None  # the original, without converting it
    wait(lambda: film.player.position() > 500)
    choose(film.speeds, "2×")
    assert film.player.playbackRate() == 2 and film.speeds.text() == "2×"
    film._jump(6000)
    choose(film.qualities, "360p")
    wait(lambda: film.player.videoSink().videoSize().height() == 360 and film.player.position() > 6000)
    assert film.qualities.text() == "360p" and film.player.playbackRate() == 2
    choose(film.qualities, "720p")
    assert film.level is None


def test_auto_goes_down_until_the_lowest_quality(film, monkeypatch):
    wait(lambda: film.player.position() > 300)
    monkeypatch.setattr(film.player, "position", lambda: 300)  # it plays, but nothing arrives
    monkeypatch.setattr("strontium.desktop.preview.LAG", 0)
    monkeypatch.setattr("strontium.desktop.preview.LAG_AT_START", 0.1)
    seen = []
    wait(lambda: seen.append(film.level) or film.level == 240)
    assert [q for i, q in enumerate(seen) if q and q != seen[i - 1]] == [480, 360, 240]
    assert film.qualities.text() == "Auto (240p)"
    film.pick(480)
    film._check()
    assert film.level == 480  # a chosen quality stays
