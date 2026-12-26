// Sharing, profile, and the owner's pages.
import { api, del, get, patch, post, put } from "./api.js";
import {
  ask, attempt, avatar, button, check, choose, confirm, copyText, dialog, el, field, fullDate, icon, iconButton, size, toast, when,
} from "./ui.js";

const ROLES = [["viewer", "Can view"], ["commenter", "Can comment"], ["editor", "Can edit"]];
const DAYS = [["", "Never expires"], ["1", "1 day"], ["7", "1 week"], ["30", "30 days"], ["365", "1 year"]];
const days = (value) => (value ? Number(value) : null);
const GB = 1e9;

export async function qrImage(text) {
  const blob = await (await api("POST", "/qr", { text }, { raw: true })).blob();
  return el("img", { class: "qr", src: URL.createObjectURL(blob), alt: "QR code" });
}
const copyRow = (text, label = "Copy") => el("div", { class: "row" }, el("div", { class: "code grow" }, text), button(label, () => copyText(text), "", "copy"));

/** The address other people should use: Funnel when it's on, else the home network. */
export const linkBase = (me) => (me.funnel_access === "anyone" && me.funnel_url) || me.link;

function tabs(entries, first = 0) {
  const bar = el("div", { class: "tabs", role: "tablist" }), pane = el("div", { class: "col" });
  const show = async (i) => {
    [...bar.children].forEach((b, n) => { b.classList.toggle("on", n === i); b.setAttribute("aria-selected", n === i); });
    pane.replaceChildren(el("p", { class: "muted" }, "Loading…"));
    const content = await attempt(() => entries[i][1](() => show(i)));
    if (bar.children[i].classList.contains("on")) pane.replaceChildren(...[content].flat(Infinity).filter(Boolean));
  };
  entries.forEach(([label], i) => bar.append(el("button", { type: "button", role: "tab", onclick: () => show(i) }, label)));
  show(first);
  return [bar, pane];
}

// ---- sharing ---------------------------------------------------------------

