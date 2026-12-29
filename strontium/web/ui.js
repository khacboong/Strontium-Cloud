// Small building blocks for the pages. Text always goes in as text, never as HTML.

const icons = await (await fetch("/web/icons.json")).json();

export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key === "class") node.className = value;
    else if (key === "data") Object.assign(node.dataset, value);
    else if (key in node && typeof value !== "string") node[key] = value;
    else if (key === "value") node.value = value;
    else node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

export function icon(name, extra = "") {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("class", `icon ${extra}`);
  svg.setAttribute("aria-hidden", "true");
  svg.innerHTML = icons[name]; // from our own icons.json
  return svg;
}

export const button = (label, onclick, kind = "", iconName = null) =>
  el("button", { class: `btn ${kind}`, type: "button", onclick }, iconName && icon(iconName), label);

export const iconButton = (name, label, onclick, extra = "") =>
  el("button", { class: `iconbtn ${extra}`, type: "button", title: label, "aria-label": label, onclick }, icon(name));

export const field = (label, input, hint) =>
  el("label", { class: "field" }, el("span", {}, label), input, hint && el("div", { class: "muted small" }, hint));

export const check = (label, input) => el("label", { class: "check" }, input, el("div", {}, label));

export function choose(options, value, onchange) {
  const select = el("select", { onchange: () => onchange?.(select.value) });
  for (const [key, label] of options) select.append(el("option", { value: key }, label));
  select.value = value;
  return select;
}

export function size(bytes) {
  if (bytes === null || bytes === undefined) return "";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (bytes >= 1000 && i < 4) { bytes /= 1000; i++; }
  return `${i === 0 || bytes >= 100 ? Math.round(bytes) : bytes.toFixed(1)} ${units[i]}`;
}

export function when(seconds) {
  if (!seconds) return "";
  const date = new Date(seconds * 1000), now = new Date();
  if (date.toDateString() === now.toDateString()) return date.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  const year = date.getFullYear() === now.getFullYear() ? undefined : "numeric";
  return date.toLocaleDateString([], { day: "numeric", month: "short", year });
}

export const fullDate = (seconds) => (seconds ? new Date(seconds * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "");

const TYPES = [
  ["doc", /\.(docx?|odt|rtf|txt|md|markdown|tex)$/i], ["sheet", /\.(xlsx?|ods|csv|tsv)$/i], ["slides", /\.(pptx?|odp)$/i],
  ["pdf", /\.pdf$/i], ["archive", /\.(zip|7z|rar|gz|tar|xz|bz2)$/i],
  ["code", /\.(py|js|mjs|ts|tsx|jsx|html?|css|scss|json|xml|ya?ml|toml|ini|sh|bat|ps1|c|h|cc|cpp|hpp|cs|java|kt|go|rs|rb|php|swift|lua|luau|sql|r|dart|vue|svelte|ipynb)$/i],
];
export function typeOf(node) {
  if (node.kind === "folder") return "folder";
  const main = (node.mime || "").split("/")[0];
  if (main === "image") return "photo";
  if (main === "video" || main === "audio") return main;
  return TYPES.find(([, test]) => test.test(node.name))?.[0] || "file";
}
export function typeIcon(node, extra = "") {
  const type = typeOf(node);
  const name = type === "folder" ? (node.shared ? "folder-shared" : "folder-on") : type === "pdf" ? "doc" : type;
  return icon(name, `t-${type} ${extra}`);
}

export function avatar(person, tag = "span", props = {}) {
  const name = person.display_name || person.name || "?";
  const inner = person.has_avatar ? el("img", { src: `/api/users/${person.id}/avatar`, alt: "" }) : [...name][0].toUpperCase();
  return el(tag, { class: "avatar", title: name, ...props }, inner);
}

let openMenu = null;
export function closeMenu() { openMenu?.remove(); openMenu = null; }
export function menu(x, y, entries) {
  closeMenu();
  const box = el("div", { class: "menu", role: "menu" });
  for (const entry of entries.filter(Boolean)) {
    if (entry === "-") { if (box.lastChild && box.lastChild.tagName !== "HR") box.append(el("hr")); continue; }
    const [iconName, label, action] = entry;
    box.append(el("button", { type: "button", role: "menuitem", onclick: () => { closeMenu(); action(); } }, iconName ? icon(iconName) : el("span", { class: "icon" }), label));
  }
  if (box.lastChild?.tagName === "HR") box.lastChild.remove();
  document.body.append(box);
  const rect = box.getBoundingClientRect();
  box.style.left = `${Math.max(8, Math.min(x, innerWidth - rect.width - 8))}px`;
  box.style.top = `${Math.max(8, Math.min(y, innerHeight - rect.height - 8))}px`;
  openMenu = box;
  box.querySelector("button")?.focus({ preventScroll: true });
}
addEventListener("pointerdown", (e) => { if (openMenu && !openMenu.contains(e.target)) closeMenu(); }, true);
addEventListener("keydown", (e) => {
  if (!openMenu) return;
  if (e.key === "Escape") { closeMenu(); e.stopImmediatePropagation(); } // or the preview below would close too
  if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    const all = [...openMenu.querySelectorAll("button")];
    const next = all.indexOf(document.activeElement) + (e.key === "ArrowDown" ? 1 : -1);
    all[(next + all.length) % all.length].focus();
    e.preventDefault();
    e.stopPropagation();
  }
}, true);

