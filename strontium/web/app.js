// The browser version of Strontium Cloud.
import { del, events, get, patch, post, put, safeName, upload, whenCodeNeeded, zipFolder, zipLoads } from "./api.js";
import { codeDialog, driveDialog, pairDialog, shareDialog } from "./dialogs.js";
import { settingsSections } from "./settings.js";
import { addDownload, addDownloadAs, addUpload, canSaveAs, whenChanging, whenIdle } from "./transfers.js";
import { NAMES, providerButtons, started } from "./providers.js";
import { nodeUrls, openPreview } from "./preview.js";
import {
  ask, attempt, avatar, button, confirm, dialog, el, field, fullDate, icon, iconButton, menu, size, toast, typeIcon, typeOf, when,
} from "./ui.js";

const PAGES = { shared: ["people", "Shared with me"], recent: ["clock", "Recent"], starred: ["star", "Starred"], photos: ["photo", "Photos"], trash: ["trash", "Trash"] };
const CAN = { viewer: 1, commenter: 2, editor: 3, manager: 4 };
const can = (node, role) => CAN[node.role] >= CAN[role];
const deviceName = () => {
  const ua = navigator.userAgent, find = (list) => list.find(([test]) => test.test(ua))?.[1] || "";
  const browser = find([[/Edg/, "Edge"], [/Firefox|FxiOS/, "Firefox"], [/Chrome|CriOS/, "Chrome"], [/Safari/, "Safari"]]) || "Browser";
  const system = find([[/iPhone/, "iPhone"], [/iPad/, "iPad"], [/Android/, "Android"], [/Windows/, "Windows"], [/Mac/, "Mac"], [/Linux/, "Linux"]]);
  return system ? `${browser} on ${system}` : browser;
};
const remember = (key, value) => { try { if (value === undefined) return localStorage.getItem(key); localStorage.setItem(key, value); } catch { /* private mode */ } return null; };

let me, drives = [], view = { page: "folder" }, nodes = [], folder = null, picked = new Set(), anchor = null, revision = null;
let sort = { key: "name", down: false }, asGrid = remember("view") === "grid", showDetails = false, clip = null, preview = null;
const open = new Set(), branches = new Map(); // folders open in the tree, and what is inside them
let ui = {};

// ---- signing in --------------------------------------------------------------

const gate = (title, inner, submit) => {
  const error = el("p", { class: "error small", role: "alert" }), end = inner.findIndex((x) => x.matches(".btn") || x.querySelector(".btn")); // right above the first button
  const form = el("form", { onsubmit: async (e) => { e.preventDefault(); const b = form.querySelector(".primary"); b.disabled = true; await attempt(submit, error); b.disabled = false; } },
    el("img", { src: "/web/logo.svg", alt: "" }), el("h1", {}, title), ...inner.slice(0, end), error, ...inner.slice(end));
  document.body.replaceChildren(el("main", { class: "gate" }, form));
  form.querySelector("input")?.focus();
};
const submitButton = (label) => el("button", { class: "btn primary" }, label);
const input = (props) => el("input", { required: true, autocapitalize: "none", ...props });

/** The field for the second factor. show() takes the server's "need_code" answer, which says where the code is. */
function codeEntry() {
  const code = el("input", { autocomplete: "one-time-code", autocapitalize: "none" }), hint = el("div", { class: "muted small", role: "status" });
  const again = el("button", { class: "link-btn", type: "button", onclick: () => { code.value = ""; code.form.requestSubmit(); } }, "Send a new code");
  const box = el("div", { class: "col tight" }, field("Two-factor code", code), hint, again);
  box.style.display = "none";
  return { code, box, show: (e) => {
    box.style.display = "";
    hint.textContent = e.by === "email" ? e.message : "From your authenticator app, or a backup code.";
    again.style.display = e.by === "email" ? "" : "none";
    code.focus();
  } };
}
function signIn(info, note = "") {
  const user = input({ autocomplete: "username" }), password = input({ type: "password", autocomplete: "current-password" });
  const second = codeEntry();
  gate(`Sign in to ${info.name}`, [note && el("p", { role: "status" }, note), field("Username", user), field("Password", password), second.box,
    el("div", { class: "col tight" }, submitButton("Sign in"), info.signup !== "off" && el("button", { class: "btn", type: "button", onclick: () => signUpPage(info) }, "Create an account"), el("button", { class: "link-btn", type: "button", onclick: () => joinPage("", info.providers) }, "I have an invite code")), providerButtons(info.providers)].filter(Boolean),
  async () => {
    try { await post("/login", { username: user.value, password: password.value, code: second.code.value, device: deviceName() }); } catch (e) {
      if (e.code !== "need_code") throw e;
      second.show(e);
      return;
    }
    start();
  });
}
function signUpPage(info) {
  const name = input({ autocomplete: "name", autocapitalize: "words" }), user = input({ autocomplete: "username" }), password = input({ type: "password", autocomplete: "new-password", minLength: 10 });
  gate(`Create an account on ${info.name}`, [info.signup === "approve" && el("p", { class: "muted" }, "The owner has to approve it before you can sign in."),
    field("Your name", name), field("Username", user, "No spaces. Letters, digits, dots, dashes and underscores work."), field("Password", password, "At least 10 characters"),
    el("div", { class: "col tight" }, submitButton("Create account"), el("button", { class: "link-btn", type: "button", onclick: () => signIn(info) }, "I already have an account")), providerButtons(info.providers)].filter(Boolean),
  async () => {
    const made = await post("/signup", { display_name: name.value, username: user.value, password: password.value, device: deviceName() });
    if (made.waiting) signIn(info, "Your account was created. Once the owner has approved it, you can sign in here."); else start();
  });
}
/** Back from Google or Microsoft. */
async function finishLogin(info, ticket) {
  const from = started(), name = NAMES[from?.provider];
  if (!from) { signIn(info, "This sign-in was started in another tab or browser. Try again here."); return false; }
  const second = codeEntry();
  const send = (code = "") => post("/auth/finish", { ticket, secret: from.secret, code, device: deviceName() });
  try {
    const done = await send();
    if (done.linked) { location.hash = "#/settings/security"; setTimeout(() => toast(`${name} is connected`), 600); }
    if (done.waiting) { signIn(info, `You asked for an account with ${name}. Once the owner has approved it, the same button signs you in.`); return false; }
    return true;
  } catch (e) {
    if (from.link) { location.hash = "#/settings/security"; setTimeout(() => toast(e.message), 600); return true; }
    if (e.code !== "need_code") { signIn(info, e.message); return false; }
    second.show(e);
  }
  gate("Two-factor login", [second.box, submitButton("Sign in")], async () => {
    try { await send(second.code.value); } catch (e) { if (e.code !== "need_code") throw e; second.show(e); return; }
    start();
  });
  return false;
}
function joinPage(invite, providers) {
  const code = input({ value: invite }), name = input({ autocomplete: "name", autocapitalize: "words" }), user = input({ autocomplete: "username" }), password = input({ type: "password", autocomplete: "new-password", minLength: 10 });
  gate("Join this cloud", [field("Invite code", code), field("Your name", name), field("Username", user, "No spaces. Letters, digits, dots, dashes and underscores work."), field("Password", password, "At least 10 characters"),
    el("div", { class: "col tight" }, submitButton("Create account"), el("button", { class: "link-btn", type: "button", onclick: () => { location.hash = ""; start(); } }, "I already have an account")), providerButtons(providers, () => ({ invite: code.value }))].filter(Boolean),
  async () => { await post("/join", { invite: code.value, display_name: name.value, username: user.value, password: password.value, device: deviceName() }); location.hash = ""; start(); });
}
function setupPage() {
  const cloud = input({ value: "Strontium Cloud" }), name = input({ autocomplete: "name" }), user = input({ autocomplete: "username" }), password = input({ type: "password", autocomplete: "new-password", minLength: 10 });
  const local = ["localhost", "127.0.0.1"].includes(location.hostname), code = el("input", { required: !local });
  gate("Set up your server", [field("Name of your server", cloud, "People see this name when they connect."), field("Your name", name), field("Username", user, "No spaces. Letters, digits, dots, dashes and underscores work."), field("Password", password, "At least 10 characters. You are the owner, so choose a strong one."),
    !local && field("Setup code", code, "Shown in the server window on the home computer."), submitButton("Create owner account")].filter(Boolean),
  async () => { await post("/setup", { cloud_name: cloud.value, display_name: name.value, username: user.value, password: password.value, setup_code: code.value, device: deviceName() }); start(); });
}

