"""Sharing, profile, sync, and the owner's pages."""

from __future__ import annotations

import platform
import time
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QFileDialog,
    QLabel,
    QPlainTextEdit,
    QRadioButton,
    QTreeWidget,
    QTreeWidgetItem,
    QWidget,
)

from strontium.client.api import CloudClient

from . import theme
from .tasks import run
from .widgets import (
    DAYS,
    ROLE_TEXT,
    ROLES,
    Dialog,
    Elided,
    Pane,
    TabbedDialog,
    ask,
    avatar_label,
    button,
    can,
    card,
    check,
    chooser,
    clear,
    col,
    confirm,
    copy_row,
    copy_text,
    field,
    full_date,
    icon_button,
    icon_label,
    label,
    row,
    size_text,
    text_input,
    when,
)  # fmt: skip

GB = 1e9


def link_base(me: dict) -> str:
    """The address other people should use: Funnel when it's open to them, else the home network."""
    return me["funnel_url"] if me["funnel_access"] == "anyone" and me["funnel_url"] else me["link"]


def act(pane: Pane, work: Callable, ok: Callable | None = None) -> None:
    """Run a change from a tab, then show its new state."""
    window = pane.window()

    def done(result) -> None:
        if ok:
            ok(result)
        pane.reload()

    window.attempt(work, done) if isinstance(window, Dialog) else run(pane, work, done)


def number(text: str) -> float | None:
    try:
        return max(0.0, float(text.replace(",", "."))) if text.strip() else None
    except ValueError:
        return None


def quota_bytes(text: str) -> int | None:
    value = number(text)
    return None if value is None else int(value * GB)


def qr_label(client: CloudClient, text: str) -> QLabel:
    picture = QLabel()
    picture.setFixedSize(200, 200)
    picture.setScaledContents(True)
    picture.setAccessibleName("QR code")

    def show(data: bytes) -> None:
        image = QPixmap()
        image.loadFromData(data)
        picture.setPixmap(image)

    run(picture, lambda: client.send("POST", "/api/qr", json={"text": text}).content, show)
    return picture


# ---- sharing ------------------------------------------------------------------


