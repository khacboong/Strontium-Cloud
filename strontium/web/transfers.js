// Uploads and downloads, with progress, pause and stop. The panel sits in the corner of the page.
import { download, get } from "./api.js";
import { button, el, icon, iconButton, size, toast } from "./ui.js";

const AT_ONCE = 3;
const IN_MEMORY = matchMedia("(pointer: coarse)").matches ? 200e6 : 500e6; // larger downloads go straight to the disk
const list = [];
const CLOSE_AFTER = 3000; // milliseconds that a finished transfer stays
let active = 0, small = false, panel = null, timer = null, idle = () => {};
const heading = el("span", { class: "grow" }), rows = el("ul", {});

const isBusy = (t) => t.state === "busy" || t.state === "waiting";
const duration = (s) => (s < 60 ? `${Math.round(s)} s` : s < 3600 ? `${Math.floor(s / 60)} min ${Math.round(s % 60)} s` : `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min`);

/** Called when nothing is left to do, because the list of files may have changed. */
export const whenIdle = (action) => { idle = action; };
let pickFolder = () => {};
/** What lets the person pick a folder in the cloud. It calls done(id). */
export const whenChanging = (pick) => { pickFolder = pick; };
const places = new Map(); // cloud folders in words, by id
export const canSaveAs = Boolean(window.showSaveFilePicker); // Chrome and Edge, on this computer or over HTTPS

function speedOf(t) {
  const [first, last] = [t.samples[0], t.samples.at(-1)];
  return t.samples.length < 2 || performance.now() - last[0] > 5000 ? 0 : (1000 * (last[1] - first[1])) / Math.max(1, last[0] - first[0]);
}
function clock(t, on) {
  if (t.since) t.active += performance.now() - t.since;
  t.since = on ? performance.now() : 0;
}
function statusOf(t) {
  if (!isBusy(t)) return t.message || "Done and checked";
  if (t.stop.signal.aborted) return "Stopping";
  if (t.paused) return "Paused";
  if (t.state === "waiting") return "Waiting for the others";
  return t.step || (t.up ? "Uploading" : t.total && t.done >= t.total ? "Checking the file" : t.done ? "Downloading" : "Starting");
}
function setPaused(t, on) {
  if (!isBusy(t) || t.paused === on) return;
  t.paused = on;
  t.samples = [];
  if (t.state === "busy") clock(t, !on);
  if (on) { t.resumed = new Promise((go) => { t.go = go; }); t.link?.abort(); } else { t.go(); t.resumed = null; pump(); }
  draw();
}
function stop(t) {
  t.stop.abort();
  t.go?.();
  t.paused = false;
  if (t.state === "waiting") remove(t); else draw();
}

/** Puts the path of a cloud folder in words. */
async function findPlace(t) {
  const id = t.target;
  if (!places.has(id)) places.set(id, get(`/nodes/${id}`).then((n) => n.path.map((p) => p.name).join(" / "), () => ""));
  const path = await places.get(id);
  if (t.target === id) { t.where = path; draw(); }
}
const movable = (t) => t.state !== "done" && !(isBusy(t) && t.settled) && (t.up || (canSaveAs && !(isBusy(t) && t.direct)));
async function change(t) {
  const use = (action) => { if (list.includes(t) && movable(t)) action(); else toast("It was already finished, so it stayed in the first folder."); };
  if (t.up) { pickFolder((id) => use(() => { t.target = id; findPlace(t); })); return; }
  let handle;
  try { handle = await window.showSaveFilePicker({ suggestedName: t.name }); } catch { return; } // closed without a choice
  use(() => { t.handle = handle; t.where = `The folder you chose, as ${handle.name}`; draw(); });
}

