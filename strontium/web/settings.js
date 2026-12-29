// The settings page. Each section returns what goes on the page when it is opened.
import { api, del, get, patch, post, put } from "./api.js";
import { addPerson, copyRow, days, DAYS, GB, linkBase, linkNote, linkReady, pairDialog, qrImage } from "./dialogs.js";
import { goTo, logo } from "./providers.js";
import { addDownload } from "./transfers.js";
import { ask, attempt, avatar, button, check, choose, confirm, dialog, el, field, fullDate, icon, iconButton, size, toast, when } from "./ui.js";

const theme = window.strontiumTheme;

function appearance(reload) {
  const mode = (id, label, sample) => el("button", { type: "button", class: theme.mode === id ? "on" : "", "aria-pressed": theme.mode === id, onclick: () => { theme.set({ mode: id }); reload(); } }, el("div", { class: `sample ${sample}` }, el("i"), el("span")), label);
  const names = { green: "Green", blue: "Blue", violet: "Violet", red: "Red", orange: "Orange", slate: "Slate" }, own = !(theme.color in theme.COLORS);
  const dots = Object.entries(theme.COLORS).map(([id, color]) => {
    const dot = el("button", { type: "button", class: theme.color === id ? "on" : "", title: names[id], "aria-label": names[id], "aria-pressed": theme.color === id, onclick: () => { theme.set({ color: id }); reload(); } }, theme.color === id && icon("check"));
    dot.style.background = color;
    return dot;
  });
  const input = el("input", { type: "color", value: own ? theme.color : theme.COLORS[theme.color], "aria-label": "Your own color", oninput: () => theme.set({ color: input.value }), onchange: () => reload() });
  return [
    el("h3", {}, "Light or dark"), el("div", { class: "themes" }, mode("system", "Automatic", "half"), mode("light", "Light", ""), mode("dark", "Dark", "dark")),
    el("h3", {}, "Color"), el("div", { class: "colors" }, dots, el("label", {}, input, own ? "Your own color" : "Pick your own")),
    el("p", { class: "muted" }, "Colors are adjusted a little when needed, so that text stays easy to read. This is saved in this browser."),
  ];
}

function storage() {
  const box = el("div", { class: "col" });
  let timer, moving = false;
  const bar = (s) => { const fill = el("i"); fill.style.width = `${Math.round((100 * s.done) / Math.max(1, s.total))}%`; return el("div", { class: "meter" }, fill); };
  const draw = (s) => {
    const path = el("input", { placeholder: "/Volumes/My disk", "aria-label": "New folder" }), error = el("p", { class: "error small" });
    const busy = s.state === "copying" || s.state === "finishing";
    box.replaceChildren(...[
      el("div", { class: "card" }, el("h3", {}, "Current folder"), el("div", { class: "code" }, s.path), el("p", { class: "muted" }, `All uploaded files, versions and the database with accounts are in here. ${size(s.size)} used, ${size(s.free)} free on this disk.`)),
      s.state === "error" && el("p", { class: "error" }, s.message), s.state === "done" && moving && el("p", {}, "Everything was moved and checked."),
      busy && el("div", { class: "card" }, el("h3", {}, s.state === "copying" ? "Copying and checking your files" : "Restarting with the new folder"), bar(s), el("p", { class: "muted" }, `To ${s.target}. You can keep using your cloud. At the end it restarts, which takes a moment.`),
        s.state === "copying" && button("Stop", () => attempt(() => post("/storage/cancel")))),
      !busy && s.here && !s.fixed && el("div", { class: "card" }, el("h3", {}, "Move to another folder or disk"),
        el("p", { class: "muted" }, "Enter the whole path of a folder on this computer. Everything is copied and checked first. The old folder stays until you delete it."), path, error,
        button("Move", () => attempt(async () => {
          const plan = await post("/storage/check", { folder: path.value });
          if (!(await confirm("Move everything?", `${size(plan.size)} is copied to ${plan.target}. The cloud restarts at the end, so let running uploads finish first.`, "Move", "primary"))) return;
          await post("/storage/move", { folder: path.value });
          moving = true;
          load();
        }, error), "primary")),
      !s.here && el("p", { class: "muted" }, "To move everything to another folder or disk, open this page on the server's own computer."),
      s.fixed && el("p", { class: "muted" }, "This folder was set with --data when the server was started, so change it there."),
      !busy && s.old.map((o) => el("div", { class: "card" }, el("h3", {}, "Old copy"), el("div", { class: "code" }, o.path), el("p", { class: "muted" }, `${size(o.size)}. It isn't used any more. Look around in your cloud before you delete it.`),
        s.here && button("Delete the old copy", async () => {
          if (await confirm("Delete the old copy?", `The files and the database in ${o.path} are deleted for good. Your cloud goes on with ${s.path}.`, "Delete for good")) await attempt(async () => { await post("/storage/delete-old", { folder: o.path }); load(); });
        }, "danger"))),
    ].flat().filter(Boolean));
    clearTimeout(timer);
    if (busy) timer = setTimeout(() => box.isConnected && load(), 700);
  };
  const load = async () => {
    try { draw(await get("/storage")); } catch (e) { if (moving) setTimeout(load, 700); else throw e; } // it is restarting
  };
  return load().then(() => box);
}

