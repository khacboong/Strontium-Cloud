"""The settings page. It takes the place of the folders and files."""

from __future__ import annotations

import platform
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path

import PySide6
from PySide6.QtCore import QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup,
    QColorDialog,
    QFileDialog,
    QLabel,
    QProgressBar,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

import strontium
from strontium.client.api import ApiError

from . import theme
from .browser_login import NAMES, BrowserLogin
from .dialogs import (
    FunnelPane,
    act,
    add_person,
    gb_input,
    groups_pane,
    link_base,
    link_note,
    link_ready,
    mail_codes_setup,
    manage_user,
    number,
    pair_dialog,
    quota_bytes,
    two_factor_setup,
)
from .tasks import message_of
from .widgets import (
    DAYS,
    Attempts,
    Elided,
    Pane,
    ask,
    avatar_label,
    button,
    card,
    chooser,
    col,
    confirm,
    copy_row,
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

SIGNUPS = [("approve", "Yes, after I approve them"), ("open", "Yes, right away"), ("off", "No, only with an invite")]
SIGNUP_HINTS = {
    "approve": "New accounts can't be used until you approve them here.",
    "open": "Anyone who can open the sign-in page gets in. With Funnel set to anyone, that is the whole internet.",
    "off": "The sign-in page doesn't offer it.",
}
# The shortest way through each provider's own setup pages. The browser version has the same text.
SETUP = {
    "google": {"link": "https://console.cloud.google.com/auth/clients", "id": "Client ID", "secret": "Client secret", "steps": [
        "Press Create client. If Google asks first, enter any app name and your email, and choose External.", "Choose Web application.",
        "Under Authorized redirect URIs, add each address below.", "Press Create, and paste the client ID and the client secret here.",
    ]},
    "microsoft": {"link": "https://entra.microsoft.com/#view/Microsoft_AAD_RegisteredApps/CreateApplicationBlade", "id": "Application (client) ID", "secret": "Client secret (Value)", "steps": [
        "Enter any name, and choose the accounts option that includes personal Microsoft accounts.",
        "Under Redirect URI choose Web and paste the first address below. Add the other one later under Authentication.",
        "Press Register, and paste the Application (client) ID here.", "Under Certificates & secrets make a new client secret, and paste its Value here.",
    ]},
}  # fmt: skip
PROJECT = "https://github.com/khacboong/Strontium-Cloud"
COLOR_NAMES = {"green": "Green", "blue": "Blue", "violet": "Violet", "red": "Red", "orange": "Orange", "slate": "Slate"}


def fact(name: str, value: str):
    title = label(name, "muted")
    title.setFixedWidth(120)
    return row(title, (label(value, wrap=True, select=True), 1))


def mark(provider: str) -> QLabel:
    made = QLabel()
    made.setPixmap(theme.logo(provider).pixmap(20, 20))
    return made


def dot(color: str, chosen: bool) -> QIcon:
    made = QPixmap(76, 76)
    made.fill(Qt.GlobalColor.transparent)
    painter = QPainter(made)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    if chosen:
        painter.setBrush(QColor(theme.C["text"]))
        painter.drawEllipse(0, 0, 76, 76)
        painter.setBrush(QColor(theme.C["surface"]))
        painter.drawEllipse(5, 5, 66, 66)
    painter.setBrush(QColor(color))
    painter.drawEllipse(10, 10, 56, 56)
    painter.end()
    return QIcon(made)


def sample(mode: str) -> QIcon:
    """A tiny window in the colors of a theme."""
    made = QPixmap(300, 160)
    made.fill(Qt.GlobalColor.transparent)
    painter = QPainter(made)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    for colors, area in ((theme.LIGHT, QRectF(0, 0, 300, 160)), (theme.DARK, QRectF(150, 0, 150, 160))):
        if mode == "light" and colors is theme.DARK:
            continue
        if mode == "dark":
            colors, area = theme.DARK, QRectF(0, 0, 300, 160)
        painter.setClipRect(area)
        for key, x, y, w, h, r in (("surface", 0, 0, 300, 160, 14), ("rail", 0, 0, 34, 160, 0), ("line", 60, 74, 190, 16, 6), ("line", 60, 106, 150, 16, 6)):
            painter.setBrush(QColor(colors[key]))
            painter.drawRoundedRect(x, y, w, h, r, r)
        painter.setBrush(QColor(theme.C["accent"]))
        painter.drawRoundedRect(60, 34, 90, 22, 8, 8)
    painter.end()
    return QIcon(made)


class SettingsPage(Attempts, QWidget):
    shown = Signal(str)

    def __init__(self, window):
        super().__init__()
        self.window_, self.client = window, window.client
        self.error = label("", "error", wrap=True)
        self.error.hide()
        self.error.setContentsMargins(36, 0, 20, 12)
        self.stack = QStackedWidget()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.stack, 1)
        layout.addWidget(self.error)
        self.sections = sections(window, self)  # (group, id, icon, label)
        self.current = ""

    def add(self, name: str, title: str, pane: Pane) -> None:
        pane.heading = title
        pane.column.setContentsMargins(34, 24, 30, 40)
        pane.widget().setMaximumWidth(760)
        self.panes[name] = pane
        self.stack.addWidget(pane)

    def open(self, name: str) -> None:
        self.current = name if name in self.panes else "profile"
        pane = self.panes[self.current]
        self.say("")
        self.stack.setCurrentWidget(pane)
        if pane.load:
            pane.show_items()  # what someone types into the fields of last time would be lost when the new ones arrive
        pane.reload()
        self.shown.emit(self.current)