async function start() {
  const wanted = /^#(join|pair|login)=(.+)$/.exec(location.hash);
  try {
    const info = await get("/info");
    document.title = info.name;
    if (info.needs_setup) { setupPage(); return; }
    if (wanted?.[1] === "pair") {
      history.replaceState(null, "", "/"); // the code works once and shouldn't stay in the history
      await post("/pair", { code: decodeURIComponent(wanted[2]), device: deviceName() });
    }
    if (wanted?.[1] === "login") {
      history.replaceState(null, "", "/");
      if (!(await finishLogin(info, wanted[2]))) return;
    }
    if (wanted?.[1] === "join") { joinPage(decodeURIComponent(wanted[2]), info.providers); return; }
    try { me = await get("/me"); } catch (e) { if (e.code === "signed_out") { signIn(info); return; } throw e; }
    frame();
    open.add(me.root_id);
    await loadDrives();
    addEventListener("hashchange", route);
    await route();
    revision = (await get("/revision")).revision;
  } catch (e) {
    gate("Can't open your cloud", [el("p", {}, e.message), el("button", { class: "btn primary" }, "Try again")], start);
  }
}
whenCodeNeeded(codeDialog);
events.addEventListener("signed_out", () => { if (me) { me = null; preview?.close(); start(); } });

setInterval(async () => {
  if (!me || document.hidden) return;
  const now = await get("/revision").catch(() => null);
  if (now && now.revision !== revision) { revision = now.revision; await refresh(true); }
}, 6000);

// ---- frame -------------------------------------------------------------------

const RAIL = [["folder", "folder", "Files"], ["recent", "clock", "Recent"], ["starred", "star", "Starred", "wide-only"], ["shared", "people", "Shared"], ["photos", "photo", "Photos"], ["trash", "trash", "Trash", "wide-only"]];

function frame() {
  const search = el("input", { type: "search", placeholder: "Search", "aria-label": "Search" });
  let timer;
  search.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(() => { if (search.value.trim()) location.hash = `#/search/${encodeURIComponent(search.value.trim())}`; }, 300); });
  ui = { search, rail: el("nav", { class: "rail", "aria-label": "Pages" }), side: el("nav", { class: "side", "aria-label": "Folders" }), files: el("section", { class: "files" }), details: el("aside", { class: "details" }) };
  ui.main = el("main", { class: "main" }, ui.files);
  document.body.replaceChildren(el("div", { class: "app" }, ui.rail, ui.side, el("div", { class: "shade", onclick: () => ui.side.classList.remove("open") }), ui.main));
  drawRail();
  const over = (e) => e.dataTransfer?.types.includes("Files") && folder && can(folder, "editor");
  let zone = null, inside = 0;
  const hide = () => { zone?.remove(); zone = null; inside = 0; };
  ui.main.addEventListener("dragenter", (e) => { if (!over(e)) return; inside++; if (!zone) ui.files.append(zone = el("div", { class: "dropzone" }, `Drop to upload to ${folder.name}`)); });
  ui.main.addEventListener("dragleave", () => { if (zone && --inside <= 0) hide(); });
  ui.main.addEventListener("dragover", (e) => { if (over(e)) e.preventDefault(); });
  ui.main.addEventListener("drop", (e) => { if (over(e)) { e.preventDefault(); hide(); dropUpload(e.dataTransfer, folder.id); } });
}
function drawRail() {
  const entry = (id, iconName, label, extra = "", count = 0) => el("button", { type: "button", class: `${extra} ${view.page === id || (id === "folder" && view.page === "search") ? "on" : ""}`, "aria-current": view.page === id && "page", title: count ? `${count} waiting for approval` : null, onclick: () => { location.hash = id === "folder" ? "" : `#/${id}`; } }, icon(iconName), label, count > 0 && el("span", { class: "count" }, String(count)));
  const rows = RAIL.map((r) => entry(...r)), bin = rows.at(-1);
  bin.addEventListener("dragover", (e) => { if (e.dataTransfer.types.includes("strontium/nodes")) { e.preventDefault(); bin.classList.add("drop"); } });
  bin.addEventListener("dragleave", () => bin.classList.remove("drop"));
  bin.addEventListener("drop", (e) => { bin.classList.remove("drop"); trash(JSON.parse(e.dataTransfer.getData("strontium/nodes"))); });
  ui.rail.replaceChildren(el("img", { src: "/web/logo.svg", alt: "" }), ...rows, el("span", { class: "grow" }), entry("settings/install", "download", "Download app", "wide-only"), entry("settings", "gear", "Settings", "", me.waiting),
    avatar(me, "button", { type: "button", "aria-label": "Your account", onclick: (e) => {
      const r = e.currentTarget.getBoundingClientRect();
      menu(r.right + 8, r.bottom, [["user", "Profile", () => { location.hash = "#/settings/profile"; }], ["phone", "Connect a phone", () => attempt(() => pairDialog(me))], "-", ["logout", "Sign out", signOut]]);
    } }));
}
async function signOut() { await attempt(() => post("/logout")); me = null; location.hash = ""; start(); }
async function reloadMe() { me = await get("/me"); drawRail(); drawSide(); }
async function loadDrives() { drives = await get("/drives"); }