let toastTimer;
export function toast(text, actionLabel, action) {
  document.querySelector(".toast")?.remove();
  const box = el("div", { class: "toast", role: "status" }, text,
    actionLabel && el("button", { onclick: () => { box.remove(); action(); } }, actionLabel));
  (document.querySelector("dialog[open]") || document.body).append(box);
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => box.remove(), actionLabel ? 8000 : 4500);
}

export function dialog(title, body, { footer = [], wide = false, onclose } = {}) {
  const box = el("dialog", { class: wide ? "wide" : "" },
    el("header", {}, el("h2", { class: "grow cut" }, title), iconButton("close", "Close", () => box.close())),
    el("div", { class: "body" }, body), footer.length > 0 && el("footer", {}, footer));
  box.addEventListener("close", () => { box.remove(); onclose?.(); });
  document.body.append(box);
  box.showModal();
  return box;
}

/** Runs a server call from a button, and shows what went wrong next to it. */
export async function attempt(work, errorBox) {
  if (errorBox) errorBox.textContent = "";
  try { return await work(); } catch (e) {
    if (errorBox) errorBox.textContent = e.message; else toast(e.message);
    return undefined;
  }
}

export function ask(title, label, value = "", ok = "Save", type = "text") {
  return new Promise((resolve) => {
    const input = el("input", { value, type });
    let answer = null;
    const done = () => { if (input.value.trim()) { answer = type === "password" ? input.value : input.value.trim(); box.close(); } };
    input.addEventListener("keydown", (e) => { if (e.key === "Enter") done(); });
    const box = dialog(title, field(label, input), { footer: [button("Cancel", () => box.close()), button(ok, done, "primary")], onclose: () => resolve(answer) });
    input.focus();
    const dot = value.lastIndexOf(".");
    input.setSelectionRange?.(0, dot > 0 ? dot : value.length);
  });
}

export function confirm(title, text, ok, kind = "danger") {
  return new Promise((resolve) => {
    let answer = false;
    const box = dialog(title, el("p", {}, text), {
      footer: [button("Cancel", () => box.close()), button(ok, () => { answer = true; box.close(); }, kind)], onclose: () => resolve(answer),
    });
  });
}

export async function copyText(text) {
  try { await navigator.clipboard.writeText(text); } catch {
    const area = el("textarea", { value: text });
    (document.querySelector("dialog[open]") || document.body).append(area);
    area.select();
    document.execCommand("copy");
    area.remove();
  }
  toast("Copied");
}
