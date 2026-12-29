"""Sharing, profile, sync, and the owner's pages."""

from __future__ import annotations

import platform
from collections.abc import Callable
from functools import partial

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QLabel,
    QLineEdit,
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
    Attempts,
    Dialog,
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


def link_note(me: dict) -> str:
    """Why a link won't work for people outside. Empty when it does."""
    if me["funnel_access"] == "home":
        return "These links only work on your home network. To invite people from outside, turn on Funnel."
    if me["funnel_access"] == "devices":
        return "Funnel is set to My devices, so new people can't join from outside. Choose Anyone I share with under Funnel."
    if me["funnel_url"]:
        return ""
    if me.get("funnel_state") == "starting":
        return "The tunnel is still starting, so its links aren't ready yet. Open this page again in a moment."
    return "The tunnel isn't working, so these links only work on your home network. Open Funnel to see the problem."


def link_ready(me: dict) -> bool:
    """While a tunnel starts, only the home address is known, and nobody should send that to someone outside."""
    return bool(me["funnel_url"]) or me.get("funnel_state") != "starting"


def act(pane: Pane, work: Callable, ok: Callable | None = None) -> None:
    """Run a change from a tab, then show its new state."""

    def done(result) -> None:
        if ok:
            ok(result)
        pane.reload()

    place = pane
    while place and not isinstance(place, Attempts):  # the dialog or the settings page, which shows errors
        place = place.parentWidget()
    place.attempt(work, done) if place else run(pane, work, done)


def number(text: str) -> float | None:
    try:
        return max(0.0, float(text.replace(",", "."))) if text.strip() else None
    except ValueError:
        return None


def gb_input(quota: int | None) -> QLineEdit:
    return text_input("" if quota is None else f"{quota / GB:g}", "No limit")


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


def add_person(title: str, done: Callable[[str], None]) -> object:
    """A box for someone's exact username. There is no list to pick from, so that nobody can look up other people."""
    name = text_input(hint="Exact username")
    name.setAccessibleName("Exact username")
    name.returnPressed.connect(lambda: done(name.text()))
    return row((name, 1), button(title, lambda: done(name.text())))