def sections(window, page: SettingsPage) -> list[tuple]:
    client, me, config, changed = window.client, window.me, window.config, window._me_changed
    page.panes = {}

    def account(me):
        name = text_input(me["display_name"])

        def picture() -> None:
            file, _ = QFileDialog.getOpenFileName(page, "Choose a picture", "", "Pictures (*.png *.jpg *.jpeg *.webp *.heic)")
            if file:
                act(page.panes["profile"], lambda: client.send("PUT", "/api/me/avatar", files={"file": Path(file).read_bytes()}), lambda _: changed())

        who = row(avatar_label(me["display_name"], 44))
        who.addLayout(col(label(me["display_name"], "strong"), label(me["username"], "muted"), gap=2), 1)
        who.addWidget(button("Change picture", picture))
        yield who
        yield field("Name", name)
        yield row(button("Save name", lambda: act(page.panes["profile"], lambda: client.patch("/me", display_name=name.text()), lambda _: changed()), "primary"), "stretch")
        yield label(f"{size_text(me['used'])} used" + (f" of {size_text(me['quota'])}" if me["quota"] is not None else ""), "muted")

    def connected(ways):
        """Google and Microsoft, for signing in with one click."""

        def connect(provider: str) -> None:
            def ok(answer: dict) -> None:
                window.raise_()
                window.activateWindow()
                act(page.panes["security"], lambda: client.post("/auth/finish", **answer))

            def go(_) -> None:
                BrowserLogin(page.panes["security"], client, provider, ok, lambda e: page.say(message_of(e)), link=True)
                window.toast("Sign in on the page that opened in your browser.")

            page.attempt(lambda: client.get("/me/verified"), go)

        lines = [label("Sign in with Google or Microsoft", "strong"),
                 label("Connect your account to sign in with one click. If two-factor login is on here, its code is still asked for.", "muted", wrap=True)]  # fmt: skip
        for p in ways["providers"]:
            line = row(mark(p["id"]))
            line.addLayout(col(label(p["name"]), label(p["email"] or ("Not connected" if p["here"] else "Needs a Funnel address"), "muted"), gap=2), 1)
            if p["email"] is not None:
                line.addWidget(button("Disconnect", lambda i=p["id"]: act(page.panes["security"], lambda: client.delete(f"/me/providers/{i}")), "danger"))
            elif p["here"]:
                line.addWidget(button("Connect", partial(connect, p["id"])))
            lines.append(line)
        return card(*lines)

    def security(data):
        me, ways = data
        has = ways["has_password"]

        def turn_off(password: str) -> None:
            act(page.panes["security"], lambda: client.post("/me/2fa/off", password=password))

        def turn_on(password: str) -> None:
            page.attempt(lambda: client.post("/me/2fa/start", password=password), lambda started: two_factor_setup(page, client, started, page.panes["security"].reload))

        on = me["two_factor"]
        with_app = on and not me.get("codes_to")
        text = "Set up another phone" if with_app else "Use an app instead" if on else "Use an app"
        by_app = button(text, lambda: ask(page, "Two-factor login with an app", "Your password", turn_on, ok="Continue", password=True) if has else turn_on(""), "" if on else "primary")
        off = button("Turn off", lambda: ask(page, "Turn off two-factor login", "Your password", turn_off, ok="Turn off", password=True) if has else turn_off(""), "danger") if on else None
        by_mail = None
        if me.get("can_mail"):
            known = next((p["email"] for p in ways["providers"] if p["email"]), "")
            by_mail = button("Change email address" if on and not with_app else "Use email instead" if on else "Use email", lambda: mail_codes_setup(page, client, has, known, page.panes["security"].reload), icon="mail")
        if not on:
            about = "Signing in also asks for a code, from an authenticator app on your phone or by email. The app is safer: whoever gets into your mailbox also gets your codes."
        elif me.get("codes_to"):
            about = f"Signing in also asks for a code that is emailed to {me['codes_to']}."
        else:
            about = "Signing in also asks for a code from your authenticator app."
        if on:
            about += " So does every change to your password, two-factor login or other ways to sign in. A backup code works too."
        yield card(row((label("Two-factor login", "strong"), 1), label("On" if on else "Off", "pill-ok" if on else "pill-warn")),
                   label(about, "muted", wrap=True), row(by_app, by_mail, off, "stretch"),
                   label("To also offer codes by email, set up Email under Server.", "muted", wrap=True) if me["role"] == "owner" and not on and not me.get("can_mail") else None)  # fmt: skip
        old, new = text_input(password=True), text_input(password=True)
        said = label("", "muted")

        def change() -> None:
            def ok(_) -> None:
                old.clear()
                new.clear()
                said.setText("Password changed.")
                if not has:
                    page.panes["security"].reload()

            page.attempt(lambda: client.post("/me/password", old=old.text(), new=new.text()), ok)

        yield card(label("Change password" if has else "Set a password", "strong"),
                   field("Current password", old) if has else label("You don't need one, but it also lets you sign in without Google or Microsoft.", "muted", wrap=True),
                   field("New password", new, "At least 10 characters. Your other devices are signed out."), row(button("Change password" if has else "Set password", change), said, "stretch"))  # fmt: skip
        if ways["providers"]:
            yield connected(ways)

    def sharing(data):
        me, now = data
        here = page.panes["sharing"]

        def names(rows: list[dict], title: str, none: str) -> list:
            return [row(icon_label("user"), (label(c["name"]), 1), button(title, lambda i=c["id"]: act(here, lambda: client.delete(f"/me/contacts/{i}")))) for c in rows] or [label(none, "muted")]

        def add_to(kind: str, title: str) -> object:
            return add_person(title, lambda name: act(here, lambda: client.post("/me/contacts", kind=kind, username=name)))

        if me["display_name"] == me["username"]:
            seen = "Give it to people who should share with you. Your name is the same as your username, so people you share with can see it. You can change your name under Profile."
        else:
            seen = f"Give it to people who should share with you. Nobody can look it up here. People you share with only see your name, {me['display_name']}."
        yield card(label("Your username", "strong"), copy_row(me["username"]), label(seen, "muted", wrap=True))
        who = chooser([(False, "Everyone who knows your username"), (True, "Only trusted accounts")], now["trusted_only"])
        who.currentIndexChanged.connect(lambda _: act(here, lambda on=who.currentData(): client.put("/me/sharing", trusted_only=on)))
        hidden = "What others shared with you or your groups is hidden, also from before. It comes back when you trust them. Share keys that you enter still work."
        yield card(label("Who can share with you?", "strong"), who, label(hidden, "muted", wrap=True) if now["trusted_only"] else None,
                   label("Trusted accounts", "strong"), *names(now["trusted"], "Remove", "Nobody yet"), add_to("trusted", "Trust"))  # fmt: skip
        yield card(label("Blocked accounts", "strong"),
                   label("You and a blocked account can't share with each other, and what you already shared is hidden on both sides until you unblock. No files are deleted, and the other person isn't told. Public links and shared drives still work.", "muted", wrap=True),
                   *names(now["blocked"], "Unblock", "Nobody"), add_to("blocked", "Block"))  # fmt: skip
        yield label("Check the spelling. To keep usernames private, you aren't told if one doesn't exist.", "muted", wrap=True)

    def devices(sessions):
        yield card(row((label("Connect a phone or another device", "strong"), 1), button("Show code", lambda: pair_dialog(page, client), "primary", "phone")),
                   label("Scan a code instead of typing your password. It works once.", "muted", wrap=True))  # fmt: skip
        for s in sessions:
            where = "Connected at home" if s["trusted"] else "Connected from outside"
            note = f"{'App password. ' if s['kind'] == 'app' else ''}{where}, last used {when(s['seen_at'])}"
            line = row(icon_label("sync" if s["kind"] == "app" else "laptop"))
            line.addLayout(col(label(s["device"] + (" (this one)" if s["current"] else "")), label(note, "muted"), gap=2), 1)
            if not s["current"]:
                line.addWidget(button("Remove" if s["kind"] == "app" else "Sign out", lambda i=s["id"]: act(page.panes["devices"], lambda: client.delete(f"/me/sessions/{i}")), "danger"))
            yield line

    def apps(me):
        yield label("Apps that support WebDAV can sync files and back up photos from your phone automatically. Make a separate app password for each one.", wrap=True)
        name = text_input(hint="Photo backup on my phone")
        yield field("What is it for?", name)

        def show(made: dict) -> None:
            page.panes["apps"].show_items(label("Enter these in the app. The password is shown only once.", wrap=True), label("Address", "muted"), copy_row(me["link"] + made["path"]),
                                label("Username", "muted"), copy_row(made["username"]), label("Password", "muted"), copy_row(made["password"]))  # fmt: skip

        yield row(button("Create app password", lambda: page.attempt(lambda: client.post("/me/app-passwords", name=name.text() or "WebDAV app"), show), "primary"), "stretch")

    def newcomers(signups):
        pane = page.panes["people"]
        done = lambda work: act(pane, work, lambda _: changed())  # noqa: E731
        waiting = signups["waiting"]
        if waiting:
            every = button("Decline all", lambda: confirm(page, f"Decline all {len(waiting)}?", "They can't sign in, and would have to ask again.", "Decline all", lambda: done(lambda: client.delete("/admin/signups"))), "danger")
            lines = [row((label("Waiting for approval", "strong"), 1), every if len(waiting) > 2 else None)]
            for w in waiting:
                line = row(avatar_label(w["display_name"]))
                line.addLayout(col(label(w["display_name"], "strong"), label(f"{w['email'] + ', with ' + NAMES[w['provider']] if w['provider'] else w['username']}. Asked {when(w['created_at'])}{', from outside your home' if w['outside'] else ''}", "muted"), gap=2), 1)
                line.addWidget(button("Decline", lambda i=w["id"]: done(lambda: client.delete(f"/admin/signups/{i}")), "danger"))
                line.addWidget(button("Approve", lambda i=w["id"]: done(lambda: client.post(f"/admin/signups/{i}/approve")), "primary"))
                lines.append(line)
            yield card(*lines)

    def new_accounts(signups):
        mode, quota = chooser(SIGNUPS, signups["mode"]), gb_input(signups["quota"])
        about = label("", "muted", wrap=True)
        hint = lambda: about.setText(SIGNUP_HINTS[mode.currentData()])  # noqa: E731
        mode.currentIndexChanged.connect(hint)
        hint()
        save = lambda: act(page.panes["people"], lambda: client.put("/admin/signups", mode=mode.currentData(), quota=quota_bytes(quota.text())))  # noqa: E731
        return card(label("New accounts", "strong"), row(field("Can people create an account?", mode), field("Storage limit for each in GB", quota)), about, row(button("Save", save, "primary"), "stretch"))

    def people(data):
        users, signups = data
        yield from newcomers(signups)
        for u in users:
            pills = [label("Owner", "pill") if u["role"] == "owner" else None, label("Turned off", "pill-bad") if u["disabled"] else None,
                     label("Two-factor", "pill-ok") if u["two_factor"] else None]  # fmt: skip
            used = size_text(u["used"]) + (f" of {size_text(u['quota'])}" if u["quota"] is not None else "")
            seen = f"Last seen {when(u['seen_at'])}" if u["seen_at"] else "Not signed in"
            line = row(avatar_label(u["display_name"]))
            line.addLayout(col(row(label(u["display_name"], "strong"), *pills, "stretch"), label(f"{u['username']}. {used}. {seen}", "muted"), gap=2), 1)
            line.addWidget(button("Manage", lambda u=u: manage_user(page, client, u, me, page.panes["people"].reload)))
            yield line
        yield new_accounts(signups)

    def invites(data):
        rows, standard, me = data  # the address may have changed since the app started
        why = link_note(me)
        if why:
            yield card(row(icon_label("home"), (label(why, wrap=True), 1)))
        for i in rows:
            spent = i["uses"] >= i["max_uses"] or (i["expires_at"] and i["expires_at"] < time.time())
            ends = f"Expires {full_date(i['expires_at'])}" if i["expires_at"] else "Never expires"
            remove = button("Remove", lambda i=i: act(page.panes["invites"], lambda: client.delete(f"/admin/invites/{i['id']}")), "danger")
            yield card(row((label(i["note"] or "Invite", "strong"), 1), label("Used up or expired", "pill") if spent else None, remove),
                       None if spent or not link_ready(me) else copy_row(f"{link_base(me)}/#join={i['code']}", "Copy link"),
                       label(f"Code {i['code']}. Used {i['uses']} of {i['max_uses']}. {ends}.", "muted", wrap=True, select=True))  # fmt: skip
        note, quota, uses, expires = text_input(hint="For example: Grandma"), gb_input(standard["quota"]), text_input("1"), chooser(DAYS, 7)

        def create() -> None:
            body = {"note": note.text(), "quota": quota_bytes(quota.text()), "max_uses": int(number(uses.text()) or 1), "days": expires.currentData()}
            act(page.panes["invites"], lambda: client.post("/admin/invites", **body))

        yield card(label("Invite someone", "strong"), field("Note", note), row(field("Storage limit in GB", quota), field("How many people", uses), field("Expires", expires)),
                   button("Create invite", create, "primary", "plus"))  # fmt: skip

    def general(info):
        name = text_input(info["cloud_name"])
        yield field("Server name", name, "People see this name when they connect, and are asked if it's the right one.")
        yield row(button("Save", lambda: act(page.panes["server"], lambda: client.patch("/admin/settings", name=name.text()), lambda _: changed()), "primary"), "stretch")
        yield label("Your link", "strong")
        yield label("Open it in any browser, or enter it in the desktop app on another computer.", "muted", wrap=True)
        yield copy_row(info["link"])
        if info["fingerprint"]:
            yield label("Certificate fingerprint", "strong")
            yield label("Browsers warn about the certificate at home, because this cloud made it itself. If they show this fingerprint, it's yours.", "muted", wrap=True)
            yield label(info["fingerprint"], wrap=True, select=True)

    def appearance(_):
        modes = QButtonGroup(page)
        line = row(gap=12)
        for mode, text in (("system", "Automatic"), ("light", "Light"), ("dark", "Dark")):
            pick = button(text, partial(window.look_chosen.emit, mode, config["color"]), "theme")
            pick.setIcon(sample(mode))
            pick.setIconSize(QSize(56, 30))
            pick.setCheckable(True)
            pick.setChecked(config["theme"] == mode)
            modes.addButton(pick)
            line.addWidget(pick)
        line.addStretch(1)
        yield label("Light or dark", "strong")
        yield line
        colors = row(gap=4)
        for name, color in theme.COLORS.items():
            pick = icon_button("check", COLOR_NAMES[name], partial(window.look_chosen.emit, config["theme"], name))
            pick.setIcon(dot(color, config["color"] == name))
            pick.setIconSize(QSize(38, 38))
            colors.addWidget(pick)
        own = config["color"] if config["color"] not in theme.COLORS else ""
        if own:
            mine = icon_button("check", "Your own color", lambda: None)
            mine.setIcon(dot(own, True))
            mine.setIconSize(QSize(38, 38))
            colors.addWidget(mine)

        def pick_own() -> None:
            box = QColorDialog(QColor(own or theme.COLORS[config["color"]]), page)
            box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            box.colorSelected.connect(lambda c: window.look_chosen.emit(config["theme"], c.name()))
            box.open()

        colors.addStretch(1)
        yield label("Color", "strong")
        yield colors
        yield row(button("Pick your own", pick_own, icon="palette"), "stretch")
        yield label("Colors are adjusted a little when needed, so that text stays easy to read. This is saved on this computer.", "muted", wrap=True)

    def info(me):
        version = strontium.__version__
        system = {"Darwin": f"macOS {platform.mac_ver()[0]}"}.get(platform.system(), f"{platform.system()} {platform.release()}")
        opens = lambda text, address, icon: button(text, lambda: QDesktopServices.openUrl(QUrl(address)), icon=icon)  # noqa: E731
        yield card(
            label("Strontium Cloud", "heading"), label("Your files. Your hardware. Your cloud.", "muted"),
            fact("Version", version + (" (test version)" if version.startswith("0.") else "")),
            fact("Server", f"{me['cloud_name']}, version {me['version']}" if me.get("version") else me["cloud_name"]),  # older servers don't say
            fact("This computer", f"{system}, {platform.machine()}"),
            label("The app looks for updates at every start.", "muted"),
        )  # fmt: skip
        yield card(
            label("License", "strong"), label("Strontium Cloud is free software with the MIT license. You may use, change and share it, and it comes without any warranty.", wrap=True),
            row(opens("Read the license", f"{PROJECT}/blob/main/LICENSE", "file"), "stretch"),
            label(f"Made with Python {platform.python_version()} and Qt for Python {PySide6.__version__}, which has the LGPL 3 license, and other open source packages with their own licenses.", "muted", wrap=True),
        )  # fmt: skip
        yield row(opens("GitHub", PROJECT, "code"), opens("What's new", f"{PROJECT}/releases", "star"), opens("Report a problem", f"{PROJECT}/issues", "comment"), "stretch")

    def server_address(_):
        yield card(label(me["cloud_name"], "heading"), label(client.home_url, "muted", select=True))
        yield label("The app connects to this server by itself. If you change it, the app first shows the other server's name and asks if it's the right one.", "muted", wrap=True)
        yield row(button("Change server", window.change_wanted.emit, "primary"), "stretch")

    def providers(data):
        yield label("Lets people press Continue with Google or Continue with Microsoft. Someone you approved gets straight in. Someone new waits under People until you approve them.", wrap=True)
        if not data["outside"]:
            yield label("For now the buttons only show on this computer. For other devices, turn on Funnel first: Google and Microsoft don't accept a home network address.", "muted", wrap=True)
        for p in data["providers"]:
            yield provider_setup(p)

    def provider_setup(p):
        pane, how = page.panes["providers"], SETUP[p["id"]]
        name, secret = text_input(p["client_id"]), text_input(password=True, hint="Saved. Leave empty to keep it" if p["on"] else "")
        save = lambda: act(pane, lambda: client.put(f"/admin/providers/{p['id']}", client_id=name.text(), secret=secret.text()))  # noqa: E731
        off = lambda: confirm(  # noqa: E731
            page, f"Turn off {p['name']}?", f"People can't sign in with {p['name']} any more. Those without a password need a new one from you, under People.",
            "Turn off", lambda: act(pane, lambda: client.delete(f"/admin/providers/{p['id']}")),
        )  # fmt: skip
        steps = [f"1. Open {p['name']}'s page and sign in.", *(f"{i}. {text}" for i, text in enumerate(how["steps"], 2))]
        return card(
            row(mark(p["id"]), (label(p["name"], "strong"), 1), label("On" if p["on"] else "Off", "pill-ok" if p["on"] else "pill")),
            label("\n".join(steps), wrap=True), row(button(f"Open {p['name']}'s page", lambda: QDesktopServices.openUrl(QUrl(how["link"])), icon="globe"), "stretch"),
            *(copy_row(a) for a in p["addresses"]), field(how["id"], name), field(how["secret"], secret),
            row(button("Save" if p["on"] else "Check and turn on", save, "primary"), button("Turn off", off, "danger") if p["on"] else None, "stretch"),
        )  # fmt: skip

    def mail(m):
        pane = page.panes["mail"]
        host, port, user = text_input(m.get("host", "smtp.gmail.com")), text_input(str(m.get("port", 587))), text_input(m.get("username", ""))
        password = text_input(password=True, hint="Saved. Leave empty to keep it" if m["on"] else "")
        sender = text_input(m.get("sender", ""), hint="Same as the username")
        port.setFixedWidth(90)

        def save() -> None:
            body = {"host": host.text(), "port": int(number(port.text()) or 0), "username": user.text(), "password": password.text(), "sender": sender.text()}
            page.attempt(lambda: client.put("/admin/mail", **body), done, go)

        def done(_) -> None:
            window.toast("The test email is on its way.")
            pane.reload()

        go = button("Test and save" if m["on"] else "Test and turn on", save, "primary")
        off = button("Turn off", lambda: act(pane, lambda: client.delete("/admin/mail")), "danger") if m["on"] else None
        yield label("Your cloud sends two-factor codes through a mail account of yours. People can then choose email under Password and security.", wrap=True)
        yield card(
            row((label("Mail account", "strong"), 1), label("On" if m["on"] else "Off", "pill-ok" if m["on"] else "pill")),
            label("With Gmail, the username is your Gmail address, and the password is an app password. Google only offers those when 2-Step Verification is on. Your normal password doesn't work.", "muted", wrap=True),
            row(button("Open Google's page for app passwords", lambda: QDesktopServices.openUrl(QUrl("https://myaccount.google.com/apppasswords")), icon="globe"), "stretch"),
            row(field("Mail server (SMTP)", host), field("Port", port)), field("Username", user), field("Password", password), field("Sender address", sender),
            label("A test email goes to the sender address, and nothing is saved unless that works. The password stays on this server and is never shown again.", "muted", wrap=True),
            row(go, off, "stretch"),
        )  # fmt: skip
        if m["used_by"]:
            yield label(f"These people get their codes by email: {', '.join(m['used_by'])}.", "muted", wrap=True)

    def add(group: str, name: str, icon: str, title: str, pane: Pane) -> tuple:
        page.add(name, title, pane)
        return group, name, icon, title

    def get_me():
        return client.get("/me")

    owner = me["role"] == "owner"
    made = [
        add("You", "profile", "user", "Profile", Pane(get_me, account)),
        add("You", "security", "lock", "Password and security", Pane(lambda: (client.get("/me"), client.get("/me/providers")), security)),
        add("You", "sharing", "share", "Sharing", Pane(lambda: (client.get("/me"), client.get("/me/sharing")), sharing)),
        add("You", "devices", "laptop", "Devices", Pane(lambda: client.get("/me/sessions"), devices)),
        add("You", "apps", "phone", "Phone and app sync", Pane(get_me, apps)),
    ]
    if not owner:
        made.append(add("You", "groups", "people", "Groups", groups_pane(client, me)))
    made += [
        add("This app", "appearance", "palette", "Appearance", Pane(None, appearance)),
        add("This app", "sync", "sync", "Sync and photo backup", SyncPane(window)),
    ]
    if config.mode == "client":
        made.append(add("This app", "address", "home", "Server address", Pane(None, server_address)))
    made.append(add("This app", "info", "info", "Info", Pane(get_me, info)))
    if owner:
        made += [
            add("Server", "server", "server", "Name and address", Pane(get_me, general)),
            add("Server", "storage", "disk", "Storage folder", StoragePane(client, page)),
            add("Server", "people", "people", "People", Pane(lambda: (client.get("/admin/users"), client.get("/admin/signups")), people)),
            add("Server", "invites", "plus", "Invites", Pane(lambda: (client.get("/admin/invites"), client.get("/admin/signups"), client.get("/me")), invites)),
            add("Server", "providers", "key", "Google and Microsoft", Pane(lambda: client.get("/admin/providers"), providers)),
            add("Server", "mail", "mail", "Email", Pane(lambda: client.get("/admin/mail"), mail)),
            add("Server", "groups", "people", "Groups", groups_pane(client, me)),
            add("Server", "funnel", "globe", "Funnel", FunnelPane(client, changed)),
        ]
    return made