def share_dialog(parent: QWidget, client: CloudClient, node: dict, me: dict, changed: Callable) -> None:
    path = f"/nodes/{node['id']}"

    def load():
        return client.get(f"{path}/sharing"), client.get("/people")

    def people(data):
        info, who = data
        options = [(None, "Choose a person or group")]
        options += [(("group_id", g["id"]), f"{g['name']} (group)") for g in who["groups"]]
        options += [(("user_id", u["id"]), f"{u['display_name']} ({u['username']})") for u in who["users"] if u["id"] != me["id"]]
        target, role = chooser(options), chooser(ROLES)

        def share() -> None:
            choice = target.currentData()
            if choice:
                act(tab_people, lambda: client.post(f"{path}/shares", role=role.currentData(), **{choice[0]: choice[1]}))

        yield row((target, 1), role, button("Share", share, "primary"))
        yield label("Who has access", "strong")
        yield row(icon_label("lock"), (label(info["owner"]), 1), label("Owner", "muted"))
        for s in info["shares"]:
            notes = [
                "Joined with a key" if s["via_key"] else "",
                f"until {when(s['expires_at'])}" if s["expires_at"] else "",
                f"Through the folder “{s['inherited_from']}”" if s["inherited_from"] else "",
            ]
            note = ", ".join(n for n in notes if n)
            name = col(label(s["name"]), label(note, "muted") if note else None, gap=2)
            line = row(icon_label("people" if s["kind"] == "group" else "key" if s["via_key"] else "share"))
            line.addLayout(name, 1)
            line.addWidget(label(ROLE_TEXT[s["role"]], "muted"))
            if not s["inherited_from"]:
                line.addWidget(icon_button("close", f"Remove {s['name']}", lambda i=s["id"]: act(tab_people, lambda: client.delete(f"/shares/{i}"))))
            yield line

    def keys(data):
        info, _ = data
        yield label("Someone with an account on this cloud enters the key to get access. When a key expires or you cancel it, "
                    "everyone who used it loses access.", "muted", wrap=True)  # fmt: skip
        for k in info["keys"]:
            limit = f" of {k['max_uses']}" if k["max_uses"] else ""
            ends = f"Expires {full_date(k['expires_at'])}" if k["expires_at"] else "Never expires"
            cancel = button("Cancel key", lambda i=k["id"]: act(tab_keys, lambda: client.delete(f"/keys/{i}")), "danger")
            yield card(copy_row(k["code"]), row((label(f"{ROLE_TEXT[k['role']]}. Used {k['uses']}{limit} times. {ends}.", "muted", wrap=True), 1), cancel))
        role, expires, uses = chooser(ROLES), chooser(DAYS, 7), text_input(hint="No limit")

        def create() -> None:
            limit = number(uses.text())
            body = {"role": role.currentData(), "days": expires.currentData(), "max_uses": int(limit) if limit else None}
            act(tab_keys, lambda: client.post(f"{path}/keys", **body))

        yield card(label("New key", "strong"), row(field("Access", role), field("Expires", expires), field("How many people", uses)),
                   button("Create key", create, "primary", "key"))  # fmt: skip

    def links(data):
        info, _ = data
        yield label("Anyone with the link can view and download, without an account.", "muted", wrap=True)
        if not info["links_work_outside"]:
            yield card(row(icon_label("home"), (label("Links only work on your home network right now. The owner can open them to everyone under Funnel.", wrap=True), 1)))
        for k in info["links"]:
            ends = f"Expires {full_date(k['expires_at'])}" if k["expires_at"] else "Never expires"
            locked = "Password protected. " if k["has_password"] else ""
            remove = button("Remove link", lambda i=k["id"]: act(tab_links, lambda: client.delete(f"/links/{i}")), "danger")
            yield card(copy_row(link_base(me) + k["path"]), row((label(f"{locked}Opened {k['views']} times. {ends}.", "muted", wrap=True), 1), remove))
        password, expires = text_input(hint="No password"), chooser(DAYS, 30)
        create = button("Create link", lambda: act(tab_links, lambda p=password.text(), d=expires.currentData(): client.post(f"{path}/links", password=p, days=d)),
                        "primary", "link")  # fmt: skip
        yield card(label("New link", "strong"), row(field("Password", password), field("Expires", expires)), create)

    tab_people, tab_keys, tab_links = Pane(load, people), Pane(load, keys), Pane(load, links)
    box = TabbedDialog(parent, f"Share “{node['name']}”", [("People", tab_people), ("Share key", tab_keys), ("Public link", tab_links)], width=580, height=480)
    box.finished.connect(lambda _: changed())
    box.open()


def drive_dialog(parent: QWidget, client: CloudClient, drive: dict, changed: Callable) -> None:
    editable = drive["role"] == "manager"
    roles = [*ROLES, ("manager", "Manager")]

    def draw(data):
        members, who = data
        for m in members:
            if editable:
                role = chooser([*roles, ("none", "Remove")], m["role"])
                role.currentIndexChanged.connect(
                    lambda _, i=m["id"], c=role: act(pane, lambda v=c.currentData(): client.put(f"/drives/{drive['id']}/members/{i}", role=v))
                )
            else:
                role = label(dict(roles)[m["role"]], "muted")
            yield row(avatar_label(m["display_name"]), (label(m["display_name"]), 1), role)
        rest = [u for u in who["users"] if u["id"] not in {m["id"] for m in members}]
        if editable and rest:
            add = chooser([(None, "Add someone"), *((u["id"], u["display_name"]) for u in rest)])
            add.currentIndexChanged.connect(
                lambda _: act(pane, lambda i=add.currentData(): client.put(f"/drives/{drive['id']}/members/{i}", role="editor"))
            )
            yield add

    pane = Pane(lambda: (client.get(f"/drives/{drive['id']}/members"), client.get("/people")), draw)
    box = Dialog(parent, f"Members of {drive['name']}", 480, 420).fill(pane)
    box.fill(box.error)
    box.finished.connect(lambda _: changed())
    pane.reload()
    box.open()


# ---- profile --------------------------------------------------------------------