// ---- side: tree and pages --------------------------------------------------------

function drawSide() {
  const scroll = ui.side.querySelector(".tree")?.scrollTop || 0, name = el("h2", { class: "cut" }, me.cloud_name);
  if (view.page === "settings") {
    const parts = [];
    for (const [i, s] of sections().entries()) {
      if (s.group !== sections()[i - 1]?.group) parts.push(el("h3", {}, s.group));
      parts.push(el("button", { class: `nav page ${s.id === view.id ? "on" : ""}`, type: "button", onclick: () => { location.hash = `#/settings/${s.id}`; ui.side.classList.remove("open"); } }, icon(s.icon), s.label));
    }
    parts.push(el("div", { class: "only-small" }, el("button", { class: "nav page", type: "button", onclick: signOut }, icon("logout"), "Sign out")));
    ui.side.replaceChildren(name, el("div", { class: "tree" }, parts));
    return;
  }
  const rows = [];
  const branch = (node, depth, iconName) => {
    const isOpen = open.has(node.id), on = view.page === "folder" && folder?.id === node.id;
    const row = el("div", { class: `nav ${on ? "on" : ""}`, tabindex: 0, role: "treeitem", "aria-expanded": isOpen, onclick: () => go(node.id), oncontextmenu: (e) => node.parent_id && itemMenu(e, node),
      onkeydown: (e) => { if (e.key === "Enter") go(node.id); if (e.key === "ArrowRight" && !isOpen) twist(node.id); if (e.key === "ArrowLeft" && isOpen) twist(node.id); } },
    el("button", { class: `twist ${isOpen ? "open" : ""}`, tabindex: -1, "aria-label": isOpen ? "Close" : "Open", onclick: (e) => { e.stopPropagation(); twist(node.id); } }, icon("chevron")),
    iconName ? icon(iconName) : typeIcon({ ...node, kind: "folder" }), el("span", { class: "cut" }, node.name));
    row.style.paddingLeft = `${4 + depth * 14}px`;
    if (node.parent_id) dragSource(row, node);
    dropTarget(row, node);
    rows.push(row);
    if (isOpen) for (const child of branches.get(node.id) || []) branch(child, depth + 1);
  };
  const roots = drives.map((d) => ({ id: d.root_id, name: d.name, kind: "folder", role: d.role, drive: d }));
  roots.filter((r) => r.drive.kind === "personal").forEach((r) => branch(r, 0, "drive"));
  roots.filter((r) => r.drive.kind === "shared").forEach((r) => branch(r, 0, "shared-drive"));
  for (const [id, iconName, label, small] of RAIL) if (small) rows.push(el("button", { class: `nav page only-small ${view.page === id ? "on" : ""}`, type: "button", onclick: () => { location.hash = `#/${id}`; ui.side.classList.remove("open"); } }, icon(iconName), label));
  const share = me.quota ? Math.min(100, (100 * me.used) / me.quota) : 0, fill = el("i", { class: share > 95 ? "full" : "" });
  fill.style.width = `${share}%`;
  ui.side.replaceChildren(name, el("div", { class: "tree", role: "tree" }, rows), el("div", { class: "storage" }, me.quota !== null && el("div", { class: "meter" }, fill), el("span", { class: "muted small" }, me.quota === null ? `${size(me.used)} used` : `${size(me.used)} of ${size(me.quota)} used`)));
  ui.side.querySelector(".tree").scrollTop = scroll;
}
const sections = () => settingsSections(me, reloadMe);
async function twist(id) {
  if (open.has(id)) open.delete(id); else { open.add(id); await loadBranch(id); }
  drawSide();
}
const loadBranch = async (id) => branches.set(id, (await get(`/nodes/${id}/children`).catch(() => [])).filter((n) => n.kind === "folder"));
const go = (id) => { location.hash = `#/folder/${id}`; ui.side.classList.remove("open"); };

function newMenu(x, y) {
  const target = folder && can(folder, "editor") ? folder : { id: me.root_id, name: "My files" };
  menu(x, y, [
    ["folder-plus", "New folder", async () => { const name = await ask("New folder", "Name", "Untitled folder", "Create"); if (name) await change(() => post("/folders", { parent_id: target.id, name })); }],
    ["doc", "New text document", async () => {
      const name = await ask("New text document", "Name", "Untitled.md", "Create");
      if (name) await change(async () => { const node = await post("/files", { parent_id: target.id, name: name.includes(".") ? name : `${name}.md` }); await refresh(); openFile(nodes.find((n) => n.id === node.id) || node); });
    }], "-",
    ["upload", "Upload files", () => pickFiles(target.id)], ["folder-up", "Upload a folder", () => pickFiles(target.id, true)], ["photo", "Back up photos", () => backupPhotos()], "-",
    ["key", "Enter a share key", () => redeem()], me.role === "owner" && ["shared-drive", "New shared drive", async () => {
      const name = await ask("New shared drive", "Name", "", "Create");
      if (name) await change(async () => { const d = await post("/drives", { name }); await loadDrives(); go(d.root_id); });
    }],
  ]);
}
async function redeem(code = "") {
  const text = code || await ask("Enter a share key", "Key", "", "Get access");
  if (text) await attempt(async () => { const node = await post("/keys/redeem", { code: text }); toast(`You now have access to ${node.name}`); await refresh(); node.kind === "folder" ? go(node.id) : (location.hash = "#/shared"); });
}

// ---- pages ---------------------------------------------------------------------