def share_dialog(parent: QWidget, client: CloudClient, node: dict, changed: Callable) -> None:
    path = f"/nodes/{node['id']}"

    def load():
        return {**client.get(f"{path}/sharing"), "me": client.get("/me")}  # the address may have changed since the app started

    def people(info):
        kind, name, role = chooser([("username", "Person"), ("group", "Group")]), text_input(), chooser(ROLES)

        def hint() -> None:
            text = "Exact group name" if kind.currentData() == "group" else "Exact username"
            name.setPlaceholderText(text)
            name.setAccessibleName(text)

        def share() -> None:
            body = {"role": role.currentData(), kind.currentData(): name.text()}
            act(tab_people, lambda: client.post(f"{path}/shares", **body))

        hint()
        kind.currentIndexChanged.connect(hint)
        name.returnPressed.connect(share)
        yield row(kind, (name, 1), role, button("Share", share, "primary"))
        yield label("Ask people for their username. It's under Settings > Sharing.", "muted", wrap=True)
        yield label("Who has access", "strong")
        yield row(icon_label("lock"), (label(info["owner"]), 1), label("Owner", "muted"))
        for s in info["shares"]:
            notes = [
                "Has no access, because you blocked this account" if s.get("blocked") else "",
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

    def keys(info):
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

    def links(info):
        yield label("Anyone with the link can view and download, without an account.", "muted", wrap=True)
        me = info["me"]
        closed = "Links only work on your home network right now. The owner can open them to everyone under Funnel."
        note = link_note(me) if info["links_work_outside"] else closed
        if note:
            yield card(row(icon_label("home"), (label(note, wrap=True), 1)))
        for k in info["links"]:
            ends = f"Expires {full_date(k['expires_at'])}" if k["expires_at"] else "Never expires"
            locked = "Password protected. " if k["has_password"] else ""
            remove = button("Remove link", lambda i=k["id"]: act(tab_links, lambda: client.delete(f"/links/{i}")), "danger")
            yield card(copy_row(link_base(me) + k["path"]) if link_ready(me) else None, row((label(f"{locked}Opened {k['views']} times. {ends}.", "muted", wrap=True), 1), remove))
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

    def draw(members):
        for m in members:
            if editable:
                role = chooser([*roles, ("none", "Remove")], m["role"])
                role.currentIndexChanged.connect(
                    lambda _, i=m["id"], c=role: act(pane, lambda v=c.currentData(): client.put(f"/drives/{drive['id']}/members/{i}", role=v))
                )
            else:
                role = label(dict(roles)[m["role"]], "muted")
            yield row(avatar_label(m["display_name"]), (label(m["display_name"]), 1), role)
        if editable:
            yield add_person("Add", lambda name: act(pane, lambda: client.post(f"/drives/{drive['id']}/members", username=name)))

    pane = Pane(lambda: client.get(f"/drives/{drive['id']}/members"), draw)
    box = Dialog(parent, f"Members of {drive['name']}", 480, 420).fill(pane)
    box.fill(box.error)
    box.finished.connect(lambda _: changed())
    pane.reload()
    box.open()


# ---- profile --------------------------------------------------------------------


def show_recovery(box: Dialog, result: dict) -> None:
    clear(box.column)
    codes = QPlainTextEdit("\n".join(result["recovery_codes"]))
    codes.setReadOnly(True)
    codes.setFixedHeight(190)
    text = "Two-factor login is on. Keep these backup codes somewhere safe. Each one works once if you can't get a code."
    box.fill(label(text, wrap=True), codes, row(button("Copy all", lambda: copy_text(codes.toPlainText()), icon="copy"), "stretch", button("Done", box.accept, "primary")))


def mail_codes_setup(parent: QWidget, client: CloudClient, has_password: bool, known: str, changed: Callable) -> None:
    box = Dialog(parent, "Get codes by email", 460)
    email, password, code, said = text_input(known), text_input(password=True), text_input(), label("", wrap=True)
    second = QWidget()
    second.setLayout(field("Code from the email", code))
    second.layout().setContentsMargins(0, 0, 0, 0)
    second.hide()
    said.hide()

    def sent(answer: dict) -> None:
        said.setText(answer["sent"])
        for part in (said, second, on):
            part.show()
        ask_again.setText("Send a new code")
        code.setFocus()

    def send() -> None:
        box.attempt(lambda: client.post("/me/2fa/start", password=password.text(), email=email.text()), sent, ask_again)

    def confirm_code() -> None:
        box.attempt(lambda: client.post("/me/2fa/confirm", code=code.text()), partial(show_recovery, box), on)

    ask_again, on = button("Send code", send), button("Turn on", confirm_code, "primary")
    on.hide()
    code.returnPressed.connect(confirm_code)
    box.fill(field("Your email address", email), field("Your password here", password, "The one for this cloud, not for your mailbox.") if has_password else None,
             said, second, box.error, row("stretch", ask_again, on))  # fmt: skip
    box.finished.connect(lambda _: changed())
    box.open()


def two_factor_setup(parent: QWidget, client: CloudClient, started: dict, changed: Callable) -> None:
    box = Dialog(parent, "Turn on two-factor login", 460)
    code = text_input()

    def confirm_code() -> None:
        box.attempt(lambda: client.post("/me/2fa/confirm", code=code.text()), partial(show_recovery, box))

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
    def edit(group_id: str) -> None:
        path = f"/groups/{group_id}"
        box = Dialog(pane.window(), "Edit group", 460, 420)

        def members(groups):
            group = next(g for g in groups if g["id"] == group_id)
            name = text_input(group["name"])
            line = row()
            line.addLayout(field("Name", name), 1)
            line.addWidget(button("Rename", lambda: act(inside, lambda new=name.text(): client.put(path, name=new))), 0, Qt.AlignmentFlag.AlignBottom)
            yield line
            yield label("Members", "strong")
            for m in group["members"]:
                remove = icon_button("close", f"Remove {m['display_name']}", lambda i=m["id"]: act(inside, lambda: client.delete(f"{path}/members/{i}")))
                yield row(avatar_label(m["display_name"]), (label(m["display_name"]), 1), remove)
            yield add_person("Add", lambda name: act(inside, lambda: client.post(f"{path}/members", username=name)))

        inside = Pane(lambda: client.get("/groups"), members)
        box.fill(inside, box.error)
        box.finished.connect(lambda _: pane.reload())
        inside.reload()
        box.open()

    def draw(groups):
        yield label("Share with a whole group at once, such as your family or a class. People type the exact name of the group to share with it.", "muted", wrap=True)
        for g in groups:
            path = f"/groups/{g['id']}"
            members = ", ".join(m["display_name"] for m in g["members"]) or "Nobody yet" if g["manages"] else f"{g['count']} {'member' if g['count'] == 1 else 'members'}"
            line = row(icon_label("people"))
            line.addLayout(col(label(g["name"]), label(members, "muted", wrap=True), gap=2), 1)
            if g["manages"]:
                line.addWidget(button("Edit", lambda i=g["id"]: edit(i)))
                line.addWidget(button("Delete", lambda g=g, p=path: confirm(
                    pane, f"Delete the group {g['name']}?", "Its members lose access to everything shared with the group.", "Delete",
                    lambda: act(pane, lambda: client.delete(p)),
                ), "danger"))  # fmt: skip
            else:
                line.addWidget(button("Leave", lambda g=g, p=path: confirm(
                    pane, f"Leave the group {g['name']}?", "You lose access to everything shared with the group.", "Leave",
                    lambda: act(pane, lambda: client.delete(f"{p}/members/{me['id']}")),
                ), "danger"))  # fmt: skip
            yield line
        new = button("New group", lambda: ask(pane, "New group", "Name", lambda name: act(pane, lambda: client.post("/groups", name=name)), ok="Create"), "primary", "plus")
        yield row(new, "stretch")

    pane = Pane(lambda: client.get("/groups"), draw)
    return pane


# ---- owner ------------------------------------------------------------------------


def manage_user(parent: QWidget, client: CloudClient, u: dict, me: dict, changed: Callable) -> None:
    box = Dialog(parent, u["display_name"], 500)
    path = f"/admin/users/{u['id']}"
    quota = gb_input(u["quota"])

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
        shown.fill(label(f"Give this to {u['display_name']}. They can change it in Settings, Password and security.", wrap=True), copy_row(result["temporary_password"]))
        shown.open()

    limit = row()
    limit.addLayout(field("Storage limit in GB", quota), 1)
    limit.addWidget(button("Save", lambda: change({"set_quota": True, "quota": quota_bytes(quota.text())}), "primary"), 0, Qt.AlignmentFlag.AlignBottom)
    box.fill(limit)
    if u["id"] != me["id"]:
        box.fill(part("Password", "Makes a temporary one and signs them out.", button("Reset", lambda: change({"reset_password": True}, ok=show_password))))
        if u["two_factor"]:
            box.fill(part("Two-factor login", "Turn it off if they can't get their codes any more.", button("Turn off", lambda: change({"reset_2fa": True}))))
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
            act(self, lambda: self.client.put("/admin/funnel", **body))

        yield row(button("Apply", apply, "primary"), "stretch")


# ---- sync -------------------------------------------------------------------------


def move_dialog(parent: QWidget, client: CloudClient, nodes: list[dict], drives: list[dict], done: Callable[[str, str], None]) -> None:
    title = f"Move “{nodes[0]['name']}”" if len(nodes) == 1 else f"Move {len(nodes)} items"
    folder_dialog(parent, client, title, "Move here", drives, done, {n["id"] for n in nodes})


def folder_dialog(
    parent: QWidget, client: CloudClient, title: str, action: str, drives: list[dict], done: Callable[[str, str], None], hidden: set[str] = frozenset()
) -> None:
    """Pick a folder in the cloud. done gets its id and name."""
    box = Dialog(parent, title, 420, 460)
    tree = QTreeWidget()
    tree.setObjectName("side")
    tree.setHeaderHidden(True)
    ok = button(action, look="primary")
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
                if c["kind"] == "folder" and c["id"] not in hidden and can(c, "editor"):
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

