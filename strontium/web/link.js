// The page behind a public link. Works without an account.
import { get, post } from "./api.js";
import { openPreview } from "./preview.js";
import { attempt, button, el, field, icon, size, typeIcon, typeOf, when } from "./ui.js";

const token = location.pathname.split("/").pop(), base = `/public/${encodeURIComponent(token)}`;
const urls = (n) => ({
  content: `/api${base}/content?node=${n.id}`, download: `/api${base}/content?node=${n.id}&download=true`,
  thumb: `/api${base}/thumb?node=${n.id}&`, preview: `/api${base}/preview?node=${n.id}`,
  video: (part) => `/api${base}/video${part}?node=${n.id}`,
});
const gate = (...inner) => document.body.replaceChildren(el("main", { class: "gate" }, el("form", { onsubmit: (e) => e.preventDefault() }, el("img", { src: "/web/logo.svg", alt: "" }), ...inner)));

async function load(node = "") {
  let data;
  try { data = await get(base + (node && `?node=${node}`)); } catch (e) {
    if (e.code !== "need_password") { gate(el("h1", {}, "This link doesn't work"), el("p", {}, e.message)); return; }
    const password = el("input", { type: "password", autofocus: true }), error = el("p", { class: "error small" });
    gate(el("h1", {}, "This link is protected"), field("Password", password), error,
      el("button", { class: "btn primary", onclick: () => attempt(async () => { await post(`${base}/unlock`, { password: password.value }); load(node); }, error) }, "Open"));
    password.focus();
    return;
  }
  const { item, path, children } = data;
  document.title = item.name;
  const open = (n) => (n.kind === "folder" ? load(n.id) : openPreview(children.length ? children.filter((c) => c.kind === "file") : [n], n, { urls }));
  const row = (n) => el("div", { class: "item", tabindex: 0, onclick: () => open(n), onkeydown: (e) => e.key === "Enter" && open(n) },
    el("div", { class: "name" }, el("span", { class: `tile t-${typeOf(n)}` }, typeIcon(n)), el("div", { class: "grow" }, el("b", { class: "cut" }, n.name), el("div", { class: "muted small" }, when(n.modified_at)))), el("span", { class: "muted num wide-only" }, n.kind === "file" ? size(n.size) : ""),
    el("a", { class: "iconbtn", href: urls(n).download, download: "", title: "Download", "aria-label": `Download ${n.name}`, onclick: (e) => e.stopPropagation() }, icon("download")));
  const crumbs = path.slice(0, -1).flatMap((p, i) => [i > 0 && icon("chevron"), el("button", { class: "crumb cut", onclick: () => load(p.id) }, p.name)]).filter(Boolean);
  const single = item.kind === "file" && el("div", { class: "empty" }, typeOf(item) === "photo" ? el("img", { src: urls(item).thumb + "size=1600", alt: "", class: "shared-photo" }) : typeIcon(item),
    el("h1", {}, item.name), el("p", { class: "muted" }, `${size(item.size)}, shared by ${data.shared_by}`), el("div", { class: "row" }, button("Open", () => open(item)), el("a", { class: "btn primary", href: urls(item).download, download: "" }, "Download")));
  document.body.replaceChildren(el("div", { class: "app link-page" },
    el("header", { class: "top" }, el("div", { class: "brand" }, el("img", { src: "/web/logo.svg", alt: "" }), el("span", {}, "Strontium Cloud")), el("span", { class: "grow" }), el("span", { class: "muted cut" }, `Shared by ${data.shared_by}`)),
    el("main", { class: "main" }, el("div", { class: "files" }, single || [
      el("div", { class: "top" }, el("div", { class: "where" }, crumbs.length > 0 && el("div", { class: "crumbs" }, crumbs), el("h1", { class: "cut" }, item.name)), el("a", { class: "btn", href: urls(item).download, download: "" }, icon("download"), "Download all")),
      el("div", { class: "scroll" }, children.length ? children.map(row) : el("div", { class: "empty" }, el("p", {}, "This folder is empty."))),
    ]))));
}
load();
