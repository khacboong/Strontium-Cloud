// Sharing, profile, and the owner's pages.
import { api, del, get, post, put } from "./api.js";
import { attempt, avatar, button, choose, copyText, dialog, el, field, fullDate, icon, iconButton, when } from "./ui.js";

const ROLES = [["viewer", "Can view"], ["commenter", "Can comment"], ["editor", "Can edit"]];
export const DAYS = [["", "Never expires"], ["1", "1 day"], ["7", "1 week"], ["30", "30 days"], ["365", "1 year"]];
export const days = (value) => (value ? Number(value) : null);
export const GB = 1e9;

export async function qrImage(text) {
  const blob = await (await api("POST", "/qr", { text }, { raw: true })).blob();
  return el("img", { class: "qr", src: URL.createObjectURL(blob), alt: "QR code" });
}
export const copyRow = (text, label = "Copy") => el("div", { class: "row" }, el("div", { class: "code grow" }, text), button(label, () => copyText(text), "", "copy"));

/** The address other people should use: Funnel when it's on, else the home network. */
export const linkBase = (me) => (me.funnel_access === "anyone" && me.funnel_url) || me.link;
/** While a tunnel starts, only the home address is known, and nobody should send that to someone outside. */
export const linkReady = (me) => !!me.funnel_url || me.funnel_state !== "starting";
/** Why a link won't work for people outside. Empty when it does. */
export const linkNote = (me) => {
  if (me.funnel_access === "home") return "These links only work on your home network. To invite people from outside, turn on Funnel.";
  if (me.funnel_access === "devices") return "Funnel is set to My devices, so new people can't join from outside. Choose Anyone I share with under Funnel.";
  if (me.funnel_url) return "";
  if (me.funnel_state === "starting") return "The tunnel is still starting, so its links aren't ready yet. Open this page again in a moment.";
  return "The tunnel isn't working, so these links only work on your home network. Open Funnel to see the problem.";
};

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

const onEnter = (input, work) => input.addEventListener("keydown", (e) => { if (e.key === "Enter") work(); });

/** A box for someone's exact username. There is no list to pick from, so that nobody can look up other people. */
export function addPerson(label, work) {
  const name = el("input", { class: "grow", placeholder: "Exact username", "aria-label": "Exact username", autocomplete: "off", autocapitalize: "none", spellcheck: false }), error = el("p", { class: "error small" });
  const add = () => attempt(() => work(name.value), error);
  onEnter(name, add);
  return [el("div", { class: "row" }, name, button(label, add)), error];
}