const PROJECT = "https://github.com/khacboong/Strontium-Cloud";

const info = (me) => () => {
  const link = (text, to) => el("a", { href: to, target: "_blank", rel: "noopener" }, text);
  return [
    el("div", { class: "card" }, el("h3", {}, "Strontium Cloud"), el("p", { class: "muted" }, "Your files. Your hardware. Your cloud."),
      el("dl", { class: "facts" }, el("dt", {}, "Version"), el("dd", {}, me.version + (me.version.startsWith("0.") ? " (test version)" : "")), el("dt", {}, "Server"), el("dd", {}, me.cloud_name))),
    el("div", { class: "card" }, el("h3", {}, "License"), el("p", {}, "Strontium Cloud is free software with the MIT license. You may use, change and share it, and it comes without any warranty."),
      el("p", {}, link("Read the license", `${PROJECT}/blob/main/LICENSE`)), el("p", { class: "muted" }, "It's made with other open source packages, which have their own licenses.")),
    el("p", {}, link("GitHub", PROJECT), " · ", link("What's new", `${PROJECT}/releases`), " · ", link("Report a problem", `${PROJECT}/issues`)),
  ];
};

const FIRST_START = {
  mac: "Open the ZIP and move the app to Applications. The first time, macOS says that it can't check the app, because no Apple account signed it. Close that message, open System Settings > Privacy & Security and press Open Anyway.",
  windows: "Unpack the ZIP into a folder that stays, and start Strontium Cloud Client in it. The first time, Windows says that it doesn't know the app, because no paid certificate signed it. Press More info, then Run anyway.",
  linux: "Unpack the ZIP into a folder that stays, and start Strontium Cloud Client in it. It needs a system from 2022 or later.",
};

/** The best guess for this device. Safari and Firefox don't say which chip a Mac has. */
async function thisSystem() {
  const agent = navigator.userAgent;
  if (/Android|iPhone|iPad|Mobile/.test(agent) || (agent.includes("Mac") && navigator.maxTouchPoints > 1)) return "phone";
  if (agent.includes("Windows")) return "windows-x64";
  if (agent.includes("Linux")) return "linux-x64";
  if (!agent.includes("Mac")) return "";
  const { architecture } = (await navigator.userAgentData?.getHighEntropyValues(["architecture"]).catch(() => null)) || {};
  return architecture === "x86" ? "mac-x64" : "mac-arm64";
}

