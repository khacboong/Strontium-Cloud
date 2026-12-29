// Opens files right in the page: photos, videos, music, PDFs, documents, and text with live editing.
import { get } from "./api.js";
import { LiveText, moveCursor, toIndex, toPos } from "./ot.js";
import { el, icon, iconButton, typeIcon, typeOf } from "./ui.js";
import { mediaPlayer } from "./video.js";

const COLORS = ["#c2387d", "#17834f", "#c2710c", "#8a46c9", "#0d8192", "#cf3737"];
const TEXT = /\.(txt|md|markdown|log|csv|tsv|jsonl?|xml|html?|css|scss|m?js|jsx|tsx?|py|java|kt|c|h|cc|cpp|hpp|cs|go|rs|rb|php|swift|lua|luau|sh|bash|zsh|ps1|bat|cmd|sql|ya?ml|toml|ini|cfg|conf|tex|srt|vtt|r|dart|vue|svelte|ipynb|gitignore)$/i;
const BROWSER_IMAGES = /^image\/(jpeg|png|gif|webp|avif|bmp)$/;

/** urls: {content, download, thumb, preview, video} for a node. live: whether text opens in the shared editor.
 * save: called for a download, instead of the browser's own. */
export function openPreview(nodes, start, { urls, live = false, save, actions = () => [], onclose }) {
  let index = nodes.indexOf(start), cleanup = () => {};
  const title = el("div", { class: "grow row" }), tools = el("div", { class: "row tight" }), stage = el("div", { class: "stage" });
  const box = el("div", { class: "preview", role: "dialog", "aria-modal": "true", "aria-label": "Preview", tabindex: "-1" },
    el("header", {}, iconButton("back", "Close preview", close), title, tools), stage);

  const saving = (node) => ({ href: urls(node).download, download: "", onclick: (e) => { if (save) { e.preventDefault(); save(node); } } });
  function close() {
    cleanup();
    removeEventListener("keydown", keys, true);
    box.remove();
    onclose?.();
  }
  function step(by) {
    if (!nodes[index + by]) return;
    index += by;
    show();
  }
  function keys(e) {
    if (document.querySelector("dialog[open], .menu")) return;
    if (e.key === "Escape") { close(); e.stopPropagation(); }
    if (/TEXTAREA|VIDEO|AUDIO/.test(e.target.tagName)) return;
    if (e.key === "ArrowRight") step(1);
    if (e.key === "ArrowLeft") step(-1);
  }
  async function show() {
    cleanup();
    cleanup = () => {};
    const node = nodes[index], link = urls(node), type = typeOf(node);
    title.replaceChildren(typeIcon(node), el("strong", { class: "cut" }, node.name));
    tools.replaceChildren(...actions(node, close), el("a", { class: "iconbtn", title: "Download", "aria-label": "Download", ...saving(node) }, icon("download")));
    stage.replaceChildren();
    const nav = [index > 0 && iconButton("chevron", "Previous", () => step(-1), "step prev"),
      index < nodes.length - 1 && iconButton("chevron", "Next", () => step(1), "step next")].filter(Boolean);
    const put = (...items) => stage.replaceChildren(...items, ...nav);
    const none = (text) => put(el("div", { class: "none" }, typeIcon(node), el("p", {}, text), el("a", { class: "btn primary", ...saving(node) }, "Download")));
    const mine = index;

    if (type === "photo") {
      const direct = BROWSER_IMAGES.test(node.mime);
      const image = el("img", { src: direct ? link.content : link.thumb + "size=1600", alt: node.name });
      image.onerror = () => none("This picture can't be shown.");
      put(image);
    } else if (type === "video" || type === "audio") {
      const media = mediaPlayer(type, link, () => { cleanup(); cleanup = () => {}; none(`This browser can't play this ${type === "video" ? "video" : "audio"} format.`); });
      cleanup = () => { media.stop(); media.tools.forEach((tool) => tool.remove()); };
      tools.prepend(...media.tools);
      put(media.player);
    } else if (type === "pdf") {
      put(el("iframe", { src: link.content, title: node.name }));
    } else if (TEXT.test(node.name)) {
      if (live) cleanup = editor(node, put, none);
      else {
        const text = await fetch(link.content).then((r) => (r.ok ? r.text() : Promise.reject())).catch(() => null);
        if (mine !== index) return;
        text === null ? none("This file can't be shown.") : put(el("div", { class: "editor" }, el("textarea", { readOnly: true, value: text, "aria-label": node.name })));
      }
    } else if (/\.(docx?|odt|rtf|xlsx?|ods|pptx?|odp)$/i.test(node.name)) {
      put(el("div", { class: "none" }, el("p", {}, "Preparing the preview…")));
      const response = await fetch(link.preview).catch(() => null);
      if (mine !== index) return;
      if (!response?.ok) { none((await response?.json().catch(() => null))?.message || "This document can't be shown."); return; }
      put(el("iframe", { src: link.preview, title: node.name }));
    } else none("There is no preview for this kind of file.");
  }
  addEventListener("keydown", keys, true);
  document.body.append(box);
  box.focus();
  show();
  return { close };
}

function editor(node, put, none) {
  const area = el("textarea", { readOnly: true, spellcheck: false, "aria-label": node.name });
  const status = el("span", { class: "muted small grow", role: "status" }, "Opening…"), people = el("span", { class: "row tight" });
  put(el("div", { class: "editor" }, el("div", { class: "strip" }, status, people), area));
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  const live = new LiveText(`${scheme}://${location.host}/api/live/${node.id}`, {
    onText(text, op, canEdit) {
      area.readOnly = !canEdit;
      if (area.value === text) return;
      const old = area.value, top = area.scrollTop;
      const places = [area.selectionStart, area.selectionEnd].map((i) => (op ? toIndex(text, moveCursor(toPos(old, i), op)) : 0));
      area.value = text;
      area.setSelectionRange(...places);
      area.scrollTop = top;
    },
    onPeople(others) {
      people.replaceChildren(...others.map((p) => {
        const color = COLORS[[...p.id].reduce((n, c) => n + c.charCodeAt(0), 0) % COLORS.length];
        const chip = el("span", { class: "who" }, p.name);
        chip.style.background = color;
        return chip;
      }));
    },
    onStatus(text) { status.textContent = text; },
    onFatal(text) { none(text); },
  });
  area.addEventListener("input", () => live.edit(area.value));
  area.addEventListener("keydown", (e) => {
    if (e.key === "Tab" && !e.shiftKey && !area.readOnly) { e.preventDefault(); area.setRangeText("\t", area.selectionStart, area.selectionEnd, "end"); live.edit(area.value); }
  });
  let timer;
  area.addEventListener("selectionchange", () => {
    clearTimeout(timer);
    timer = setTimeout(() => live.send({ t: "cursor", pos: toPos(area.value, area.selectionStart) }), 300);
  });
  const warn = (e) => { if (live.pending) e.preventDefault(); };
  addEventListener("beforeunload", warn);
  return () => { removeEventListener("beforeunload", warn); live.close(); };
}

export const nodeUrls = (node) => ({
  content: `/api/nodes/${node.id}/content`, download: node.kind === "folder" ? `/api/zip?ids=${node.id}` : `/api/nodes/${node.id}/content?download=true`,
  thumb: `/api/nodes/${node.id}/thumb?v=${(node.sha256 || "").slice(0, 8)}&`, preview: `/api/nodes/${node.id}/preview`,
  video: (part) => `/api/nodes/${node.id}/video${part}`,
});
export const freshNode = (id) => get(`/nodes/${id}`);