def profile_dialog(parent: QWidget, client: CloudClient, changed: Callable, first: int = 0) -> None:
    def account(me):
        name = text_input(me["display_name"])

        def picture() -> None:
            file, _ = QFileDialog.getOpenFileName(box, "Choose a picture", "", "Pictures (*.png *.jpg *.jpeg *.webp *.heic)")
            if file:
                act(tab_account, lambda: client.send("PUT", "/api/me/avatar", files={"file": Path(file).read_bytes()}), lambda _: changed())

        who = row(avatar_label(me["display_name"], 44))
        who.addLayout(col(label(me["display_name"], "strong"), label(me["username"], "muted"), gap=2), 1)
        who.addWidget(button("Change picture", picture))
        yield who
        yield field("Name", name)
        yield row(button("Save name", lambda: act(tab_account, lambda: client.patch("/me", display_name=name.text()), lambda _: changed()), "primary"), "stretch")
        yield label(f"{size_text(me['used'])} used" + (f" of {size_text(me['quota'])}" if me["quota"] is not None else ""), "muted")

    def security(me):
        def turn_off(password: str) -> None:
            act(tab_security, lambda: client.post("/me/2fa/off", password=password))

        def turn_on(password: str) -> None:
            box.attempt(lambda: client.post("/me/2fa/start", password=password), lambda started: two_factor_setup(box, client, started, tab_security.reload))

        on = me["two_factor"]
        toggle = (
            button("Turn off", lambda: ask(box, "Turn off two-factor login", "Your password", turn_off, ok="Turn off", password=True), "danger") if on
            else button("Turn on", lambda: ask(box, "Turn on two-factor login", "Your password", turn_on, ok="Continue", password=True), "primary")
        )  # fmt: skip
        yield card(row((label("Two-factor login", "strong"), 1), label("On" if on else "Off", "pill-ok" if on else "pill-warn")),
                   label("Signing in also asks for a code from an authenticator app on your phone.", "muted", wrap=True), row(toggle, "stretch"))  # fmt: skip
        old, new = text_input(password=True), text_input(password=True)
        said = label("", "muted")

        def change() -> None:
            def ok(_) -> None:
                old.clear()
                new.clear()
                said.setText("Password changed.")

            box.attempt(lambda: client.post("/me/password", old=old.text(), new=new.text()), ok)

        yield card(label("Change password", "strong"), field("Current password", old),
                   field("New password", new, "At least 10 characters. Your other devices are signed out."), row(button("Change password", change), said, "stretch"))  # fmt: skip

    def devices(sessions):
        yield card(row((label("Connect a phone or another device", "strong"), 1), button("Show code", lambda: pair_dialog(box, client), "primary", "phone")),
                   label("Scan a code instead of typing your password. It works once.", "muted", wrap=True))  # fmt: skip
        for s in sessions:
            where = "Connected at home" if s["trusted"] else "Connected from outside"
            note = f"{'App password. ' if s['kind'] == 'app' else ''}{where}, last used {when(s['seen_at'])}"
            line = row(icon_label("sync" if s["kind"] == "app" else "laptop"))
            line.addLayout(col(label(s["device"] + (" (this one)" if s["current"] else "")), label(note, "muted"), gap=2), 1)
            if not s["current"]:
                line.addWidget(button("Remove" if s["kind"] == "app" else "Sign out", lambda i=s["id"]: act(tab_devices, lambda: client.delete(f"/me/sessions/{i}")), "danger"))
            yield line

    def apps(me):
        yield label("Apps that support WebDAV can sync files and back up photos from your phone automatically. Make a separate app password for each one.", wrap=True)
        name = text_input(hint="Photo backup on my phone")
        yield field("What is it for?", name)

        def show(made: dict) -> None:
            tab_apps.show_items(label("Enter these in the app. The password is shown only once.", wrap=True), label("Address", "muted"), copy_row(me["link"] + made["path"]),
                                label("Username", "muted"), copy_row(made["username"]), label("Password", "muted"), copy_row(made["password"]))  # fmt: skip

        yield row(button("Create app password", lambda: box.attempt(lambda: client.post("/me/app-passwords", name=name.text() or "WebDAV app"), show), "primary"), "stretch")

    def get_me():
        return client.get("/me")

    tab_account, tab_security, tab_apps = Pane(get_me, account), Pane(get_me, security), Pane(get_me, apps)
    tab_devices = Pane(lambda: client.get("/me/sessions"), devices)
    tabs = [("Profile", tab_account), ("Security", tab_security), ("Devices", tab_devices), ("Phone and app sync", tab_apps)]
    box = TabbedDialog(parent, "Your account", tabs, first)
    box.open()