export function shareDialog(node, me, onclose) {
  const people = async (reload) => {
    const [info, who] = await Promise.all([get(`/nodes/${node.id}/sharing`), get("/people")]);
    const error = el("p", { class: "error small" });
    const options = [["", "Choose a person or group"], ...who.groups.map((g) => [`g${g.id}`, `${g.name} (group)`]),
      ...who.users.filter((u) => u.id !== me.id).map((u) => [`u${u.id}`, `${u.display_name} (${u.username})`])];
    const target = choose(options, ""), role = choose(ROLES, "viewer");
    target.className = "grow";
    const share = button("Share", () => attempt(async () => {
      if (!target.value) throw new Error("Choose who to share with.");
      const id = target.value.slice(1);
      await post(`/nodes/${node.id}/shares`, { role: role.value, [target.value[0] === "g" ? "group_id" : "user_id"]: id });
      reload();
    }, error), "primary");
    return [
      el("div", { class: "row wrap" }, target, role, share), error,
      el("h3", {}, "Who has access"),
      el("div", { class: "row" }, icon("lock"), el("span", { class: "grow" }, info.owner), el("span", { class: "muted" }, "Owner")),
      info.shares.map((s) => el("div", { class: "row" }, icon(s.kind === "group" ? "people" : s.via_key ? "key" : "share"),
        el("div", { class: "grow" }, el("div", { class: "cut" }, s.name),
          el("div", { class: "muted small" }, [s.via_key && "Joined with a key", s.expires_at && `until ${when(s.expires_at)}`, s.inherited_from && `Through the folder “${s.inherited_from}”`].filter(Boolean).join(", "))),
        el("span", { class: "muted" }, ROLES.find((r) => r[0] === s.role)[1]),
        !s.inherited_from && iconButton("close", `Remove ${s.name}`, () => attempt(async () => { await del(`/shares/${s.id}`); reload(); })))),
    ];
  };
  const keys = async (reload) => {
    const info = await get(`/nodes/${node.id}/sharing`);
    const role = choose(ROLES, "viewer"), expiry = choose(DAYS, "7"), uses = el("input", { type: "number", min: 1, placeholder: "No limit" });
    const error = el("p", { class: "error small" });
    return [
      el("p", { class: "muted" }, "Someone with an account on this cloud enters the key to get access. When a key expires or you cancel it, everyone who used it loses access."),
      info.keys.map((k) => el("div", { class: "card" }, copyRow(k.code),
        el("div", { class: "row muted small" }, el("span", { class: "grow" },
          `${ROLES.find((r) => r[0] === k.role)[1]}. Used ${k.uses}${k.max_uses ? ` of ${k.max_uses}` : ""} times. ${k.expires_at ? `Expires ${fullDate(k.expires_at)}` : "Never expires"}.`),
        button("Cancel key", () => attempt(async () => { await del(`/keys/${k.id}`); reload(); }), "danger")))),
      el("div", { class: "card" }, el("h3", {}, "New key"),
        el("div", { class: "row wrap" }, field("Access", role), field("Expires", expiry), field("How many people", uses)), error,
        button("Create key", () => attempt(async () => {
          await post(`/nodes/${node.id}/keys`, { role: role.value, days: days(expiry.value), max_uses: uses.value ? Number(uses.value) : null });
          reload();
        }, error), "primary", "key")),
    ];
  };
  const links = async (reload) => {
    const info = await get(`/nodes/${node.id}/sharing`);
    const expiry = choose(DAYS, "30"), password = el("input", { type: "text", placeholder: "No password", autocomplete: "off" }), error = el("p", { class: "error small" });
    return [
      el("p", { class: "muted" }, "Anyone with the link can view and download, without an account."),
      !info.links_work_outside && el("div", { class: "card" }, el("div", { class: "row" }, icon("home"),
        "Links only work on your home network right now. The owner can open them to everyone under Funnel.")),
      info.links.map((l) => el("div", { class: "card" }, copyRow(linkBase(me) + l.path),
        el("div", { class: "row muted small" }, el("span", { class: "grow" },
          `${l.has_password ? "Password protected. " : ""}Opened ${l.views} times. ${l.expires_at ? `Expires ${fullDate(l.expires_at)}` : "Never expires"}.`),
        button("Remove link", () => attempt(async () => { await del(`/links/${l.id}`); reload(); }), "danger")))),
      el("div", { class: "card" }, el("h3", {}, "New link"), el("div", { class: "row wrap" }, field("Password", password), field("Expires", expiry)), error,
        button("Create link", () => attempt(async () => {
          const made = await post(`/nodes/${node.id}/links`, { password: password.value, days: days(expiry.value) });
          await copyText(linkBase(me) + made.path);
          reload();
        }, error), "primary", "link")),
    ];
  };
  dialog(`Share “${node.name}”`, tabs([["People", people], ["Share key", keys], ["Public link", links]]), { onclose });
}

export function driveDialog(drive, me, onclose) {
  const roles = [...ROLES, ["manager", "Manager"]];
  const box = el("div", { class: "col" });
  const canEdit = drive.role === "manager";
  const draw = () => attempt(async () => {
    const [members, who] = await Promise.all([get(`/drives/${drive.id}/members`), get("/people")]);
    const set = (id, role) => attempt(async () => { await put(`/drives/${drive.id}/members/${id}`, { role }); await draw(); });
    const rest = who.users.filter((u) => !members.some((m) => m.id === u.id));
    box.replaceChildren(
      ...members.map((m) => el("div", { class: "row" }, avatar(m), el("span", { class: "grow cut" }, m.display_name),
        canEdit ? choose([...roles, ["none", "Remove"]], m.role, (v) => set(m.id, v)) : el("span", { class: "muted" }, roles.find((r) => r[0] === m.role)[1]))),
      canEdit && rest.length ? field("Add someone", choose([["", "Choose a person"], ...rest.map((u) => [u.id, u.display_name])], "", (v) => v && set(v, "editor"))) : "",
    );
  });
  draw();
  dialog(`Members of ${drive.name}`, box, { onclose });
}

// ---- profile ---------------------------------------------------------------