/** The shortest way through each provider's own setup pages. */
const STEPS = {
  google: { link: "https://console.cloud.google.com/auth/clients", go: "Open Google's page and sign in", steps: ["Press Create client. If Google asks first, enter any app name and your email, and choose External.", "Choose Web application.", "Under Authorized redirect URIs, add each address below.", "Press Create, and paste the client ID and the client secret here."] },
  microsoft: { link: "https://entra.microsoft.com/#view/Microsoft_AAD_RegisteredApps/CreateApplicationBlade", go: "Open Microsoft's page and sign in", steps: ["Enter any name, and choose the accounts option that includes personal Microsoft accounts.", "Under Redirect URI choose Web and paste the first address below. Add the other one later under Authentication.", "Press Register, and paste the Application (client) ID here.", "Under Certificates & secrets make a new client secret, and paste its Value here."] },
};
async function providersPane(reload) {
  const { providers, outside } = await get("/admin/providers");
  return [
    el("p", {}, "Lets people press Continue with Google or Continue with Microsoft. Someone you approved gets straight in. Someone new waits under People until you approve them."),
    !outside && el("p", { class: "muted" }, "For now the buttons only show on this computer. For other devices, turn on Funnel first: Google and Microsoft don't accept a home network address."),
    providers.map((p) => {
      const id = el("input", { value: p.client_id, autocomplete: "off" }), secret = el("input", { type: "password", autocomplete: "off", placeholder: p.on ? "Saved. Leave empty to keep it" : "" }), error = el("p", { class: "error small" }), how = STEPS[p.id];
      return el("div", { class: "card" }, el("div", { class: "row" }, logo(p.id), el("h3", { class: "grow" }, p.name), el("span", { class: `pill ${p.on ? "ok" : ""}` }, p.on ? "On" : "Off")),
        el("ol", { class: "steps" }, el("li", {}, el("a", { href: how.link, target: "_blank", rel: "noopener" }, how.go), "."), how.steps.map((t) => el("li", {}, t))),
        p.addresses.map((a) => copyRow(a)), field(p.id === "google" ? "Client ID" : "Application (client) ID", id), field(p.id === "google" ? "Client secret" : "Client secret (Value)", secret), error,
        el("div", { class: "row" }, button(p.on ? "Save" : "Check and turn on", () => attempt(async () => { await put(`/admin/providers/${p.id}`, { client_id: id.value, secret: secret.value }); toast(`${p.name} is on`); reload(); }, error), "primary"),
          p.on && button("Turn off", async () => { if (await confirm(`Turn off ${p.name}?`, `People can't sign in with ${p.name} any more. Those without a password need a new one from you, under People.`, "Turn off")) await attempt(async () => { await del(`/admin/providers/${p.id}`); reload(); }); }, "danger")));
    }),
  ];
}

const installPane = (owner) => async () => {
  const [apps, here] = await Promise.all([get("/apps"), thisSystem()]);
  apps.sort((a, b) => (b.system === here) - (a.system === here));
  return [
    here === "phone" ? el("p", {}, "There is no app for phones yet. Use this website, or Phone and app sync for automatic photo backup. These are for computers:")
      : el("p", { class: "muted" }, "The app can keep a folder in sync, and updates itself. It comes from this cloud server."),
    apps.map((a) => el("div", { class: "card" },
      el("div", { class: "row" }, icon("laptop"), el("div", { class: "grow" }, el("strong", {}, a.name), el("div", { class: "muted small" }, a.version ? `Version ${a.version}, ${size(a.size)}` : "Not available yet")),
        a.system === here && el("span", { class: "pill" }, "Your computer"),
        a.version && button("Download", () => addDownload(a.file, `/api/apps/${a.system}/download`), a.system === here ? "primary" : "", "download")),
      a.version && el("p", { class: "muted small" }, FIRST_START[a.system.split("-")[0]]))),
    owner && el("p", { class: "muted" }, "To put a new version here, run ./start.sh build in the project folder on the server's computer."),
  ];
};