def two_factor_setup(parent: QWidget, client: CloudClient, started: dict, changed: Callable) -> None:
    box = Dialog(parent, "Turn on two-factor login", 460)
    code = text_input()

    def confirm_code() -> None:
        box.attempt(lambda: client.post("/me/2fa/confirm", code=code.text()), show_codes)

    def show_codes(result: dict) -> None:
        clear(box.column)
        codes = QPlainTextEdit("\n".join(result["recovery_codes"]))
        codes.setReadOnly(True)
        codes.setFixedHeight(190)
        text = "Two-factor login is on. Keep these recovery codes somewhere safe. Each one works once if you lose your phone."
        box.fill(label(text, wrap=True), codes, row(button("Copy all", lambda: copy_text(codes.toPlainText()), icon="copy"), "stretch", button("Done", box.accept, "primary")))

    code.returnPressed.connect(confirm_code)
    box.fill(label("Scan this with an authenticator app such as Google Authenticator, Aegis or 1Password. Then enter the code it shows.", wrap=True),
             row("stretch", qr_label(client, started["uri"]), "stretch"), label("Or type this secret into the app", "muted"), copy_row(started["secret"]),
             field("Code from the app", code), box.error, row("stretch", button("Turn on", confirm_code, "primary")))  # fmt: skip
    box.finished.connect(lambda _: changed())
    box.open()


def pair_dialog(parent: QWidget, client: CloudClient) -> None:
    box = Dialog(parent, "Connect a phone", 460)

    def show(data) -> None:
        me, made = data
        url = me["link"] + made["path"]
        note = f"Works once, for {made['minutes']} minutes. Don't send it to anyone else."
        if not me["funnel_url"]:
            note += " Your phone must be on the home network. It will warn about the certificate the first time, because the home computer made it itself."
        box.fill(label("Scan this with the camera of your phone. It opens Strontium Cloud already signed in to your account.", wrap=True),
                 row("stretch", qr_label(client, url), "stretch"), copy_row(url), label(note, "muted", wrap=True))  # fmt: skip

    box.fill(box.error)
    box.open()
    box.attempt(lambda: (client.get("/me"), client.post("/me/pair")), show)


def groups_pane(client: CloudClient, me: dict) -> Pane:
    def edit(users: list[dict], group: dict | None) -> None:
        box = Dialog(pane.window(), "Edit group" if group else "New group", 400)
        name = text_input(group["name"] if group else "")
        picks = [(u["id"], check(u["display_name"], bool(group) and u["id"] in group["members"])) for u in users]

        def save() -> None:
            body = {"name": name.text(), "members": [i for i, c in picks if c.isChecked()]}
            box.attempt(lambda: client.put(f"/groups/{group['id']}", **body) if group else client.post("/groups", **body), lambda _: (box.accept(), pane.reload()))

        box.fill(field("Name", name), label("Members", "strong"), *(c for _, c in picks), box.error, row("stretch", button("Save", save, "primary")))
        box.open()

    def draw(data):
        users, groups = data["users"], data["groups"]
        yield label("Share with a whole group at once, such as your family or a class.", "muted", wrap=True)
        for g in groups:
            members = ", ".join(u["display_name"] for u in users if u["id"] in g["members"]) or "Nobody yet"
            line = row(icon_label("people"))
            line.addLayout(col(label(g["name"]), label(members, "muted", wrap=True), gap=2), 1)
            if me["role"] == "owner" or g["created_by"] == me["id"]:
                line.addWidget(button("Edit", lambda g=g: edit(users, g)))
                line.addWidget(button("Delete", lambda g=g: confirm(
                    pane, f"Delete the group {g['name']}?", "Its members lose access to everything shared with the group.", "Delete",
                    lambda: act(pane, lambda: client.delete(f"/groups/{g['id']}")),
                ), "danger"))  # fmt: skip
            yield line
        yield row(button("New group", lambda: edit(users, None), "primary", "plus"), "stretch")

    pane = Pane(lambda: client.get("/people"), draw)
    return pane