function build(t) {
  const facts = {}, table = el("dl", {}), where = el("span", { class: "grow" }), changer = el("button", { class: "link-btn", type: "button", title: "Choose another folder. What is already transferred isn't lost.", onclick: () => change(t) }, "Change");
  for (const name of ["Status", t.up ? "Uploaded" : "Downloaded", "Speed", "Time left", "Running for"]) table.append(el("dt", {}, name), facts[name] = el("dd", {}));
  table.append(el("dt", {}, t.up ? "Goes to" : "Saves to"), el("dd", { class: "row tight" }, where, changer));
  const fill = el("i"), percent = el("b", { class: "num" }), line = el("div", { class: "small muted" }), quick = el("span", { class: "quick" }), actions = el("div", { class: "row wrap" });
  const fold = el("button", { type: "button", class: "name", "aria-expanded": "false", onclick: () => { t.open = !t.open; draw(); } }, icon(t.up ? "upload" : "download"), el("span", { class: "cut grow" }, t.name), percent, icon("down", "fold"));
  const details = el("div", { class: "more" }, table, actions);
  t.row = el("li", {}, el("div", { class: "row tight" }, fold, quick), el("div", { class: "meter" }, fill), line, details);
  let shown = "";
  t.draw = () => {
    const status = statusOf(t), busy = isBusy(t), speed = busy && !t.paused ? speedOf(t) : 0, part = t.total ? Math.min(1, t.done / t.total) : t.state === "done" ? 1 : 0;
    const amount = t.total ? `${size(t.done)} of ${size(t.total)}` : size(t.done), share = `${Math.floor(part * 100)}%`;
    fill.style.width = `${part * 100}%`;
    percent.textContent = t.total || t.state === "done" ? share : "";
    line.textContent = busy && !t.paused && t.done ? [amount, t.step && !t.step.startsWith("Uploading") ? t.step : speed && `${size(speed)}/s`].filter(Boolean).join(", ") : status;
    line.classList.toggle("error", t.state === "error");
    line.hidden = t.open;
    details.hidden = !t.open;
    fold.setAttribute("aria-expanded", String(t.open));
    const values = [status, t.total ? `${amount} (${share})` : amount, speed ? `${size(speed)}/s` : "–", speed && t.total > t.done ? duration((t.total - t.done) / speed) : "–", duration((t.active + (t.since ? performance.now() - t.since : 0)) / 1000)];
    Object.values(facts).forEach((dd, i) => { if (dd.textContent !== values[i]) dd.textContent = values[i]; });
    if (where.textContent !== t.where) where.textContent = t.where;
    changer.hidden = !movable(t);
    const look = `${busy} ${t.paused} ${t.state} ${t.open}`;
    if (look === shown) return; // buttons stay in place while someone is about to press them
    shown = look;
    const word = t.paused ? "Resume" : "Pause", flip = () => setPaused(t, !t.paused);
    quick.replaceChildren(...(busy && !t.open ? [iconButton(t.paused ? "play" : "pause", `${word} ${t.name}`, flip), iconButton("stop", `Stop ${t.name}`, () => stop(t))] : []));
    actions.replaceChildren(...(busy ? [button(word, flip, "", t.paused ? "play" : "pause"), button("Stop", () => stop(t), "danger", "stop")] : t.state === "error" ? [button("Try again", () => { reset(t); pump(); }, "", "restore")] : []));
  };
  rows.append(t.row);
}

const close = () => { list.length = 0; places.clear(); rows.replaceChildren(); draw(); };
/** What was stopped goes away at once, and what is done a moment later. What failed stays until someone has seen it. */
function remove(t) {
  if (!list.includes(t)) return;
  list.splice(list.indexOf(t), 1);
  t.row.remove();
  if (list.length) draw(); else close();
}
function draw() {
  if (!list.length) { panel?.remove(); panel = null; clearInterval(timer); timer = null; return; }
  const left = list.filter(isBusy).length;
  if (!panel) {
    const fold = iconButton("down", "Make smaller", () => { small = !small; draw(); }), shut = iconButton("close", "Close", close, "shut");
    panel = el("section", { class: "transfers", "aria-label": "Transfers" }, el("header", {}, heading, fold, shut), rows);
  }
  if (!panel.isConnected) document.body.append(panel);
  panel.classList.toggle("small", small);
  panel.querySelector(".shut").hidden = left > 0;
  heading.textContent = left ? `${left} left` : list.some((t) => t.state === "error") ? "Not everything worked" : "Transfers finished";
  list.forEach((t) => t.draw());
  if (left && !timer) timer = setInterval(draw, 1000);
  if (!left) { clearInterval(timer); timer = null; }
}
function reset(t) {
  Object.assign(t, { settled: false, direct: false, state: "waiting", done: 0, step: "", message: "", paused: false, resumed: null, go: null, link: null, stop: new AbortController(), samples: [], active: 0, since: 0 });
}
function add(t) {
  reset(t);
  list.push(t);
  build(t);
  draw();
  pump();
}
async function pump() {
  while (active < AT_ONCE) {
    const t = list.find((x) => x.state === "waiting" && !x.paused);
    if (!t) return;
    active++;
    t.state = "busy";
    clock(t, true);
    draw();
    run(t);
  }
}
async function run(t) {
  try {
    await t.work(t);
    t.state = "done";
    t.done = t.total;
  } catch (e) {
    t.state = "error";
    t.message = e.message;
    if (t.stop.signal.aborted || e.name === "AbortError") remove(t);
  }
  clock(t, false);
  active--;
  draw();
  if (!list.some(isBusy)) idle();
  pump();
  if (t.state === "done") setTimeout(remove, CLOSE_AFTER, t);
}
/** Work calls this now and then. It waits while the transfer is paused. */
async function moved(t, done, step = "") {
  if (t.resumed) await t.resumed; // what is still on its way doesn't count while it says "Paused"
  t.stop.signal.throwIfAborted();
  t.done = done;
  t.step = step;
  const now = performance.now();
  t.samples.push([now, done]);
  while (now - t.samples[0][0] > 4000) t.samples.shift();
  if (now - (t.drawn || 0) > 100) { t.drawn = now; t.draw(); }
}
addEventListener("beforeunload", (e) => { if (active) e.preventDefault(); });