def choose_storage(parent: Attempts, client, begun: Callable[[], None]) -> None:
    """Pick a folder on the server's computer, show what will happen, and start moving everything there."""
    headers = {"X-Strontium": "1"}  # needed while there is no owner account yet
    folder = QFileDialog.getExistingDirectory(parent, "Choose where the server stores everything", str(Path.home()))
    if not folder:
        return

    def ask_first(plan: dict) -> None:
        text = f"{size_text(plan['size'])} is copied to {plan['target']} and checked. The cloud restarts at the end, so let running uploads finish first."
        move = lambda: parent.attempt(lambda: client.send("POST", "/api/storage/move", json={"folder": folder}, headers=headers), lambda _: begun())  # noqa: E731
        confirm(parent, "Move everything there?", text, "Move", move)

    parent.attempt(lambda: client.send("POST", "/api/storage/check", json={"folder": folder}, headers=headers).json(), ask_first)


class StoragePane(Pane):
    def __init__(self, client, page: SettingsPage):
        super().__init__(self._ask, self._draw)
        self.client, self.page, self.moving = client, page, False
        self.poll = QTimer(self, interval=700, singleShot=True)
        self.poll.timeout.connect(self.reload)

    def _ask(self) -> dict | None:
        try:
            return self.client.get("/storage")
        except ApiError as e:
            if self.moving and e.status == 0:
                return None  # the server is restarting
            raise

    def _begun(self) -> None:
        self.moving = True
        self.reload()

    def _draw(self, s: dict | None):
        busy = s is None or s["state"] in ("copying", "finishing")
        if busy and self.isVisible():
            self.poll.start()
        if s is None:
            yield card(label("Restarting with the new folder", "strong"), label("This takes a moment.", "muted"))
            return
        yield card(label("Current folder", "strong"), label(s["path"], wrap=True, select=True),
                   label(f"All uploaded files, versions and the database with accounts are in here. {size_text(s['size'])} used, {size_text(s['free'])} free on this disk.", "muted", wrap=True))  # fmt: skip
        if s["state"] == "error":
            yield label(s["message"], "error", wrap=True)
        if s["state"] == "done" and self.moving:
            yield label("Everything was moved and checked.", wrap=True)
        if busy:
            bar = QProgressBar()
            bar.setTextVisible(False)
            bar.setValue(int(100 * s["done"] / max(1, s["total"])))
            stop = button("Stop", lambda: self.page.attempt(lambda: self.client.post("/storage/cancel")))
            yield card(label("Copying and checking your files", "strong"), bar,
                       label(f"To {s['target']}. You can keep using your cloud. At the end it restarts, which takes a moment.", "muted", wrap=True), row(stop, "stretch"))  # fmt: skip
            return
        if s["fixed"]:
            yield label("This folder was set with --data when the server was started, so change it there.", "muted", wrap=True)
        elif s["here"]:
            yield card(label("Move to another folder or disk", "strong"),
                       label("Everything is copied and checked first. The old folder stays until you delete it.", "muted", wrap=True),
                       row(button("Choose a folder", lambda: choose_storage(self.page, self.client, self._begun), "primary", "folder"), "stretch"))  # fmt: skip
        else:
            yield label("To move everything to another folder or disk, open this page on the server's own computer.", "muted", wrap=True)
        for old in s["old"]:
            text = f"The files and the database in {old['path']} are deleted for good. Your cloud goes on with {s['path']}."
            delete = partial(self.page.attempt, partial(self.client.post, "/storage/delete-old", folder=old["path"]), lambda _: self.reload())
            yield card(label("Old copy", "strong"), label(old["path"], wrap=True, select=True),
                       label(f"{size_text(old['size'])}. It isn't used any more. Look around in your cloud before you delete it.", "muted", wrap=True),
                       row(button("Delete the old copy", partial(confirm, self.page, "Delete the old copy?", text, "Delete for good", delete), "danger"), "stretch") if s["here"] else None)  # fmt: skip