export function profileDialog(me, refresh, first = 0) {
  const account = async () => {
    const name = el("input", { value: me.display_name, maxLength: 80 });
    const file = el("input", { type: "file", accept: "image/*", hidden: true, onchange: () => attempt(async () => {
      const form = new FormData();
      form.append("file", file.files[0]);
      await api("PUT", "/me/avatar", form);
      await refresh();
      toast("Picture changed");
    }) });
    return [
      el("div", { class: "row" }, avatar(me), el("div", { class: "grow" }, el("strong", {}, me.display_name), el("div", { class: "muted small" }, me.username)),
        button("Change picture", () => file.click()), file),
      field("Name", name),
      button("Save name", () => attempt(async () => { await patch("/me", { display_name: name.value }); await refresh(); toast("Saved"); }), "primary"),
      el("div", { class: "muted" }, `${size(me.used)} used${me.quota === null ? "" : ` of ${size(me.quota)}`}`),
    ];
  };
  const security = async (reload) => {
    const now = await get("/me"), old = el("input", { type: "password", autocomplete: "current-password" }), fresh = el("input", { type: "password", autocomplete: "new-password" });
    const error = el("p", { class: "error small" });
    return [
      el("div", { class: "card" }, el("div", { class: "row" }, el("h3", { class: "grow" }, "Two-factor login"), el("span", { class: `pill ${now.two_factor ? "ok" : "warn"}` }, now.two_factor ? "On" : "Off")),
        el("p", { class: "muted" }, "Signing in also asks for a code from an authenticator app on your phone."),
        now.two_factor
          ? button("Turn off", async () => {
            const password = await ask("Turn off two-factor login", "Your password", "", "Turn off", "password");
            if (password) await attempt(async () => { await post("/me/2fa/off", { password }); reload(); });
          }, "danger")
          : button("Turn on", async () => {
            const password = await ask("Turn on two-factor login", "Your password", "", "Continue", "password");
            if (password) await attempt(async () => { await twoFactorSetup(await post("/me/2fa/start", { password })); reload(); });
          }, "primary")),
      el("div", { class: "card" }, el("h3", {}, "Change password"), field("Current password", old), field("New password", fresh, "At least 10 characters. Your other devices are signed out."), error,
        button("Change password", () => attempt(async () => { await post("/me/password", { old: old.value, new: fresh.value }); old.value = fresh.value = ""; toast("Password changed"); }, error))),
    ];
  };
  const devices = async (reload) => {
    const sessions = await get("/me/sessions");
    return [
      el("div", { class: "card" }, el("div", { class: "row" }, el("div", { class: "grow" }, el("h3", {}, "Connect a phone or another device"), el("p", { class: "muted" }, "Scan a code instead of typing your password. It works once.")),
        button("Show code", () => attempt(() => pairDialog(me)), "primary", "phone"))),
      sessions.map((s) => el("div", { class: "row" }, icon(s.kind === "app" ? "sync" : "laptop"),
        el("div", { class: "grow" }, el("div", { class: "cut" }, s.device, s.current && " (this one)"), el("div", { class: "muted small" }, `${s.kind === "app" ? "App password. " : ""}${s.trusted ? "Connected at home" : "Connected from outside"}, last used ${when(s.seen_at)}`)),
        !s.current && button(s.kind === "app" ? "Remove" : "Sign out", () => attempt(async () => { await del(`/me/sessions/${s.id}`); reload(); }), "danger"))),
    ];
  };
  const apps = async () => {
    const name = el("input", { placeholder: "Photo backup on my phone" }), out = el("div", { class: "col" });
    return [
      el("p", {}, "Apps that support WebDAV can sync files and back up photos automatically. Make a separate app password for each one."),
      field("What is it for?", name),
      button("Create app password", () => attempt(async () => {
        const made = await post("/me/app-passwords", { name: name.value || "WebDAV app" });
        out.replaceChildren(el("div", { class: "card" }, el("p", {}, "Enter these in the app. The password is shown only once."),
          el("div", { class: "muted small" }, "Address"), copyRow(me.link + made.path), el("div", { class: "muted small" }, "Username"), copyRow(made.username), el("div", { class: "muted small" }, "Password"), copyRow(made.password)));
      }), "primary"), out,
    ];
  };
  dialog("Your account", tabs([["Profile", account], ["Security", security], ["Devices", devices], ["Phone and app sync", apps]], first), { wide: true });
}