def groups_dialog(parent: QWidget, client: CloudClient, me: dict) -> None:
    pane = groups_pane(client, me)
    box = Dialog(parent, "Groups", 520, 440).fill(pane)
    box.fill(box.error)
    pane.reload()
    box.open()


# ---- owner ------------------------------------------------------------------------


def admin_dialog(parent: QWidget, client: CloudClient, me: dict, changed: Callable, first: int = 0) -> None:
    def people(users):
        for u in users:
            pills = [label("Owner", "pill") if u["role"] == "owner" else None, label("Turned off", "pill-bad") if u["disabled"] else None,
                     label("Two-factor", "pill-ok") if u["two_factor"] else None]  # fmt: skip
            used = size_text(u["used"]) + (f" of {size_text(u['quota'])}" if u["quota"] is not None else "")
            seen = f"Last seen {when(u['seen_at'])}" if u["seen_at"] else "Not signed in"
            line = row(avatar_label(u["display_name"]))
            line.addLayout(col(row(label(u["display_name"], "strong"), *pills, "stretch"), label(f"{u['username']}. {used}. {seen}", "muted"), gap=2), 1)
            line.addWidget(button("Manage", lambda u=u: manage_user(box, client, u, me, tab_people.reload)))
            yield line

    def invites(rows):
        for i in rows:
            spent = i["uses"] >= i["max_uses"] or (i["expires_at"] and i["expires_at"] < time.time())
            ends = f"Expires {full_date(i['expires_at'])}" if i["expires_at"] else "Never expires"
            remove = button("Remove", lambda i=i: act(tab_invites, lambda: client.delete(f"/admin/invites/{i['id']}")), "danger")
            yield card(row((label(i["note"] or "Invite", "strong"), 1), label("Used up or expired", "pill") if spent else None, remove),
                       None if spent else copy_row(f"{link_base(me)}/#join={i['code']}", "Copy link"),
                       label(f"Code {i['code']}. Used {i['uses']} of {i['max_uses']}. {ends}.", "muted", wrap=True, select=True))  # fmt: skip
        note, quota, uses, expires = text_input(hint="For example: Grandma"), text_input(hint="No limit"), text_input("1"), chooser(DAYS, 7)

        def create() -> None:
            body = {"note": note.text(), "quota": quota_bytes(quota.text()), "max_uses": int(number(uses.text()) or 1), "days": expires.currentData()}
            act(tab_invites, lambda: client.post("/admin/invites", **body))

        yield card(label("Invite someone", "strong"), field("Note", note), row(field("Storage limit in GB", quota), field("How many people", uses), field("Expires", expires)),
                   button("Create invite", create, "primary", "plus"))  # fmt: skip

    def general(info):
        name = text_input(info["cloud_name"])
        yield field("Name of this cloud", name)
        yield row(button("Save", lambda: act(tab_general, lambda: client.patch("/admin/settings", name=name.text()), lambda _: changed()), "primary"), "stretch")
        yield label("Your link", "strong")
        yield label("Open it in any browser, or enter it in the desktop app on another computer.", "muted", wrap=True)
        yield copy_row(info["link"])
        if info["fingerprint"]:
            yield label("Certificate fingerprint", "strong")
            yield label("Browsers warn about the certificate at home, because this cloud made it itself. If they show this fingerprint, it's yours.", "muted", wrap=True)
            yield label(info["fingerprint"], wrap=True, select=True)

    tab_people, tab_invites = Pane(lambda: client.get("/admin/users"), people), Pane(lambda: client.get("/admin/invites"), invites)
    tab_general = Pane(lambda: client.get("/me"), general)
    tabs = [("People", tab_people), ("Invites", tab_invites), ("Groups", groups_pane(client, me)), ("Funnel", FunnelPane(client, changed)), ("General", tab_general)]
    box = TabbedDialog(parent, "Manage this cloud", tabs, first, 700, 640)
    box.finished.connect(lambda _: changed())
    box.open()