/** work(t, progress, signal) reports the finished part between 0 and 1. t.target is the folder where it goes.
 * t.settle() returns it when only the last step is left. From then on it stays as it is. */
export function addUpload(name, total, target, work) {
  const t = { name, up: true, total, target, where: "", open: false, work: (t) => work(t, (part, step) => moved(t, part * t.total, step), t.stop.signal) };
  t.settle = () => { t.settled = true; t.draw(); return t.target; };
  add(t);
  findPlace(t);
}

function inBrowser(href) {
  const a = el("a", { href, download: "" });
  document.body.append(a);
  a.click();
  a.remove();
}
function memory(t) {
  const parts = [];
  let recent = [], waiting = 0;
  const pack = () => { parts.push(new Blob(recent)); recent = []; waiting = 0; };
  return {
    write(piece) { recent.push(piece); waiting += piece.length; if (waiting > 16e6) pack(); }, // browsers can move a Blob to the disk
    async close() {
      pack();
      t.settled = true;
      if (t.handle) { // the browser writes to a hidden file first, and moves it into place at the end
        try {
          const out = await t.handle.createWritable();
          await out.write(new Blob(parts));
          await out.close();
        } catch (e) { throw new Error(`It couldn't be saved there: ${e.message} Choose another folder and try again.`); }
        return;
      }
      const url = URL.createObjectURL(new Blob(parts, { type: "application/octet-stream" }));
      const a = el("a", { href: url, download: t.name });
      document.body.append(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 60000);
    },
    abort() {},
  };
}
/** Lets the person choose the folder and the name first. */
export async function addDownloadAs(name, href) {
  let handle;
  try { handle = await window.showSaveFilePicker({ suggestedName: name }); } catch { return; } // closed without a choice
  addDownload(name, href, handle);
}
/** Opens the panel with the details of this download. */
export function addDownload(name, href, handle = null) {
  for (const t of list) t.open = false;
  small = false;
  add({
    name, up: false, total: 0, open: true, handle, where: handle ? `The folder you chose, as ${handle.name}` : "Your browser's download folder",
    work: async (t) => {
      const begin = async (total) => {
        t.total = total;
        if (total && total <= IN_MEMORY) return memory(t);
        if (total && canSaveAs) {
          try {
            t.handle ||= await window.showSaveFilePicker({ suggestedName: name });
            const out = await t.handle.createWritable();
            t.direct = true; // it goes straight to the disk, so the place can't change any more
            t.where = `The folder you chose, as ${t.handle.name}`;
            return out;
          } catch (e) { if (e.name === "AbortError") throw e; }
        }
        return null;
      };
      if (await download(href, t, begin, (done) => moved(t, done))) return;
      list.splice(list.indexOf(t), 1);
      t.row.remove();
      inBrowser(href);
      toast("This one is too large for the page, so your browser downloads it. You can pause it in the browser's own list of downloads.");
    },
  });
}