/** What this person can change. Each entry is {id, group, icon, label, draw}. */
export function settingsSections(me, refresh) {
  const owner = me.role === "owner";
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
    const [now, ways] = await Promise.all([get("/me"), get("/me/providers")]), has = ways.has_password, old = el("input", { type: "password", autocomplete: "current-password" }), fresh = el("input", { type: "password", autocomplete: "new-password" });
    const error = el("p", { class: "error small" });
    return [
      el("div", { class: "card" }, el("div", { class: "row" }, el("h3", { class: "grow" }, "Two-factor login"), el("span", { class: `pill ${now.two_factor ? "ok" : "warn"}` }, now.two_factor ? "On" : "Off")),
        el("p", { class: "muted" }, !now.two_factor ? "Signing in also asks for a code, from an authenticator app on your phone or by email. The app is safer: whoever gets into your mailbox also gets your codes."
          : `Signing in also asks for a code ${now.codes_to ? `that is emailed to ${now.codes_to}` : "from your authenticator app"}. So does every change to your password, two-factor login or other ways to sign in. A backup code works too.`),
        el("div", { class: "row wrap" },
          button(!now.two_factor ? "Use an app" : now.codes_to ? "Use an app instead" : "Set up another phone", async () => {
            const password = has ? await ask("Two-factor login with an app", "Your password", "", "Continue", "password") : "";
            if (password || !has) await attempt(async () => { await twoFactorSetup(await post("/me/2fa/start", { password })); reload(); });
          }, now.two_factor ? "" : "primary"),
          now.can_mail && button(!now.two_factor ? "Use email" : now.codes_to ? "Change email address" : "Use email instead", () => mailCodesSetup(has, ways.providers.find((p) => p.email)?.email || "", reload), "", "mail"),
          now.two_factor && button("Turn off", async () => {
            const password = has ? await ask("Turn off two-factor login", "Your password", "", "Turn off", "password") : "";
            if (password || !has) await attempt(async () => { await post("/me/2fa/off", { password }); reload(); });
          }, "danger")),
        !now.two_factor && !now.can_mail && owner && el("p", { class: "muted small" }, "To also offer codes by email, set up Email under Server.")),
      el("div", { class: "card" }, el("h3", {}, has ? "Change password" : "Set a password"), has ? field("Current password", old) : el("p", { class: "muted" }, "You don't need one, but it also lets you sign in without Google or Microsoft."), field("New password", fresh, "At least 10 characters. Your other devices are signed out."), error,
        button(has ? "Change password" : "Set password", () => attempt(async () => { await post("/me/password", { old: old.value, new: fresh.value }); toast("Password changed"); reload(); }, error))),
      ways.providers.length > 0 && el("div", { class: "card" }, el("h3", {}, "Sign in with Google or Microsoft"), el("p", { class: "muted" }, "Connect your account to sign in with one click. If two-factor login is on here, its code is still asked for."),
        ways.providers.map((p) => el("div", { class: "row" }, logo(p.id), el("div", { class: "grow" }, el("div", {}, p.name), el("div", { class: "muted small cut" }, p.email || (p.here ? "Not connected" : "Open your cloud through its Funnel address to connect"))),
          p.email !== null ? button("Disconnect", () => attempt(async () => { await del(`/me/providers/${p.id}`); reload(); }), "danger") : p.here && button("Connect", () => attempt(() => goTo(p.id, { link: true })))))),
    ];
  };
  const sharing = async (reload) => {
    const now = await get("/me/sharing");
    const add = (kind, label) => addPerson(label, async (username) => { await post("/me/contacts", { kind, username }); reload(); });
    const list = (rows, label, none) => rows.length ? rows.map((c) => el("div", { class: "row" }, icon("user"), el("span", { class: "grow cut" }, c.name),
      button(label, () => attempt(async () => { await del(`/me/contacts/${c.id}`); reload(); })))) : el("p", { class: "muted small" }, none);
    return [
      el("div", { class: "card" }, el("h3", {}, "Your username"), copyRow(me.username),
        el("p", { class: "muted small" }, me.display_name === me.username ? "Give it to people who should share with you. Your name is the same as your username, so people you share with can see it. You can change your name under Profile."
          : `Give it to people who should share with you. Nobody can look it up here. People you share with only see your name, ${me.display_name}.`)),
      el("div", { class: "card" }, el("h3", {}, "Who can share with you?"),
        choose([["", "Everyone who knows your username"], ["trusted", "Only trusted accounts"]], now.trusted_only ? "trusted" : "", (v) => attempt(async () => { await put("/me/sharing", { trusted_only: v === "trusted" }); toast("Saved"); reload(); })),
        now.trusted_only && el("p", { class: "muted small" }, "What others shared with you or your groups is hidden, also from before. It comes back when you trust them. Share keys that you enter still work."),
        el("h3", {}, "Trusted accounts"), list(now.trusted, "Remove", "Nobody yet"), add("trusted", "Trust")),
      el("div", { class: "card" }, el("h3", {}, "Blocked accounts"),
        el("p", { class: "muted small" }, "You and a blocked account can't share with each other, and what you already shared is hidden on both sides until you unblock. No files are deleted, and the other person isn't told. Public links and shared drives still work."),
        list(now.blocked, "Unblock", "Nobody"), add("blocked", "Block")),
      el("p", { class: "muted small" }, "Check the spelling. To keep usernames private, you aren't told if one doesn't exist."),
    ];
  };
  const devices = async (reload) => {
    const sessions = await get("/me/sessions");
    return [
      el("div", { class: "card" }, el("div", { class: "row" }, el("div", { class: "grow" }, el("h3", {}, "Connect a phone or another device"), el("p", { class: "muted" }, "Scan a code instead of typing your password. It works once.")),
        button("Show code", () => attempt(() => pairDialog()), "primary", "phone"))),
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
        const made = await post("/me/app-passwords", { name: name.value || "WebDAV app" }), me = await get("/me");
        out.replaceChildren(el("div", { class: "card" }, el("p", {}, "Enter these in the app. The password is shown only once."),
          el("div", { class: "muted small" }, "Address"), copyRow(me.link + made.path), el("div", { class: "muted small" }, "Username"), copyRow(made.username), el("div", { class: "muted small" }, "Password"), copyRow(made.password)));
      }), "primary"), out,
    ];
  };
  const newcomers = ({ mode, quota, waiting }, reload) => {
    const done = async (work, text) => attempt(async () => { await work(); toast(text); await refresh(); reload(); });
    const pick = choose([["approve", "Yes, after I approve them"], ["open", "Yes, right away"], ["off", "No, only with an invite"]], mode, () => hint());
    const limit = el("input", { type: "number", min: 0, placeholder: "No limit", value: quota === null ? "" : String(quota / GB) }), about = el("p", { class: "muted" });
    const hint = () => { about.textContent = { approve: "New accounts can't be used until you approve them here.", open: "Anyone who can open the sign-in page gets in. With Funnel set to anyone, that is the whole internet.", off: "The sign-in page doesn't offer it." }[pick.value]; };
    hint();
    return [
      waiting.length > 0 && el("div", { class: "card" }, el("div", { class: "row" }, el("h3", { class: "grow" }, "Waiting for approval"),
        waiting.length > 2 && button("Decline all", async () => { if (await confirm(`Decline all ${waiting.length}?`, "They can't sign in, and would have to ask again.", "Decline all")) await done(() => del("/admin/signups"), "Declined"); }, "danger")),
      waiting.map((w) => el("div", { class: "row wrap" }, avatar(w), el("div", { class: "grow" }, el("strong", {}, w.display_name), el("div", { class: "muted small" }, `${w.provider ? `${w.email}, with ${w.provider === "google" ? "Google" : "Microsoft"}` : w.username}. Asked ${when(w.created_at)}${w.outside ? ", from outside your home" : ""}`)),
        button("Decline", () => done(() => del(`/admin/signups/${w.id}`), "Declined"), "danger"), button("Approve", () => done(() => post(`/admin/signups/${w.id}/approve`), `${w.display_name} can sign in now`), "primary")))),
      el("div", { class: "card" }, el("h3", {}, "New accounts"), el("div", { class: "row wrap" }, field("Can people create an account?", pick), field("Storage limit for each in GB", limit)), about,
        button("Save", () => done(() => put("/admin/signups", { mode: pick.value, quota: limit.value ? Number(limit.value) * GB : null }), "Saved"), "primary")),
    ];
  };
  const people = async (reload) => {
    const [users, signups] = await Promise.all([get("/admin/users"), get("/admin/signups")]), [waiting, setting] = newcomers(signups, reload);
    return [waiting, everyone(users, reload), setting];
  };
  const everyone = (users, reload) => users.map((u) => el("div", { class: "row" }, avatar(u),
    el("div", { class: "grow" }, el("div", { class: "row" }, el("strong", { class: "cut" }, u.display_name), u.role === "owner" && el("span", { class: "pill" }, "Owner"),
      u.disabled && el("span", { class: "pill bad" }, "Turned off"), u.two_factor && el("span", { class: "pill ok" }, "Two-factor")),
    el("div", { class: "muted small" }, `${u.username}. ${size(u.used)}${u.quota === null ? "" : ` of ${size(u.quota)}`}. ${u.seen_at ? `Last seen ${when(u.seen_at)}` : "Not signed in"}`)),
    button("Manage", () => manageUser(u, me, reload))));

  const invites = async (reload) => {
    const [list, standard, me] = await Promise.all([get("/admin/invites"), get("/admin/signups"), get("/me")]), note = el("input", { placeholder: "For example: Grandma" }), quota = el("input", { type: "number", min: 0, placeholder: "No limit", value: standard.quota === null ? "" : String(standard.quota / GB) });
    const uses = el("input", { type: "number", min: 1, max: 100, value: "1" }), expiry = choose(DAYS, "7"), error = el("p", { class: "error small" });
    const why = linkNote(me);
    return [
      why && el("div", { class: "card" }, el("div", { class: "row" }, icon("home"), why)),
      list.map((i) => {
        const spent = i.uses >= i.max_uses || (i.expires_at && i.expires_at < Date.now() / 1000);
        return el("div", { class: "card" }, el("div", { class: "row" }, el("strong", { class: "grow" }, i.note || "Invite"), spent && el("span", { class: "pill" }, "Used up or expired"),
          button("Remove", () => attempt(async () => { await del(`/admin/invites/${i.id}`); reload(); }), "danger")),
        !spent && linkReady(me) && copyRow(`${linkBase(me)}/#join=${i.code}`, "Copy link"),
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
    const me = await get("/me"), name = el("input", { value: me.cloud_name, maxLength: 60 });
    return [field("Name of this cloud", name), button("Save", () => attempt(async () => { await patch("/admin/settings", { name: name.value }); await refresh(); toast("Saved"); }), "primary"),
      el("h3", {}, "Your link"), el("p", { class: "muted" }, "Open it in any browser, or enter it in the desktop app."), copyRow(me.link),
      me.fingerprint && [el("h3", {}, "Certificate fingerprint"), el("p", { class: "muted" }, "Browsers warn about the certificate at home, because this cloud made it itself. If they show this fingerprint, it's yours."), el("p", { class: "small" }, me.fingerprint)]];
  };
  const you = "You", server = "Server";
  const list = [
    [you, "profile", "user", "Profile", account], [you, "security", "lock", "Password and security", security], [you, "appearance", "palette", "Appearance", appearance],
    [you, "sharing", "share", "Sharing", sharing], [you, "devices", "laptop", "Devices", devices], [you, "apps", "phone", "Phone and app sync", apps], [you, "install", "download", "Download app", installPane(owner)], !owner && [you, "groups", "people", "Groups", groupsPane(me)], [you, "info", "info", "Info", info(me)],
    owner && [server, "server", "server", "Name and address", cloudName], owner && [server, "storage", "disk", "Storage folder", storage], owner && [server, "people", "people", "People", people],
    owner && [server, "invites", "plus", "Invites", invites], owner && [server, "providers", "key", "Google and Microsoft", providersPane], owner && [server, "mail", "mail", "Email", mailPane], owner && [server, "groups", "people", "Groups", groupsPane(me)], owner && [server, "funnel", "globe", "Funnel", funnelPane(refresh)],
  ];
  return list.filter(Boolean).map(([group, id, iconName, label, draw]) => ({ group, id, icon: iconName, label, draw }));
}

function showRecovery(box, { recovery_codes: codes }) {
  box.querySelector(".body").replaceChildren(el("p", {}, "Two-factor login is on. Keep these backup codes somewhere safe. Each one works once if you can't get a code."), copyRow(codes.join("\n")));
  box.querySelector("footer").replaceChildren(button("Done", () => box.close(), "primary"));
}

function mailCodesSetup(has, known, reload) {
  const email = el("input", { type: "email", autocomplete: "email", value: known }), password = el("input", { type: "password", autocomplete: "current-password" });
  const code = el("input", { inputMode: "numeric", autocomplete: "one-time-code" }), said = el("p", { role: "status" }), error = el("p", { class: "error small" });
  const send = () => attempt(async () => {
    said.textContent = "Sending…";
    try { said.textContent = (await post("/me/2fa/start", { password: password.value, email: email.value })).sent; } catch (e) { said.textContent = ""; throw e; }
    second.hidden = false;
    footer.replaceChildren(button("Send a new code", send), button("Turn on", turnOn, "primary"));
    code.focus();
  }, error);
  const turnOn = () => attempt(async () => showRecovery(box, await post("/me/2fa/confirm", { code: code.value })), error);
  const second = el("div", { hidden: true }, field("Code from the email", code));
  const box = dialog("Get codes by email", [field("Your email address", email), has && field("Your password here", password, "The one for this cloud, not for your mailbox."), said, second, error], { footer: [button("Send code", send, "primary")], onclose: reload });
  const footer = box.querySelector("footer");
}

async function mailPane(reload) {
  const m = await get("/admin/mail"), error = el("p", { class: "error small" });
  const host = el("input", { value: m.host || "smtp.gmail.com", autocapitalize: "none", spellcheck: false }), port = el("input", { type: "number", min: 1, max: 65535, value: String(m.port || 587) });
  const user = el("input", { value: m.username || "", autocomplete: "off", autocapitalize: "none" }), password = el("input", { type: "password", autocomplete: "new-password", placeholder: m.on ? "Saved. Leave empty to keep it" : "" });
  const sender = el("input", { type: "email", value: m.sender || "", placeholder: "Same as the username" });
  return [
    el("p", {}, "Your cloud sends two-factor codes through a mail account of yours. People can then choose email under Password and security."),
    el("div", { class: "card" }, el("div", { class: "row" }, el("h3", { class: "grow" }, "Mail account"), el("span", { class: `pill ${m.on ? "ok" : ""}` }, m.on ? "On" : "Off")),
      el("p", { class: "muted" }, "With Gmail, the username is your Gmail address, and the password is an ", el("a", { href: "https://myaccount.google.com/apppasswords", target: "_blank", rel: "noopener" }, "app password"), ". Google only offers those when 2-Step Verification is on. Your normal password doesn't work."),
      el("div", { class: "row wrap" }, field("Mail server (SMTP)", host), field("Port", port)), field("Username", user), field("Password", password), field("Sender address", sender), error,
      el("p", { class: "muted small" }, "A test email goes to the sender address, and nothing is saved unless that works. The password stays on this server and is never shown again."),
      el("div", { class: "row" }, button(m.on ? "Test and save" : "Test and turn on", () => attempt(async () => {
        await put("/admin/mail", { host: host.value, port: Number(port.value) || 0, username: user.value, password: password.value, sender: sender.value });
        toast("The test email is on its way"); reload();
      }, error), "primary"),
      m.on && button("Turn off", () => attempt(async () => { await del("/admin/mail"); reload(); }, error), "danger"))),
    m.used_by.length > 0 && el("p", { class: "muted" }, `These people get their codes by email: ${m.used_by.join(", ")}.`),
  ];
}

async function twoFactorSetup({ secret, uri }) {
  const code = el("input", { inputMode: "numeric", autocomplete: "one-time-code", maxLength: 7 }), error = el("p", { class: "error small" });
  const image = await qrImage(uri);
  await new Promise((resolve) => {
    const box = dialog("Turn on two-factor login", [
      el("p", {}, "Scan this with an authenticator app such as Google Authenticator, Aegis or 1Password. Then enter the code it shows."),
      image, el("div", { class: "muted small" }, "Or type this secret into the app"), copyRow(secret), field("Code from the app", code), error,
    ], { footer: [button("Turn on", () => attempt(async () => {
      showRecovery(box, await post("/me/2fa/confirm", { code: code.value }));
    }, error), "primary")], onclose: resolve });
  });
}

export function groupsPane(me) {
  return async (reload) => {
    const groups = await get("/groups");
    const create = async () => { const name = await ask("New group", "Name", "", "Create"); if (name) await attempt(async () => { await post("/groups", { name }); reload(); }); };
    const edit = (id) => {
      const body = el("div", { class: "col" });
      const draw = async () => {
        const group = (await get("/groups")).find((g) => g.id === id), name = el("input", { value: group.name, maxLength: 60 }), error = el("p", { class: "error small" });
        body.replaceChildren(
          el("div", { class: "row end" }, el("div", { class: "grow" }, field("Name", name)), button("Rename", () => attempt(async () => { await put(`/groups/${id}`, { name: name.value }); toast("Saved"); }, error))), error,
          el("h3", {}, "Members"),
          ...group.members.map((m) => el("div", { class: "row" }, avatar(m), el("span", { class: "grow cut" }, m.display_name),
            iconButton("close", `Remove ${m.display_name}`, () => attempt(async () => { await del(`/groups/${id}/members/${m.id}`); await draw(); })))),
          ...addPerson("Add", async (username) => { await post(`/groups/${id}/members`, { username }); await draw(); }));
      };
      attempt(draw);
      dialog("Edit group", body, { onclose: reload });
    };
    return [
      el("p", { class: "muted" }, "Share with a whole group at once, such as your family or a class. People type the exact name of the group to share with it."),
      groups.map((g) => el("div", { class: "row" }, icon("people"), el("div", { class: "grow" }, g.name,
        el("div", { class: "muted small" }, g.manages ? g.members.map((m) => m.display_name).join(", ") || "Nobody yet" : `${g.count} ${g.count === 1 ? "member" : "members"}`)),
        g.manages ? [button("Edit", () => edit(g.id)), button("Delete", async () => {
          if (await confirm(`Delete the group ${g.name}?`, "Its members lose access to everything shared with the group.", "Delete")) await attempt(async () => { await del(`/groups/${g.id}`); reload(); });
        }, "danger")] : button("Leave", async () => {
          if (await confirm(`Leave the group ${g.name}?`, "You lose access to everything shared with the group.", "Leave")) await attempt(async () => { await del(`/groups/${g.id}/members/${me.id}`); reload(); });
        }, "danger"))),
      button("New group", create, "primary", "plus"),
    ];
  };
}


function manageUser(u, me, reload) {
  const quota = el("input", { type: "number", min: 0, placeholder: "No limit", value: u.quota === null ? "" : String(u.quota / GB) }), own = u.id === me.id;
  const change = (body, text) => attempt(async () => { const result = await patch(`/admin/users/${u.id}`, body); toast(text); reload(); return result; });
  const box = dialog(u.display_name, [
    el("div", { class: "row" }, el("div", { class: "grow" }, field("Storage limit in GB", quota)), button("Save", () => change({ set_quota: true, quota: quota.value ? Number(quota.value) * GB : null }, "Saved"), "primary")),
    !own && [
      el("div", { class: "row" }, el("div", { class: "grow" }, el("h3", {}, "Password"), el("p", { class: "muted" }, "Makes a temporary one and signs them out.")), button("Reset", async () => {
        const result = await change({ reset_password: true }, "Password reset");
        if (result) dialog("Temporary password", [el("p", {}, `Give this to ${u.display_name}. They can change it in Settings, Password and security.`), copyRow(result.temporary_password)]);
      })),
      u.two_factor && el("div", { class: "row" }, el("div", { class: "grow" }, el("h3", {}, "Two-factor login"), el("p", { class: "muted" }, "Turn it off if they can't get their codes any more.")), button("Turn off", () => change({ reset_2fa: true }, "Two-factor login turned off"))),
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