def manage_user(parent: QWidget, client: CloudClient, u: dict, me: dict, changed: Callable) -> None:
    box = Dialog(parent, u["display_name"], 500)
    path = f"/admin/users/{u['id']}"
    quota = text_input("" if u["quota"] is None else f"{u['quota'] / GB:g}", "No limit")

    def change(body: dict, close: bool = True, ok: Callable | None = None) -> None:
        def done(result) -> None:
            changed()
            if ok:
                ok(result)
            elif close:
                box.accept()

        box.attempt(lambda: client.patch(path, **body), done)

    def part(title: str, text: str, press) -> object:
        line = row()
        line.addLayout(col(label(title, "strong"), label(text, "muted", wrap=True), gap=2), 1)
        line.addWidget(press)
        return line

    def show_password(result: dict) -> None:
        shown = Dialog(box, "Temporary password", 420)
        shown.fill(label(f"Give this to {u['display_name']}. They can change it under Security.", wrap=True), copy_row(result["temporary_password"]))
        shown.open()

    limit = row()
    limit.addLayout(field("Storage limit in GB", quota), 1)
    limit.addWidget(button("Save", lambda: change({"set_quota": True, "quota": quota_bytes(quota.text())}), "primary"), 0, Qt.AlignmentFlag.AlignBottom)
    box.fill(limit)
    if u["id"] != me["id"]:
        box.fill(part("Password", "Makes a temporary one and signs them out.", button("Reset", lambda: change({"reset_password": True}, ok=show_password))))
        if u["two_factor"]:
            box.fill(part("Two-factor login", "Turn it off if they lost their phone.", button("Turn off", lambda: change({"reset_2fa": True}))))
        text = "This person can't sign in. Their files are kept." if u["disabled"] else "Signs them out and keeps their files."
        box.fill(part("Access", text, button("Turn on" if u["disabled"] else "Turn off", lambda: change({"disabled": not u["disabled"]}))))
        warning = f"This deletes the account and {size_text(u['used'])} of files. It can't be undone."

        def delete() -> None:
            box.attempt(lambda: client.delete(path), lambda _: (changed(), box.accept()))

        box.fill(part("Delete account", "Deletes everything in their private drive for good.",
                      button("Delete", lambda: confirm(box, f"Delete {u['display_name']}?", warning, "Delete for good", delete), "danger")))  # fmt: skip
    box.fill(box.error)
    box.open()


