"""The desktop app, driven through its own buttons and fields against a real server."""

import os
import time

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from conftest import PASSWORD, free_port  # noqa: E402
from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QMimeData, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QDropEvent  # noqa: E402
from PySide6.QtWidgets import QAbstractButton, QApplication, QDialog, QLineEdit  # noqa: E402

from strontium.client.api import CloudClient  # noqa: E402
from strontium.desktop import app as desktop_app  # noqa: E402
from strontium.desktop import host as desktop_host  # noqa: E402
from strontium.desktop.config import Config  # noqa: E402
from strontium.desktop.connect import split_link  # noqa: E402
from strontium.desktop.files import natural  # noqa: E402
from strontium.desktop.preview import Editor  # noqa: E402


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


@pytest.fixture
def start(qt, tmp_path, monkeypatch):
    monkeypatch.setenv("STRONTIUM_CONFIG", str(tmp_path / "settings"))
    running = []

    def make(link=""):
        desktop = desktop_app.Desktop(qt, link)
        running.append(desktop)
        desktop.start()
        return desktop

    yield make
    for desktop in running:
        desktop.quitting = True
        desktop.close_window()
        desktop.close_gate()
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


def test_connect_with_the_browser_link_and_sign_in(start, server):
    port = server.home_url.rsplit(":")[-1]
    desktop = start()
    gate = desktop.gate
    wait(lambda: shown(gate, QLineEdit))[0].setText(f"http://localhost:{port}/")
    press(gate, "Connect")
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
    wait(lambda: desktop.gate)
    assert desktop.window is None and Config()["token"] == ""


def test_invite_link_and_pairing_link(start, server):
    code = server.post("/admin/invites")["code"]
    desktop = start(f"{server.home_url}/#join={code}")
    wait(lambda: shown(desktop.gate, QAbstractButton, "Create account"))
    name = f"eve{time.time_ns() % 10**9}"
    fill(desktop.gate, your_name="Eve", username=name, password=PASSWORD)
    press(desktop.gate, "Create account")
    wait(lambda: desktop.window)
    assert desktop.window.me["username"] == name

    code = server.post("/me/pair")["path"]
    other = start(server.home_url + code)
    wait(lambda: other.window)
    assert other.window.me["username"] == "ada"


def test_two_factor_sign_in(start, server):
    import pyotp

    code = server.post("/admin/invites")["code"]
    name = f"two{time.time_ns() % 10**9}"
    person = CloudClient(server.home_url, server.cert)
    person.token = person.post("/join", invite=code, username=name, password=PASSWORD)["token"]
    secret = person.post("/me/2fa/start", password=PASSWORD)["secret"]
    recovery = person.post("/me/2fa/confirm", code=pyotp.TOTP(secret).now())["recovery_codes"]
    desktop = start(server.home_url)
    wait(lambda: shown(desktop.gate, QAbstractButton, "Sign in"))
    assert len(shown(desktop.gate, QLineEdit)) == 2
    fill(desktop.gate, username=name, password=PASSWORD)
    press(desktop.gate, "Sign in")
    wait(lambda: len(shown(desktop.gate, QLineEdit)) == 3)
    fill(desktop.gate, two_factor_code=recovery[0])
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
    wait(lambda: len(names(window)) == 2)
    assert names(window) == ["Album", "big.bin"]
    assert [t.state for t in window.transfers.items] == ["done", "done"]
    assert len(window.client.get(f"/nodes/{window.model.nodes[0]['id']}/tree")) >= 32

    target = tmp_path / "back.bin"
    window.transfers.download([window.model.nodes[1]], target)
    wait(lambda: not window.transfers.busy)
    assert target.read_bytes() == big.read_bytes()


def test_cancelled_upload_leaves_nothing(window, tmp_path):
    big = tmp_path / "big.bin"
    big.write_bytes(os.urandom(60_000_000))
    window.upload([big], window.folder["id"])
    window.transfers.stop_all()
    wait(lambda: not window.transfers.busy)
    assert window.transfers.items[0].message == "Cancelled"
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
    monkeypatch.setenv("STRONTIUM_DATA", str(tmp_path / "cloud"))
    port = free_port()
    monkeypatch.setattr(desktop_host, "PORT", port)
    monkeypatch.setattr(desktop_host, "ADDRESS", f"https://localhost:{port}")
    monkeypatch.setattr(desktop_app, "ADDRESS", f"https://localhost:{port}")
    desktop = start()
    press(desktop.gate, "Set up here")
    wait(lambda: shown(desktop.gate, QAbstractButton, "Create owner account"), 30)
    fill(desktop.gate, your_name="Ada", username="ada", password=PASSWORD)
    press(desktop.gate, "Create owner account")
    wait(lambda: desktop.window)
    assert desktop.window.me["role"] == "owner" and desktop.config["hosting"]
    process = desktop.host.process
    desktop.close_window()
    desktop.host.stop()
    assert process.poll() == 0  # it stopped by itself, and saved everything