class SyncPane(Pane):
    """window owns the background threads. This only starts them and shows how they are doing."""

    def __init__(self, window):
        super().__init__(None, self._draw)
        self.window_ = window
        self.many = False
        self.status, self.photo_status = label(), label()
        window.sync_changed.connect(self._update)

    def _draw(self, _):
        window, config, draw = self.window_, self.window_.config, self.reload
        self.many = window.sync_state[0] == "many_deletes"
        folder = config["sync_folder"]

        def choose_folder() -> None:
            path = QFileDialog.getExistingDirectory(self, "Choose the folder to keep in sync", folder or str(Path.home()))
            if path:
                config.set(sync_folder=path, sync_on=True)
                window.start_sync()
                draw()

        def toggle_sync() -> None:
            config.set(sync_on=not config["sync_on"])
            window.start_sync()
            draw()

        on = config["sync_on"] and bool(folder)
        parts = [row((label("Sync a folder with My files", "strong"), 1), label("On" if on else "Off", "pill-ok" if on else "pill")),
                 label("Changes on this computer and in the cloud are copied both ways. If a file changed in both places, both versions are kept.", "muted", wrap=True)]  # fmt: skip
        if folder:
            parts += [Elided(folder), row(button("Stop" if on else "Start", toggle_sync, "" if on else "primary"), button("Change folder", choose_folder), "stretch")]
        else:
            parts.append(row(button("Choose a folder", choose_folder, "primary"), "stretch"))
        self.status, self.photo_status = label("", "muted", wrap=True), label("", "muted", wrap=True)
        parts.append(self.status)
        if self.many:
            parts.append(row(button("Delete them everywhere", window.confirm_deletes, "danger"), "stretch"))
        yield card(*parts)

        def add_photos() -> None:
            path = QFileDialog.getExistingDirectory(self, "Choose a folder with photos", str(Path.home() / "Pictures"))
            if path and path not in config["photo_folders"]:
                config.set(photo_folders=[*config["photo_folders"], path], photos_on=True)
                window.start_photos()
                draw()

        def drop(path: str) -> None:
            left = [p for p in config["photo_folders"] if p != path]
            config.set(photo_folders=left, photos_on=bool(left))
            window.start_photos()
            draw()

        photos = [label("Photo backup", "strong"), label("New photos and videos are copied to Photos in My files, sorted by month. Nothing is deleted from this computer.", "muted", wrap=True)]
        for path in config["photo_folders"]:
            photos.append(row((Elided(path), 1), icon_button("close", "Stop backing up this folder", lambda p=path: drop(p))))
        photos += [self.photo_status, row(button("Add a folder", add_photos, "" if config["photo_folders"] else "primary"), "stretch")]
        yield card(*photos)
        self._update()

    def _update(self) -> None:
        window, config = self.window_, self.window_.config
        code, text, problems = window.sync_state
        if self.many != (code == "many_deletes"):
            self.reload()
            return
        self.status.setText("\n".join([text, *problems[:8]]) if config["sync_on"] else "")
        self.photo_status.setText(window.photo_state[1] if config["photos_on"] else "")
        for line in (self.status, self.photo_status):
            line.setVisible(bool(line.text()))