async function route() {
  if (!me) return;
  const [, page, id] = /^#\/(\w+)\/?(.*)$/.exec(location.hash) || [];
  const key = /^#key=(.+)$/.exec(location.hash);
  if (key) { location.hash = ""; redeem(decodeURIComponent(key[1])); return; }
  if (page === "settings") {
    view = { page, id: sections().some((s) => s.id === id) ? id : "profile" };
    picked.clear();
    folder = null;
    nodes = [];
    drawRail();
    drawSide();
    drawSettings();
    return;
  }
  view = PAGES[page] ? { page } : page === "search" ? { page, query: decodeURIComponent(id) } : { page: "folder", id: id || me.root_id };
  if (page !== "search") ui.search.value = "";
  picked.clear();
  anchor = null;
  if (view.page === "recent" || view.page === "trash") sort = { key: "", down: false }; else if (!sort.key) sort = { key: "name", down: false };
  const typing = document.activeElement === ui.search;
  drawRail();
  ui.files.replaceChildren(head(), el("div", { class: "scroll" }));
  if (typing) ui.search.focus();
  await refresh();
}
async function refresh(quiet = false) {
  if (view.page === "settings") return;
  const wanted = view;
  try {
    let list, here = null;
    if (view.page === "folder") [here, list] = await Promise.all([get(`/nodes/${view.id}`), get(`/nodes/${view.id}/children`)]);
    else list = await get(view.page === "search" ? `/search?q=${encodeURIComponent(view.query)}` : `/${view.page}`);
    if (wanted !== view) return; // the person went somewhere else in the meantime
    folder = here;
    nodes = list;
    if (folder && !quiet) for (const p of folder.path.slice(0, -1)) open.add(p.id);
    await Promise.all([loadDrives(), ...[...open].map(loadBranch), get("/me").then((m) => { me = m; })]);
    picked = new Set([...picked].filter((id) => nodes.some((n) => n.id === id)));
    drawRail();
    drawSide();
    drawFiles();
    drawDetails();
  } catch (e) {
    if (e.code === "signed_out") return;
    if (quiet) return;
    if (e.code === "not_found" && view.id !== me.root_id) { toast(e.message); location.hash = ""; return; }
    ui.files.replaceChildren(head(), el("div", { class: "empty" }, icon("drive"), el("p", {}, e.message), button("Try again", () => refresh())));
  }
}
/** Runs a change, shows errors, and brings the page up to date. */
async function change(work, done) {
  const ok = await attempt(async () => { await work(); return true; });
  if (ok && done) toast(...[done].flat());
  await refresh(true);
}

const sorted = () => {
  if (!sort.key || view.page === "photos") return nodes;
  const value = { name: (n) => n.name, modified: (n) => n.modified_at, size: (n) => (n.kind === "folder" ? -1 : n.size), by: (n) => n.modified_by }[sort.key];
  const by = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" }).compare;
  return [...nodes].sort((a, b) => (b.kind === "folder") - (a.kind === "folder") || (sort.down ? -1 : 1) * (typeof value(a) === "string" ? by(value(a), value(b)) : value(a) - value(b)) || by(a.name, b.name));
};
const selection = () => nodes.filter((n) => picked.has(n.id));

/** The path, the name of what is open, the search and the Add button. */
function head() {
  const name = (text) => el("h1", { class: "cut" }, text), above = folder?.path.slice(0, -1) || [];
  const drive = folder && drives.find((d) => d.root_id === folder.id && d.kind === "shared");
  return el("header", { class: "top" }, iconButton("menu", "Folders", () => ui.side.classList.toggle("open"), "only-small"),
    el("div", { class: "where" },
      above.length > 0 && el("div", { class: "crumbs" }, above.map((p, i) => {
        const crumb = el("button", { class: "crumb cut", type: "button", onclick: () => go(p.id) }, p.name);
        dropTarget(crumb, { ...p, kind: "folder", role: folder.role });
        return [i > 0 && icon("chevron"), crumb];
      })),
      el("div", { class: "title" }, name(view.page === "folder" ? folder?.name || "" : view.page === "search" ? `Results for “${view.query}”` : PAGES[view.page][1]),
        drive && iconButton("people", "Members", () => driveDialog(drive, me, () => refresh(true))))),
    el("div", { class: "search" }, icon("search"), ui.search),
    button("Add", (e) => { const r = e.currentTarget.getBoundingClientRect(); newMenu(r.right - 220, r.bottom + 6); }, "primary", "plus"));
}
const SORTS = [["name", "Name"], ["modified", "Last changed"], ["size", "Size"], ["by", "Changed by"]];
function tools() {
  const canSort = !["recent", "trash", "photos"].includes(view.page), way = (key, down) => () => { sort = { key, down }; drawFiles(); };
  const look = (grid, iconName, label) => el("button", { type: "button", class: asGrid === grid ? "on" : "", title: label, "aria-label": label, "aria-pressed": asGrid === grid, onclick: () => { asGrid = grid; remember("view", grid ? "grid" : "list"); drawFiles(); } }, icon(iconName));
  return el("div", { class: "tools" }, el("span", { class: "muted grow num" }, nodes.length === 1 ? "1 item" : `${nodes.length} items`),
    view.page === "trash" && nodes.length > 0 && button("Empty trash", async () => {
      if (await confirm("Empty the trash?", "Everything in the trash of My files is deleted for good. This can't be undone.", "Delete for good")) await change(() => post("/trash/empty"), "Trash emptied");
    }, "danger"),
    view.page === "photos" && button("Back up photos", backupPhotos, "", "upload"),
    view.page === "shared" && button("Enter a key", () => redeem(), "", "key"),
    canSort && nodes.length > 1 && button(SORTS.find(([k]) => k === sort.key)?.[1] || "Sort", (e) => {
      const r = e.currentTarget.getBoundingClientRect();
      menu(r.left, r.bottom + 6, [...SORTS.map(([key, label]) => [key === sort.key ? "check" : "", label, way(key, key === "modified" || key === "size")]), "-", ["sort", "Reverse the order", way(sort.key, !sort.down)]]);
    }, "", "sort"),
    view.page !== "photos" && el("div", { class: "switch" }, look(false, "list", "List"), look(true, "grid", "Cards")),
    iconButton("info", "Details", () => { showDetails = !showDetails; drawFiles(); drawDetails(); }, showDetails ? "on" : ""));
}