async function twoFactorSetup({ secret, uri }) {
  const code = el("input", { inputMode: "numeric", autocomplete: "one-time-code", maxLength: 7 }), error = el("p", { class: "error small" });
  const image = await qrImage(uri);
  await new Promise((resolve) => {
    const box = dialog("Turn on two-factor login", [
      el("p", {}, "Scan this with an authenticator app such as Google Authenticator, Aegis or 1Password. Then enter the code it shows."),
      image, el("div", { class: "muted small" }, "Or type this secret into the app"), copyRow(secret), field("Code from the app", code), error,
    ], { footer: [button("Turn on", () => attempt(async () => {
      const { recovery_codes: codes } = await post("/me/2fa/confirm", { code: code.value });
      box.querySelector(".body").replaceChildren(el("p", {}, "Two-factor login is on. Keep these recovery codes somewhere safe. Each one works once if you lose your phone."), copyRow(codes.join("\n")));
      box.querySelector("footer").replaceChildren(button("Done", () => box.close(), "primary"));
    }, error), "primary")], onclose: resolve });
  });
}

export async function pairDialog(me) {
  const made = await post("/me/pair"), url = me.link + made.path;
  dialog("Connect a phone", [
    el("p", {}, "Scan this with the camera of your phone. It opens Strontium Cloud already signed in to your account."), await qrImage(url), copyRow(url),
    el("p", { class: "muted small" }, `Works once, for ${made.minutes} minutes. Don't send it to anyone else.`,
      me.funnel_url ? "" : " Your phone must be on the home network. It will warn about the certificate the first time, because the home computer made it itself."),
  ]);
}

export function groupsPane(me) {
  return async (reload) => {
    const { users, groups } = await get("/people");
    const edit = (group) => {
      const name = el("input", { value: group?.name || "" }), error = el("p", { class: "error small" });
      const picks = users.map((u) => [u.id, el("input", { type: "checkbox", checked: group?.members.includes(u.id) }), u.display_name]);
      const box = dialog(group ? "Edit group" : "New group", [field("Name", name), el("h3", {}, "Members"), picks.map(([, input, label]) => check(label, input)), error], {
        footer: [button("Save", () => attempt(async () => {
          const body = { name: name.value, members: picks.filter((p) => p[1].checked).map((p) => p[0]) };
          await (group ? put(`/groups/${group.id}`, body) : post("/groups", body));
          box.close();
          reload();
        }, error), "primary")],
      });
    };
    return [
      el("p", { class: "muted" }, "Share with a whole group at once, such as your family or a class."),
      groups.map((g) => el("div", { class: "row" }, icon("people"), el("div", { class: "grow" }, g.name, el("div", { class: "muted small" }, users.filter((u) => g.members.includes(u.id)).map((u) => u.display_name).join(", ") || "Nobody yet")),
        (me.role === "owner" || g.created_by === me.id) && [button("Edit", () => edit(g)), button("Delete", async () => {
          if (await confirm(`Delete the group ${g.name}?`, "Its members lose access to everything shared with the group.", "Delete")) await attempt(async () => { await del(`/groups/${g.id}`); reload(); });
        }, "danger")])),
      button("New group", () => edit(null), "primary", "plus"),
    ];
  };
}

// ---- owner -----------------------------------------------------------------