export function shareDialog(node, onclose) {
  const people = async (reload) => {
    const info = await get(`/nodes/${node.id}/sharing`), error = el("p", { class: "error small" });
    const name = el("input", { class: "grow", autocomplete: "off", autocapitalize: "none", spellcheck: false });
    const hint = () => { name.placeholder = kind.value === "group" ? "Exact group name" : "Exact username"; name.setAttribute("aria-label", name.placeholder); };
    const kind = choose([["username", "Person"], ["group", "Group"]], "username", hint), role = choose(ROLES, "viewer");
    hint();
    const share = () => attempt(async () => { await post(`/nodes/${node.id}/shares`, { role: role.value, [kind.value]: name.value }); reload(); }, error);
    onEnter(name, share);
    return [
      el("div", { class: "row wrap" }, kind, name, role, button("Share", share, "primary")), error,
      el("p", { class: "muted small" }, "Ask people for their username. It's under Settings > Sharing."),
      el("h3", {}, "Who has access"),
      el("div", { class: "row" }, icon("lock"), el("span", { class: "grow" }, info.owner), el("span", { class: "muted" }, "Owner")),
      info.shares.map((s) => el("div", { class: "row" }, icon(s.kind === "group" ? "people" : s.via_key ? "key" : "share"),
        el("div", { class: "grow" }, el("div", { class: "cut" }, s.name),
          el("div", { class: "muted small" }, [s.blocked && "Has no access, because you blocked this account", s.via_key && "Joined with a key", s.expires_at && `until ${when(s.expires_at)}`, s.inherited_from && `Through the folder “${s.inherited_from}”`].filter(Boolean).join(", "))),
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
    const [info, me] = await Promise.all([get(`/nodes/${node.id}/sharing`), get("/me")]); // the address may have changed since the page opened
    const expiry = choose(DAYS, "30"), password = el("input", { type: "text", placeholder: "No password", autocomplete: "off" }), error = el("p", { class: "error small" });
    const note = info.links_work_outside ? linkNote(me) : "Links only work on your home network right now. The owner can open them to everyone under Funnel.";
    return [
      el("p", { class: "muted" }, "Anyone with the link can view and download, without an account."),
      note && el("div", { class: "card" }, el("div", { class: "row" }, icon("home"), note)),
      info.links.map((l) => el("div", { class: "card" }, linkReady(me) && copyRow(linkBase(me) + l.path),
        el("div", { class: "row muted small" }, el("span", { class: "grow" },
          `${l.has_password ? "Password protected. " : ""}Opened ${l.views} times. ${l.expires_at ? `Expires ${fullDate(l.expires_at)}` : "Never expires"}.`),
        button("Remove link", () => attempt(async () => { await del(`/links/${l.id}`); reload(); }), "danger")))),
      el("div", { class: "card" }, el("h3", {}, "New link"), el("div", { class: "row wrap" }, field("Password", password), field("Expires", expiry)), error,
        button("Create link", () => attempt(async () => {
          const made = await post(`/nodes/${node.id}/links`, { password: password.value, days: days(expiry.value) });
          if (linkReady(me)) await copyText(linkBase(me) + made.path);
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
    const members = await get(`/drives/${drive.id}/members`);
    const set = (id, role) => attempt(async () => { await put(`/drives/${drive.id}/members/${id}`, { role }); await draw(); });
    box.replaceChildren(
      ...members.map((m) => el("div", { class: "row" }, avatar(m), el("span", { class: "grow cut" }, m.display_name),
        canEdit ? choose([...roles, ["none", "Remove"]], m.role, (v) => set(m.id, v)) : el("span", { class: "muted" }, roles.find((r) => r[0] === m.role)[1]))),
      ...(canEdit ? addPerson("Add", async (username) => { await post(`/drives/${drive.id}/members`, { username }); await draw(); }) : []),
    );
  });
  draw();
  dialog(`Members of ${drive.name}`, box, { onclose });
}

// ---- profile ---------------------------------------------------------------

export async function pairDialog() {
  const [me, made] = await Promise.all([get("/me"), post("/me/pair")]), url = me.link + made.path;
  dialog("Connect a phone", [
    el("p", {}, "Scan this with the camera of your phone. It opens Strontium Cloud already signed in to your account."), await qrImage(url), copyRow(url),
    el("p", { class: "muted small" }, `Works once, for ${made.minutes} minutes. Don't send it to anyone else.`,
      me.funnel_url ? "" : " Your phone must be on the home network. It will warn about the certificate the first time, because the home computer made it itself."),
  ]);
}

/** Asks for the two-factor code that a change to the account needs. */
export function codeDialog() {
  return new Promise((resolve) => {
    let right = false;
    const code = el("input", { autocomplete: "one-time-code", autocapitalize: "none" }), hint = el("div", { class: "muted small", role: "status" }, "One moment…"), error = el("p", { class: "error small" });
    const where = async () => { // the server says where the code is, and sends it if it goes by email
      error.textContent = "";
      try { await post("/me/verify"); } catch (e) {
        hint.textContent = e.code !== "need_code" ? "" : e.by === "email" ? e.message : "From your authenticator app, or a backup code.";
        if (e.code !== "need_code") error.textContent = e.message;
        again.hidden = e.by !== "email";
      }
    };
    const send = () => attempt(async () => { if (code.value.trim()) { await post("/me/verify", { code: code.value }); right = true; box.close(); } }, error);
    const again = el("button", { class: "link-btn", type: "button", hidden: true, onclick: where }, "Send a new code");
    code.addEventListener("keydown", (e) => { if (e.key === "Enter") send(); });
    const box = dialog("Two-factor code", [el("p", {}, "Changes to your account need your two-factor code."), field("Two-factor code", code), hint, again, error],
      { footer: [button("Cancel", () => box.close()), button("Continue", send, "primary")], onclose: () => resolve(right) });
    code.focus();
    where();
  });
}