function drawFiles() {
  const list = sorted(), old = ui.files.querySelector(".scroll"), top = old?.scrollTop || 0, typing = document.activeElement === ui.search;
  const gridNow = asGrid || view.page === "photos";
  const scroll = el("div", { class: `scroll ${gridNow ? "grid" : ""} ${view.page === "photos" ? "photos" : ""}`, tabindex: -1, onclick: (e) => { if (!e.target.closest(".item")) { picked.clear(); mark(); } },
    oncontextmenu: (e) => { if (e.target === scroll && folder && can(folder, "editor")) { e.preventDefault(); newMenu(e.clientX, e.clientY); } } });
  if (!list.length) scroll.append(emptyNote());
  else if (!gridNow) scroll.append(...list.map((n) => fileItem(n)));
  else if (view.page === "photos") scroll.append(...photoGroups(list));
  else {
    const part = (label, items) => (items.length ? [el("h3", {}, label), el("div", { class: "cards" }, items.map((n) => fileItem(n, true)))] : []);
    scroll.append(...part("Folders", list.filter((n) => n.kind === "folder")), ...part("Files", list.filter((n) => n.kind === "file")));
  }
  boxSelect(scroll, gridNow);
  ui.dock = el("div", { class: "dock", role: "toolbar", "aria-label": "Selected files", hidden: true });
  ui.files.replaceChildren(head(), tools(), scroll, ui.dock);
  if (typing) ui.search.focus();
  scroll.scrollTop = top;
  mark();
}
function photoGroups(list) {
  const groups = new Map();
  for (const n of list) {
    const label = new Date(n.modified_at * 1000).toLocaleDateString([], { month: "long", year: "numeric" });
    groups.set(label, [...(groups.get(label) || []), n]);
  }
  return [...groups].flatMap(([label, items]) => [el("h3", {}, label), el("div", { class: "cards" }, items.map((n) => fileItem(n, true)))]);
}
function emptyNote() {
  const text = {
    folder: ["folder", "This folder is empty", folder && can(folder, "editor") ? "Drop files here, or press Add." : ""], shared: ["people", "Nothing is shared with you yet", "When someone shares a file or gives you a key, it shows up here."],
    recent: ["clock", "No recent files", ""], starred: ["star", "Nothing starred", "Star the files and folders you use most."], photos: ["photo", "No photos yet", "Back up photos from this device, or let your phone do it on its own with an app password."],
    trash: ["trash", "The trash is empty", "Deleted items stay here for 30 days."], search: ["search", "Nothing found", "Search looks at names and at the words inside text and Office files."],
  }[view.page];
  return el("div", { class: "empty" }, icon(text[0]), el("h2", {}, text[1]), el("p", { class: "muted" }, text[2]));
}
function fileItem(n, card = false) {
  const more = iconButton("more", `Actions for ${n.name}`, (e) => { e.stopPropagation(); pick(n, {}); itemMenu(e, n); });
  const type = typeOf(n), picture = type === "photo" && el("img", { src: nodeUrls(n).thumb, alt: "", loading: "lazy", draggable: false, onerror: (e) => e.target.replaceWith(typeIcon(n)) });
  const tile = el("span", { class: `tile t-${type}` }, picture || typeIcon(n));
  const date = when(view.page === "trash" ? n.trashed_at : n.modified_at), by = n.shared_by ? `Shared by ${n.shared_by}` : n.modified_by;
  const text = el("div", { class: "grow" }, el("b", { class: "cut" }, n.name), el("div", { class: "muted small cut", title: fullDate(n.modified_at) }, [view.page === "trash" ? `Deleted ${date}` : date, by].filter(Boolean).join(", ")));
  const marks = [n.shared && n.kind === "file" && icon("people", "mark"), n.starred && icon("star-on", "mark")];
  const props = {
    class: "item", tabindex: 0, data: { id: n.id }, "aria-label": n.name, onclick: (e) => { e.stopPropagation(); matchMedia("(pointer: coarse)").matches && !picked.size ? openNode(n) : pick(n, e); },
    ondblclick: () => openNode(n), oncontextmenu: (e) => { if (!picked.has(n.id)) pick(n, {}); itemMenu(e, n); },
  };
  let item;
  if (!card) item = el("div", props, el("div", { class: "name" }, tile, text, marks), el("span", { class: "muted num wide-only" }, n.kind === "file" ? size(n.size) : ""), more);
  else if (n.kind === "folder") item = el("div", { ...props, class: "item flat" }, el("div", { class: "name" }, tile, text, marks, more));
  else item = el("div", props, el("div", { class: `thumb t-${type}` }, picture || typeIcon(n)), el("div", { class: "name" }, text, marks, more));
  if (view.page !== "trash") { dragSource(item, n); if (n.kind === "folder") dropTarget(item, n); }
  return item;
}

function pick(n, e) {
  if (e.shiftKey && anchor) {
    const ids = [...ui.files.querySelectorAll(".item")].map((i) => i.dataset.id), [a, b] = [ids.indexOf(anchor), ids.indexOf(n.id)].sort((x, y) => x - y);
    picked = new Set(ids.slice(a, b + 1));
  } else if (e.ctrlKey || e.metaKey || (e.type === "click" && picked.size && matchMedia("(pointer: coarse)").matches)) { picked.has(n.id) ? picked.delete(n.id) : picked.add(n.id); anchor = n.id; } else { picked = new Set([n.id]); anchor = n.id; }
  mark();
}
const paint = () => { for (const item of ui.files.querySelectorAll(".item")) item.classList.toggle("on", picked.has(item.dataset.id)); };
/** Dragging from an empty spot draws a box that selects. In the list, that is anywhere but the icon and the name. */
function boxSelect(scroll, cards) {
  scroll.addEventListener("pointerdown", (e) => {
    if (e.button || e.pointerType !== "mouse" || e.offsetX > scroll.clientWidth && e.target === scroll) return;
    const item = e.target.closest(".item");
    if (e.target.closest("button") || (item && (picked.has(item.dataset.id) || cards || e.target.closest(".tile, b, .small")))) return;
    const at = (p) => { const r = scroll.getBoundingClientRect(); return [p.clientX - r.left + scroll.scrollLeft, p.clientY - r.top + scroll.scrollTop]; };
    const [x, y] = at(e), before = e.ctrlKey || e.metaKey || e.shiftKey ? new Set(picked) : new Set(), box = el("div", { class: "box" });
    let last = e, frame = 0;
    const stretch = () => {
      const view = scroll.getBoundingClientRect(), over = last.clientY > view.bottom - 24 ? last.clientY - view.bottom + 24 : Math.min(0, last.clientY - view.top - 24);
      if (over) scroll.scrollTop += Math.max(-18, Math.min(18, over));
      const [a, b] = at(last), limit = Math.max(scroll.scrollHeight, scroll.clientHeight), bottom = Math.min(limit, Math.max(y, b)), top = Math.max(0, Math.min(y, b));
      Object.assign(box.style, { left: `${Math.min(x, a)}px`, top: `${top}px`, width: `${Math.abs(a - x)}px`, height: `${bottom - top}px` });
      const area = box.getBoundingClientRect();
      picked = new Set(before);
      for (const i of scroll.querySelectorAll(".item")) { const r = i.getBoundingClientRect(); if (r.left < area.right && r.right > area.left && r.top < area.bottom && r.bottom > area.top) picked.add(i.dataset.id); }
      paint();
      frame = requestAnimationFrame(stretch);
    };
    const move = (m) => {
      last = m;
      if (!frame && Math.hypot(m.clientX - e.clientX, m.clientY - e.clientY) > 5) { scroll.append(box); stretch(); }
    };
    const noDrag = (d) => d.preventDefault(); // the row itself stays where it is
    const end = () => {
      removeEventListener("pointermove", move); removeEventListener("pointerup", end); removeEventListener("pointercancel", end);
      scroll.removeEventListener("dragstart", noDrag, true);
      if (!frame) return;
      cancelAnimationFrame(frame);
      box.remove();
      const swallow = (c) => c.stopPropagation(); // the click that comes with letting go
      addEventListener("click", swallow, true);
      setTimeout(() => removeEventListener("click", swallow, true));
      anchor = [...picked].at(-1) || null;
      mark();
    };
    addEventListener("pointermove", move); addEventListener("pointerup", end); addEventListener("pointercancel", end);
    scroll.addEventListener("dragstart", noDrag, true);
  });
}
function mark() {
  paint();
  const some = selection();
  if (!ui.dock) return;
  ui.dock.hidden = !some.length;
  if (some.length) ui.dock.replaceChildren(el("span", { class: "num" }, `${some.length} selected`),
    ...actionsFor(some).filter((a) => a && ["Share", "Download", "Move", "Move to trash", "Restore", "Delete for good"].includes(a[1])).map(([i, l, run]) => el("button", { type: "button", onclick: run, title: l, "aria-label": l }, icon(i), el("span", {}, l === "Move to trash" ? "Trash" : l))),
    el("button", { type: "button", title: "Clear selection", "aria-label": "Clear selection", onclick: () => { picked.clear(); mark(); } }, icon("close")));
  drawDetails();
}