export function adminDialog(me, refresh, first = 0) {
  const people = async (reload) => (await get("/admin/users")).map((u) => el("div", { class: "row" }, avatar(u),
    el("div", { class: "grow" }, el("div", { class: "row" }, el("strong", { class: "cut" }, u.display_name), u.role === "owner" && el("span", { class: "pill" }, "Owner"),
      u.disabled && el("span", { class: "pill bad" }, "Turned off"), u.two_factor && el("span", { class: "pill ok" }, "Two-factor")),
    el("div", { class: "muted small" }, `${u.username}. ${size(u.used)}${u.quota === null ? "" : ` of ${size(u.quota)}`}. ${u.seen_at ? `Last seen ${when(u.seen_at)}` : "Not signed in"}`)),
    button("Manage", () => manageUser(u, me, reload))));

  const invites = async (reload) => {
    const list = await get("/admin/invites"), note = el("input", { placeholder: "For example: Grandma" }), quota = el("input", { type: "number", min: 0, placeholder: "No limit" });
    const uses = el("input", { type: "number", min: 1, max: 100, value: "1" }), expiry = choose(DAYS, "7"), error = el("p", { class: "error small" });
    return [
      list.map((i) => {
        const spent = i.uses >= i.max_uses || (i.expires_at && i.expires_at < Date.now() / 1000);
        return el("div", { class: "card" }, el("div", { class: "row" }, el("strong", { class: "grow" }, i.note || "Invite"), spent && el("span", { class: "pill" }, "Used up or expired"),
          button("Remove", () => attempt(async () => { await del(`/admin/invites/${i.id}`); reload(); }), "danger")),
        !spent && copyRow(`${linkBase(me)}/#join=${i.code}`, "Copy link"),
        el("div", { class: "muted small" }, `Code ${i.code}. Used ${i.uses} of ${i.max_uses}. ${i.expires_at ? `Expires ${fullDate(i.expires_at)}` : "Never expires"}.`));
      }),
      el("div", { class: "card" }, el("h3", {}, "Invite someone"), field("Note", note), el("div", { class: "row wrap" }, field("Storage limit in GB", quota), field("How many people", uses), field("Expires", expiry)), error,
        button("Create invite", () => attempt(async () => {
          await post("/admin/invites", { note: note.value, quota: quota.value ? Number(quota.value) * GB : null, max_uses: Number(uses.value) || 1, days: days(expiry.value) });
          reload();
        }, error), "primary", "plus")),
    ];
  };
  const cloudName = async () => {
    const name = el("input", { value: me.cloud_name, maxLength: 60 });
    return [field("Name of this cloud", name), button("Save", () => attempt(async () => { await patch("/admin/settings", { name: name.value }); await refresh(); toast("Saved"); }), "primary"),
      el("h3", {}, "Your link"), el("p", { class: "muted" }, "Open it in any browser, or enter it in the desktop app."), copyRow(me.link),
      me.fingerprint && [el("h3", {}, "Certificate fingerprint"), el("p", { class: "muted" }, "Browsers warn about the certificate at home, because this cloud made it itself. If they show this fingerprint, it's yours."), el("p", { class: "small" }, me.fingerprint)]];
  };
  dialog("Manage this cloud", tabs([["People", people], ["Invites", invites], ["Groups", groupsPane(me)], ["Funnel", funnelPane(refresh)], ["General", cloudName]], first), { wide: true, onclose: refresh });
}

function manageUser(u, me, reload) {
  const quota = el("input", { type: "number", min: 0, placeholder: "No limit", value: u.quota === null ? "" : String(u.quota / GB) }), own = u.id === me.id;
  const change = (body, text) => attempt(async () => { const result = await patch(`/admin/users/${u.id}`, body); toast(text); reload(); return result; });
  const box = dialog(u.display_name, [
    el("div", { class: "row" }, el("div", { class: "grow" }, field("Storage limit in GB", quota)), button("Save", () => change({ set_quota: true, quota: quota.value ? Number(quota.value) * GB : null }, "Saved"), "primary")),
    !own && [
      el("div", { class: "row" }, el("div", { class: "grow" }, el("h3", {}, "Password"), el("p", { class: "muted" }, "Makes a temporary one and signs them out.")), button("Reset", async () => {
        const result = await change({ reset_password: true }, "Password reset");
        if (result) dialog("Temporary password", [el("p", {}, `Give this to ${u.display_name}. They can change it under Security.`), copyRow(result.temporary_password)]);
      })),
      u.two_factor && el("div", { class: "row" }, el("div", { class: "grow" }, el("h3", {}, "Two-factor login"), el("p", { class: "muted" }, "Turn it off if they lost their phone.")), button("Turn off", () => change({ reset_2fa: true }, "Two-factor login turned off"))),
      el("div", { class: "row" }, el("div", { class: "grow" }, el("h3", {}, "Access"), el("p", { class: "muted" }, u.disabled ? "This person can't sign in. Their files are kept." : "Signs them out and keeps their files.")),
        button(u.disabled ? "Turn on" : "Turn off", () => { change({ disabled: !u.disabled }, "Saved"); box.close(); })),
      el("div", { class: "row" }, el("div", { class: "grow" }, el("h3", {}, "Delete account"), el("p", { class: "muted" }, "Deletes everything in their private drive for good.")), button("Delete", async () => {
        if (await confirm(`Delete ${u.display_name}?`, `This deletes the account and ${size(u.used)} of files. It can't be undone.`, "Delete for good")) {
          await attempt(async () => { await del(`/admin/users/${u.id}`); box.close(); reload(); });
        }
      }, "danger")),
    ],
  ]);
}