class FunnelPane(Pane):
    ACCESS = [
        ("home", "home", "Home network only", "Funnel is off. Nothing is reachable from outside."),
        ("devices", "laptop", "My devices", "Devices that signed in at home, or were connected with a code, work anywhere. Nobody else gets in."),
        ("anyone", "globe", "Anyone I share with", "People can sign in from anywhere, and public links work for everyone."),
    ]

    def __init__(self, client: CloudClient, changed: Callable):
        super().__init__(lambda: client.get("/admin/funnel"), self._draw)
        self.client, self.changed = client, changed
        self.access = self.provider = ""
        self.poll = QTimer(self, interval=1500, singleShot=True)
        self.poll.timeout.connect(self._check)

    def _check(self) -> None:
        run(self, self.load, self._status)

    def reload(self) -> None:
        self.access = self.provider = ""
        super().reload()

    def _status(self, f: dict) -> None:
        self.saved = f
        clear(self.state.layout())
        text = {"off": "Off", "starting": "Starting", "on": "On", "error": "Problem"}[f["state"]]
        look = {"on": "pill-ok", "error": "pill-bad", "starting": "pill-warn"}.get(f["state"], "pill")
        layout = self.state.layout()
        layout.addLayout(row(icon_label("globe"), (label("Funnel", "strong"), 1), label(text, look)))
        if f["url"]:
            layout.addLayout(copy_row(f["url"]))
        else:
            waiting = "Opening the tunnel…" if f["state"] == "starting" else "Your cloud can only be reached on the home network."
            layout.addWidget(label(f["message"] or waiting, "muted", wrap=True, select=True))
        if f["state"] in ("starting", "error"):
            self.poll.start()
        elif f["state"] == "on":
            self.changed()

    def _draw(self, f: dict):
        self.saved = f
        self.access, self.provider = self.access or f["access"], self.provider or f["provider"]
        self.state = card()
        yield self.state
        self._status(f)

        def option(chosen: bool, icon: str, title: str, text: str, pill: str, pick: Callable) -> QWidget:
            mark = QRadioButton()
            mark.setAutoExclusive(False)
            mark.setChecked(chosen)
            mark.setAccessibleName(title)
            mark.clicked.connect(lambda: pick())
            line = row(mark, icon_label(icon) if icon else None)
            head = row(label(title, "strong"), label(pill, "pill-warn") if pill else None, "stretch")
            line.addLayout(col(head, label(text, "muted", wrap=True), gap=2), 1)
            made = card(line, on=chosen)
            made.mousePressEvent = lambda _: pick()
            return made

        def set_access(value: str) -> None:
            self.access = value
            self.show_items(*self._draw(self.saved))

        def set_provider(value: str) -> None:
            self.provider = value
            self.show_items(*self._draw(self.saved))

        yield label("Who can reach your cloud?", "strong")
        for key, icon, title, text in self.ACCESS:
            yield option(self.access == key, icon, title, text, "", lambda k=key: set_access(k))
        same = self.provider == f["provider"]
        url = text_input(f["custom_url"] if same else "", "https://cloud.example.com")
        token = text_input(hint="Saved. Leave empty to keep it" if same and f["has_token"] else "", password=True)
        need = check("Require two-factor login from outside", f["outside_needs_2fa"])
        if self.access != "home":
            yield label("Which tunnel should it use?", "strong")
            for p in f["providers"]:
                yield option(self.provider == p["id"], "", p["name"], p["about"], "" if p["installed"] else "Not installed", lambda i=p["id"]: set_provider(i))
            chosen = next(p for p in f["providers"] if p["id"] == self.provider)
            if not chosen["installed"]:
                yield row(label(f"Install {chosen['name']} on the home computer first.", wrap=True), button("Open download page", lambda: QDesktopServices.openUrl(chosen["install"])), "stretch")
            target = f"http://localhost:{f['local_port']}"
            if self.provider == "cloudflare":
                yield field("Public address", url, f"In the Cloudflare dashboard, point this hostname at {target}")
                yield field("Tunnel token", token)
            elif self.provider == "custom":
                yield field("Public address", url, f"Point your tunnel at {target}")
            elif self.provider == "ngrok":
                yield field("Your ngrok address (optional)", url)
                yield field("ngrok authtoken", token, "Leave it empty if ngrok is already signed in on the home computer.")
            if self.access == "anyone":
                yield need
                yield label("People without it can only sign in at home or with a device code.", "muted", wrap=True)

        def apply() -> None:
            body = {
                "provider": self.provider, "access": self.access, "token": token.text() or None, "outside_needs_2fa": need.isChecked(),
                "url": url.text() if self.provider in ("cloudflare", "custom", "ngrok") else "",
            }  # fmt: skip
            window = self.window()
            window.attempt(lambda: self.client.put("/admin/funnel", **body), lambda _: self.reload())

        yield row(button("Apply", apply, "primary"), "stretch")


# ---- sync -------------------------------------------------------------------------