async function drawSettings() {
  const here = view, section = sections().find((s) => s.id === view.id), body = el("div", { class: "col" }, el("p", { class: "muted" }, "Loading…"));
  ui.dock = null;
  drawDetails();
  ui.files.replaceChildren(el("div", { class: "settings" }, el("div", {}, el("div", { class: "row" }, iconButton("menu", "All settings", () => ui.side.classList.toggle("open"), "only-small"), el("h1", {}, section.label)), body)));
  const draw = async () => {
    const content = await attempt(() => section.draw(draw));
    if (view === here && content) body.replaceChildren(...[content].flat(Infinity).filter(Boolean));
  };
  await draw();
}

// ---- actions ---------------------------------------------------------------------

function actionsFor(some) {
  const n = some[0], single = some.length === 1, edit = some.every((x) => can(x, "editor"));
  if (view.page === "trash") {
    return [["restore", "Restore", () => change(async () => { for (const x of some) await post(`/nodes/${x.id}/restore`); }, "Restored")],
      ["trash", "Delete for good", async () => { if (await confirm("Delete for good?", `${single ? `“${n.name}”` : `${some.length} items`} can't be brought back after this.`, "Delete for good")) await change(async () => { for (const x of some) await del(`/nodes/${x.id}?forever=true`); }); }]];
  }
  return [
    single && [n.kind === "folder" ? "folder" : "file", "Open", () => openNode(n)], single && can(n, "manager") && n.parent_id && ["share", "Share", () => shareDialog(n, me, () => refresh(true))],
    ["download", "Download", () => downloadNodes(some)], canSaveAs && ["folder", "Download as…", () => downloadNodes(some, addDownloadAs)], "-",
    single && edit && ["edit", "Rename", () => rename(n)], edit && ["move", "Move", () => moveDialog(some)], single && ["copy", "Make a copy", () => change(() => post(`/nodes/${n.id}/copy`, { parent_id: can(n, "editor") && folder && can(folder, "editor") ? folder.id : me.root_id }), "Copied")],
    ["star", n.starred ? "Remove star" : "Add star", () => change(async () => { for (const x of some) await put(`/nodes/${x.id}/star`, { on: !n.starred }); })],
    single && ["info", "Details", () => { showDetails = true; drawFiles(); drawDetails(); }], single && view.page !== "folder" && n.parent_id && ["folder", "Show in folder", () => go(n.parent_id)], "-",
    edit && ["trash", "Move to trash", () => trash(some.map((x) => x.id))],
    single && view.page === "shared" && n.shared_by && ["lock", `Block ${n.shared_by}`, () => block(n)],
  ];
}
function itemMenu(e, n) {
  e.preventDefault();
  e.stopPropagation();
  const some = picked.has(n.id) ? selection() : [n];
  const r = e.currentTarget?.getBoundingClientRect?.();
  menu(e.clientX || r.left, e.clientY || r.bottom, actionsFor(some.length ? some : [n]));
}
async function block(n) {
  const text = "You two can't share with each other any more, and what you already shared is hidden on both sides. No files are deleted. You can undo this under Settings > Sharing.";
  if (await confirm(`Block ${n.shared_by}?`, text, "Block")) await change(() => post("/me/contacts", { kind: "blocked", node_id: n.id }), `${n.shared_by} is blocked`);
}
async function rename(n) { const name = await ask("Rename", "Name", n.name, "Rename"); if (name && name !== n.name) await change(() => patch(`/nodes/${n.id}`, { name })); }
const trash = (ids) => change(async () => { for (const id of ids) await del(`/nodes/${id}`); }, [ids.length === 1 ? "Moved to the trash" : `${ids.length} items moved to the trash`, "Undo", () => change(async () => { for (const id of ids) await post(`/nodes/${id}/restore`); })]);
const move = (ids, target) => change(async () => { for (const id of ids) if (id !== target.id) await patch(`/nodes/${id}`, { parent_id: target.id }); }, `Moved to ${target.name}`);
function downloadNodes(some, add = addDownload) {
  const href = some.length === 1 ? nodeUrls(some[0]).download : `/api/zip?ids=${some.map((n) => n.id).join(",")}`;
  const [n] = some;
  add(some.length === 1 ? (n.kind === "file" ? n.name : `${n.name}.zip`) : "Strontium Cloud.zip", href);
}
function moveDialog(some) {
  folderDialog(some.length === 1 ? `Move “${some[0].name}”` : `Move ${some.length} items`, "Move here", (target) => move(some.map((n) => n.id), target), some.map((n) => n.id));
}
/** Pick a folder in the cloud. done gets the folder. */
function folderDialog(title, action, done, hidden = []) {
  let target = null;
  const tree = el("div", { class: "col tight" }), expanded = new Set(), ok = button(action, () => { box.close(); done(target); }, "primary");
  ok.disabled = true;
  const draw = async () => {
    const rows = [];
    const add = async (n, depth, iconName) => {
      const row = el("button", { class: `nav ${target?.id === n.id ? "on" : ""}`, type: "button", onclick: () => { target = n; ok.disabled = false; expanded.has(n.id) ? expanded.delete(n.id) : expanded.add(n.id); draw(); } },
        el("span", { class: `twist ${expanded.has(n.id) ? "open" : ""}` }, icon("chevron")), icon(iconName || "folder"), el("span", { class: "cut" }, n.name));
      row.style.paddingLeft = `${4 + depth * 16}px`;
      rows.push(row);
      if (expanded.has(n.id)) for (const c of (await get(`/nodes/${n.id}/children`)).filter((c) => c.kind === "folder" && !hidden.includes(c.id))) await add(c, depth + 1);
    };
    for (const d of drives.filter((d) => CAN[d.role] >= 3)) await add({ id: d.root_id, name: d.name }, 0, d.kind === "personal" ? "drive" : "shared-drive");
    tree.replaceChildren(...rows);
  };
  attempt(draw);
  const box = dialog(title, tree, { footer: [button("Cancel", () => box.close()), ok] });
}
whenChanging((done) => folderDialog("Upload to another folder", "Use this folder", (n) => done(n.id)));
function openNode(n) { if (view.page === "trash") { toast("Restore it from the trash to open it."); return; } n.kind === "folder" ? go(n.id) : openFile(n); }
function openFile(n) {
  const files = sorted().filter((x) => x.kind === "file");
  preview = openPreview(files.includes(n) ? files : [n], n, {
    urls: nodeUrls, live: true, save: (node) => downloadNodes([node]), onclose: () => { preview = null; refresh(true); },
    actions: (node, close) => [can(node, "manager") && iconButton("share", "Share", () => shareDialog(node, me)), iconButton("info", "Comments and details", () => { close(); picked = new Set([node.id]); showDetails = true; drawFiles(); drawDetails(); })].filter(Boolean),
  });
}