function funnelPane(refresh) {
  const ACCESS = [["home", "home", "Home network only", "Funnel is off. Nothing is reachable from outside."],
    ["devices", "laptop", "My devices", "Devices that signed in at home, or were connected with a code, work anywhere. Nobody else gets in."],
    ["anyone", "globe", "Anyone I share with", "People can sign in from anywhere, and public links work for everyone."]];
  return async () => {
    let f = await get("/admin/funnel"), timer = null;
    const state = el("div", { class: "card" }), form = el("div", { class: "col" }), pane = el("div", { class: "col" }, state, form);
    let access = f.access, provider = f.provider;
    const status = () => {
      const label = { off: "Off", starting: "Starting", on: "On", error: "Problem" }[f.state];
      state.replaceChildren(el("div", { class: "row" }, icon("globe"), el("h3", { class: "grow" }, "Funnel"), el("span", { class: `pill ${{ on: "ok", error: "bad", starting: "warn" }[f.state] || ""}` }, label)),
        f.url ? copyRow(f.url) : el("p", { class: "muted" }, f.message || (f.state === "starting" ? "Opening the tunnel…" : "Your cloud can only be reached on the home network.")));
      clearTimeout(timer);
      if (f.state !== "off" && f.state !== "on" || (f.state === "on" && !f.url)) timer = setTimeout(async () => {
        if (!pane.isConnected) return;
        f = { ...f, ...(await get("/admin/funnel").catch(() => ({}))) };
        status();
        if (f.state === "on") refresh();
      }, 1500);
    };
    const draw = () => {
      const card = (on, inner, pick) => el("label", { class: `card ${on ? "on" : ""}` }, el("div", { class: "row" }, el("input", { type: "radio", checked: on, onchange: pick, name: pick.name }), inner));
      const p = f.providers.find((x) => x.id === provider), error = el("p", { class: "error small" });
      const url = el("input", { value: provider === f.provider ? f.custom_url : "", placeholder: "https://cloud.example.com" });
      const token = el("input", { type: "password", autocomplete: "off", placeholder: provider === f.provider && f.has_token ? "Saved. Leave empty to keep it" : "" });
      const need2fa = el("input", { type: "checkbox", checked: f.outside_needs_2fa });
      form.replaceChildren(...[
        el("h3", {}, "Who can reach your cloud?"),
        ACCESS.map(([id, iconName, title, text]) => card(access === id, [icon(iconName), el("div", {}, el("strong", {}, title), el("div", { class: "muted small" }, text))], function access_() { access = id; draw(); })),
        access !== "home" && [
          el("h3", {}, "Which tunnel should it use?"),
          f.providers.map((x) => card(provider === x.id, el("div", {}, el("strong", {}, x.name, " "), !x.installed && el("span", { class: "pill warn" }, "Not installed"), el("div", { class: "muted small" }, x.about)), function provider_() { provider = x.id; draw(); })),
          !p.installed && el("p", {}, `Install ${p.name} on the home computer first: `, el("a", { href: p.install, target: "_blank", rel: "noreferrer" }, p.install)),
          ["cloudflare", "custom"].includes(provider) && field("Public address", url, provider === "custom" ? `Point your tunnel at http://localhost:${f.local_port}` : `In the Cloudflare dashboard, point this hostname at http://localhost:${f.local_port}`),
          provider === "ngrok" && field("Your ngrok address (optional)", url),
          provider === "cloudflare" && field("Tunnel token", token),
          provider === "ngrok" && field("ngrok authtoken", token, "Leave it empty if ngrok is already signed in on the home computer."),
          access === "anyone" && check([el("strong", {}, "Require two-factor login from outside"), el("div", { class: "muted small" }, "People without it can only sign in at home or with a device code.")], need2fa),
        ],
        error,
        button("Apply", () => attempt(async () => {
          f = await put("/admin/funnel", { provider, access, url: ["cloudflare", "custom", "ngrok"].includes(provider) ? url.value : "", token: token.value || null, outside_needs_2fa: need2fa.checked });
          status();
          draw();
          refresh();
        }, error), "primary"),
      ].flat(3).filter(Boolean));
    };
    status();
    draw();
    return pane;
  };
}
