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

export async function pairDialog(me) {
  const made = await post("/me/pair"), url = me.link + made.path;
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