function dragSource(row, n) {
  if (!can(n, "editor")) return;
  row.draggable = true;
  row.addEventListener("dragstart", (e) => {
    const ids = picked.has(n.id) ? [...picked] : [n.id];
    e.dataTransfer.setData("strontium/nodes", JSON.stringify(ids));
    e.dataTransfer.effectAllowed = "move";
  });
}
function dropTarget(row, target) {
  if (!can(target, "editor")) return;
  const wants = (e) => e.dataTransfer.types.includes("strontium/nodes") || e.dataTransfer.types.includes("Files");
  row.addEventListener("dragover", (e) => { if (wants(e)) { e.preventDefault(); e.stopPropagation(); row.classList.add("drop"); } });
  row.addEventListener("dragleave", () => row.classList.remove("drop"));
  row.addEventListener("drop", (e) => {
    if (!wants(e)) return;
    e.preventDefault();
    row.classList.remove("drop");
    document.querySelector(".dropzone")?.remove();
    const ids = e.dataTransfer.getData("strontium/nodes");
    if (ids) { e.stopPropagation(); move(JSON.parse(ids), target); } else { e.stopPropagation(); dropUpload(e.dataTransfer, target.id); }
  });
}
addEventListener("keydown", (e) => {
  if (!me || preview || document.querySelector("dialog[open], .menu") || /INPUT|TEXTAREA|SELECT/.test(e.target.tagName)) return;
  const some = selection(), items = [...ui.files.querySelectorAll(".item")], at = items.findIndex((i) => i === document.activeElement);
  const command = e.ctrlKey || e.metaKey;
  if ((e.key === "ArrowDown" || e.key === "ArrowUp") && items.length && ui.files.contains(document.activeElement)) {
    e.preventDefault();
    const next = items[Math.max(0, Math.min(items.length - 1, at + (e.key === "ArrowDown" ? 1 : -1)))];
    next.focus();
    pick(nodes.find((n) => n.id === next.dataset.id), e.shiftKey ? e : {});
  } else if (e.key === "Enter" && at >= 0) openNode(nodes.find((n) => n.id === items[at].dataset.id));
  else if (e.key === "Delete" && some.length && view.page !== "trash" && some.every((n) => can(n, "editor"))) trash(some.map((n) => n.id));
  else if (e.key === "F2" && some.length === 1 && can(some[0], "editor")) rename(some[0]);
  else if (command && e.key === "a") { e.preventDefault(); picked = new Set(nodes.map((n) => n.id)); mark(); } else if (command && (e.key === "x" || e.key === "c") && some.length) { clip = { ids: some.map((n) => n.id), cut: e.key === "x" }; toast(e.key === "x" ? "Cut" : "Copied"); } else if (command && e.key === "v" && clip && folder) {
    const { ids, cut } = clip;
    if (cut) { clip = null; move(ids, folder); } else change(async () => { for (const id of ids) await post(`/nodes/${id}/copy`, { parent_id: folder.id }); }, "Pasted");
  } else if (e.key === "/") { e.preventDefault(); ui.search.focus(); } else if (e.key === "Escape") { picked.clear(); mark(); }
});

// ---- details ----------------------------------------------------------------------

let detailTab = "Details";
function drawDetails() {
  if (!showDetails || view.page === "settings") { ui.details.remove(); return; }
  if (!ui.details.isConnected) ui.main.append(ui.details);
  const n = selection()[0] || folder;
  const key = n ? `${n.id} ${n.version} ${n.modified_at} ${n.name} ${detailTab} ${revision}` : "";
  if (ui.details.dataset.key === key) return;
  ui.details.dataset.key = key;
  if (!n) { ui.details.replaceChildren(el("header", {}, el("h2", { class: "grow" }, "Details"), iconButton("close", "Close", closeDetails)), el("div", { class: "body muted" }, "Select a file or folder to see its details.")); return; }
  const body = el("div", { class: "body col" });
  const names = n.kind === "file" ? ["Details", "Comments", "Versions", "Activity"] : ["Details", "Comments", "Activity"];
  if (!names.includes(detailTab)) detailTab = "Details";
  ui.details.replaceChildren(el("header", {}, typeIcon(n), el("h2", { class: "grow cut" }, n.name), iconButton("close", "Close", closeDetails)),
    el("div", { class: "tabs" }, names.map((t) => el("button", { type: "button", class: t === detailTab ? "on" : "", onclick: () => { detailTab = t; drawDetails(); } }, t))), body);
  attempt(async () => {
    if (n.trashed_at) { body.append(el("p", { class: "muted" }, "This item is in the trash.")); return; }
    const parts = await { Details: facts, Comments: comments, Versions: versions, Activity: activity }[detailTab](n);
    body.replaceChildren(...parts.flat(3).filter(Boolean));
  });
}
const closeDetails = () => { showDetails = false; drawFiles(); drawDetails(); };
const again = () => { ui.details.dataset.key = ""; drawDetails(); };
async function facts(n) {
  const full = n.path ? n : await get(`/nodes/${n.id}`), row = (label, value) => value && [el("dt", {}, label), el("dd", {}, value)];
  return [
    typeOf(n) === "photo" && el("div", { class: "thumb" }, el("img", { src: nodeUrls(n).thumb, alt: "" })),
    el("dl", { class: "facts" }, row("Kind", n.kind === "folder" ? "Folder" : n.mime), row("Size", n.kind === "file" && size(n.size)), row("Location", full.path.slice(0, -1).map((p) => p.name).join(" / ")),
      row("Changed", `${fullDate(n.modified_at)}${n.modified_by ? ` by ${n.modified_by}` : ""}`), row("Created", `${fullDate(n.created_at)}${n.created_by ? ` by ${n.created_by}` : ""}`), row("Your access", { viewer: "Can view", commenter: "Can comment", editor: "Can edit", manager: "Full access" }[n.role]), row("SHA-256", n.sha256)),
    can(n, "manager") && n.parent_id && button("Share", () => shareDialog(n, me, () => refresh(true)), "", "share"),
  ];
}
async function comments(n) {
  const list = await get(`/nodes/${n.id}/comments`), text = el("textarea", { rows: 3, placeholder: "Write a comment", "aria-label": "Comment" });
  return [
    list.map((c) => el("div", { class: "said" }, avatar({ display_name: c.by }), el("div", { class: "grow" }, el("div", { class: "row" }, el("strong", {}, c.by || "Deleted account"), el("span", { class: "muted small grow" }, when(c.created_at)),
      (c.mine || can(n, "manager")) && iconButton("trash", "Delete comment", () => attempt(async () => { await del(`/nodes/${n.id}/comments/${c.id}`); again(); }))), el("p", {}, c.body)))),
    !list.length && el("p", { class: "muted" }, "No comments yet."),
    can(n, "commenter") && [text, button("Comment", () => attempt(async () => { if (text.value.trim()) { await post(`/nodes/${n.id}/comments`, { body: text.value }); again(); } }), "primary")],
  ];
}
async function versions(n) {
  return (await get(`/nodes/${n.id}/versions`)).map((v) => el("div", { class: "row" }, el("div", { class: "grow" }, el("div", {}, fullDate(v.created_at)), el("div", { class: "muted small" }, [v.number === n.version && "Current version", v.by, size(v.size), v.note].filter(Boolean).join(", "))),
    iconButton("download", "Download this version", () => addDownload(n.name.replace(/(\.[^.]*)?$/, (ext) => ` (version ${v.number})${ext}`), `/api/nodes/${n.id}/content?version=${v.number}&download=true`)),
    can(n, "editor") && v.number !== n.version && iconButton("restore", "Restore this version", () => change(() => post(`/nodes/${n.id}/versions/${v.number}/restore`), "Version restored"))));
}
async function activity(n) {
  return (await get(`/nodes/${n.id}/activity`)).map((a) => el("div", {}, el("strong", {}, a.by || "Someone"), ` ${a.action} ${a.detail}`, el("div", { class: "muted small" }, fullDate(a.at))));
}