def sync_dialog(parent: QWidget, window) -> None:
    """window is the main window, which owns the background threads."""
    config = window.config
    box = Dialog(parent, "Sync and photo backup", 560)
    status, photo_status = label("", "muted", wrap=True), label("", "muted", wrap=True)
    body = col(gap=14)

    def draw() -> None:
        clear(body)
        folder = config["sync_folder"]

        def choose_folder() -> None:
            path = QFileDialog.getExistingDirectory(box, "Choose the folder to keep in sync", folder or str(Path.home()))
            if path:
                config.set(sync_folder=path, sync_on=True)
                window.start_sync()
                draw()

        def toggle_sync() -> None:
            config.set(sync_on=not config["sync_on"])
            window.start_sync()
            draw()

        on = config["sync_on"] and bool(folder)
        parts = [row((label("Sync a folder with My Drive", "strong"), 1), label("On" if on else "Off", "pill-ok" if on else "pill")),
                 label("Changes on this computer and in the cloud are copied both ways. If a file changed in both places, both versions are kept.", "muted", wrap=True)]  # fmt: skip
        if folder:
            parts += [Elided(folder), row(button("Stop" if on else "Start", toggle_sync, "" if on else "primary"), button("Change folder", choose_folder), "stretch")]
        else:
            parts.append(row(button("Choose a folder", choose_folder, "primary"), "stretch"))
        nonlocal status, photo_status
        status, photo_status = label("", "muted", wrap=True), label("", "muted", wrap=True)
        parts.append(status)
        if window.sync_state[0] == "many_deletes":
            parts.append(row(button("Delete them everywhere", window.confirm_deletes, "danger"), "stretch"))
        body.addWidget(card(*parts))

        def add_photos() -> None:
            path = QFileDialog.getExistingDirectory(box, "Choose a folder with photos", str(Path.home() / "Pictures"))
            if path and path not in config["photo_folders"]:
                config.set(photo_folders=[*config["photo_folders"], path], photos_on=True)
                window.start_photos()
                draw()

        def drop(path: str) -> None:
            left = [p for p in config["photo_folders"] if p != path]
            config.set(photo_folders=left, photos_on=bool(left))
            window.start_photos()
            draw()

        photos = [label("Photo backup", "strong"), label("New photos and videos are copied to Photos in My Drive, sorted by month. Nothing is deleted from this computer.", "muted", wrap=True)]
        for path in config["photo_folders"]:
            photos.append(row((Elided(path), 1), icon_button("close", "Stop backing up this folder", lambda p=path: drop(p))))
        photos += [photo_status, row(button("Add a folder", add_photos, "" if config["photo_folders"] else "primary"), "stretch")]
        body.addWidget(card(*photos))
        update()

    last = [None]

    def update() -> None:
        code, text, problems = window.sync_state
        status.setText("\n".join([text, *problems[:8]]) if config["sync_on"] else "")
        photo_status.setText(window.photo_state[1] if config["photos_on"] else "")
        for line in (status, photo_status):
            line.setVisible(bool(line.text()))
        if last[0] != (code == "many_deletes"):
            last[0] = code == "many_deletes"
            draw()

    window.sync_changed.connect(update)
    box.fill(body, row("stretch", button("Done", box.accept, "primary")))
    last[0] = window.sync_state[0] == "many_deletes"
    draw()
    box.open()


def move_dialog(parent: QWidget, client: CloudClient, nodes: list[dict], drives: list[dict], done: Callable[[str, str], None]) -> None:
    title = f"Move “{nodes[0]['name']}”" if len(nodes) == 1 else f"Move {len(nodes)} items"
    box = Dialog(parent, title, 420, 460)
    tree = QTreeWidget()
    tree.setObjectName("side")
    tree.setHeaderHidden(True)
    moving = {n["id"] for n in nodes}
    ok = button("Move here", look="primary")
    ok.setEnabled(False)

    def add(above, node_id: str, name: str, icon: str) -> None:
        item = QTreeWidgetItem(above, [name])
        item.setData(0, Qt.ItemDataRole.UserRole, node_id)
        item.setIcon(0, theme.icon(icon))
        item.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)

    def opened(item) -> None:
        if item.childCount():
            return

        def show(children: list[dict]) -> None:
            for c in children:
                if c["kind"] == "folder" and c["id"] not in moving and can(c, "editor"):
                    add(item, c["id"], c["name"], "folder")
            if not item.childCount():
                item.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.DontShowIndicator)

        box.attempt(lambda: client.get(f"/nodes/{item.data(0, Qt.ItemDataRole.UserRole)}/children"), show)

    def accept() -> None:
        item = tree.currentItem()
        box.accept()
        done(item.data(0, Qt.ItemDataRole.UserRole), item.text(0))

    for d in drives:
        if d["role"] in ("editor", "manager"):
            add(tree, d["root_id"], d["name"], "drive" if d["kind"] == "personal" else "shared-drive")
    tree.itemExpanded.connect(opened)
    tree.currentItemChanged.connect(lambda *_: ok.setEnabled(True))
    ok.clicked.connect(accept)
    box.fill(tree, box.error, row("stretch", button("Cancel", box.reject), ok))
    box.open()


def this_device() -> str:
    names = {"Darwin": "Mac"}
    return f"{platform.node() or 'Computer'} ({names.get(platform.system(), platform.system())} app)"