// ---- uploads ------------------------------------------------------------------------

whenIdle(() => refresh(true));
function uploadFile(file, parent, options = {}) {
  addUpload(file.name, file.size, parent, (t, progress, signal) => upload(file, { parent_id: t.target, name: safeName(file.name), modified_at: Math.max(0, file.lastModified / 1000), ...options }, progress, signal, t.settle));
}
/** Zip, send, and let the server unpack. A very large folder goes in several parts, which the server puts together. */
function uploadFolder(name, files, folders, parent) {
  const total = files.reduce((n, f) => n + f.file.size, 0) || 1;
  addUpload(name, total, parent, async (t, progress, signal) => {
    const loads = zipLoads(files, folders), top = safeName(name);
    let before = 0;
    for (const [i, load] of loads.entries()) {
      const share = loads.length === 1 ? 1 : load.files.reduce((n, f) => n + f.file.size, 0) / total, which = loads.length > 1 ? ` part ${i + 1} of ${loads.length}` : "";
      const at = (part, step) => progress(before + share * part, step);
      if (load.alone) {
        const [{ path, file }] = load.files, steps = path.split("/");
        let folder = t.settle();
        for (const step of [top, ...steps.slice(0, -1)]) folder = (await post("/folders", { parent_id: folder, name: step, exist_ok: true })).id;
        await upload(file, { parent_id: folder, name: steps.at(-1), modified_at: Math.max(0, file.lastModified / 1000) }, (p) => at(p, `Uploading${which}`), signal);
      } else {
        const zip = await zipFolder(load.files, load.folders, (p) => at(p * 0.15, `Packing${which}`), signal);
        await upload(zip, { parent_id: t.target, name: top, unpack: true }, (p) => at(0.15 + p * 0.65, p < 1 ? `Uploading${which}` : "Checking on the server"), signal, t.settle,
          (n, count) => at(0.8 + (0.19 * n) / count, `Unpacking on the server, ${n.toLocaleString("en")} of ${count.toLocaleString("en")}`));
      }
      before += share;
    }
  });
}
function pickFiles(parent, asFolder = false) {
  const chooser = el("input", { type: "file", multiple: true });
  if (asFolder) chooser.webkitdirectory = true;
  chooser.addEventListener("change", () => {
    const files = [...chooser.files];
    if (!asFolder) { files.forEach((f) => uploadFile(f, parent)); return; }
    if (files.length) uploadFolder(files[0].webkitRelativePath.split("/")[0], files.map((file) => ({ file, path: file.webkitRelativePath.split("/").slice(1).map(safeName).join("/") })), [], parent);
  });
  chooser.click();
}
async function dropUpload(data, parent) {
  const entries = [...data.items].map((i) => i.webkitGetAsEntry?.()).filter(Boolean); // must be read before the first await
  for (const entry of entries) {
    if (entry.isFile) { entry.file((f) => uploadFile(f, parent)); continue; }
    const files = [], folders = [];
    const walk = async (dir, prefix) => {
      const reader = dir.createReader();
      for (;;) {
        const batch = await new Promise((ok, no) => reader.readEntries(ok, no));
        if (!batch.length) break;
        for (const item of batch) {
          const path = prefix + safeName(item.name);
          if (item.isDirectory) { folders.push(path); await walk(item, path + "/"); } else files.push({ path, file: await new Promise((ok, no) => item.file(ok, no)) });
        }
      }
    };
    await attempt(async () => { await walk(entry, ""); uploadFolder(entry.name, files, folders, parent); });
  }
}
function backupPhotos() {
  const chooser = el("input", { type: "file", multiple: true, accept: "image/*,video/*" });
  chooser.addEventListener("change", () => attempt(async () => {
    const files = [...chooser.files], months = new Map();
    let skipped = 0;
    const make = async (parent, name) => (await post("/folders", { parent_id: parent, name, exist_ok: true })).id;
    const root = await make(me.root_id, "Photos");
    for (const file of files) {
      const taken = new Date(file.lastModified), key = `${taken.getFullYear()}/${String(taken.getMonth() + 1).padStart(2, "0")}`;
      if (!months.has(key)) {
        const id = await make(await make(root, key.slice(0, 4)), key.slice(5));
        months.set(key, { id, known: new Set((await get(`/nodes/${id}/children`)).map((n) => `${n.name} ${n.size}`)) });
      }
      const month = months.get(key);
      if (month.known.has(`${safeName(file.name)} ${file.size}`)) { skipped++; continue; }
      uploadFile(file, month.id, { on_conflict: "rename" });
    }
    if (skipped) toast(`${skipped} photos were already backed up`);
  }));
  chooser.click();
}

start();
