// The browser's half of live editing. Must behave exactly like strontium/ot.py.
// Lengths count Unicode code points. "chars" turns a string into something indexable that way.

const pairs = /[\ud800-\udfff]/;
const chars = (s) => (pairs.test(s) ? Array.from(s) : s);
const join = (c) => (typeof c === "string" ? c : c.join(""));
export const length = (s) => chars(s).length;

function push(op, part) {
  if (part === 0 || part === "") return;
  const last = op[op.length - 1];
  if (typeof part === "string") {
    if (typeof last === "string") op[op.length - 1] += part;
    else if (last < 0) {
      if (typeof op[op.length - 2] === "string") op[op.length - 2] += part; else op.splice(op.length - 1, 0, part);
    } else op.push(part);
  } else if (typeof last === "number" && last > 0 === part > 0) op[op.length - 1] += part;
  else op.push(part);
}
export const isNoop = (op) => op.every((p) => p > 0);

export function apply(text, op) {
  const c = chars(text);
  let out = "", pos = 0;
  for (const part of op) {
    if (typeof part === "string") out += part;
    else if (part > 0) { out += join(c.slice(pos, pos + part)); pos += part; } else pos -= part;
  }
  if (pos !== c.length) throw new Error("operation does not fit the document");
  return out;
}

export function diff(oldText, newText) {
  const both = pairs.test(oldText) || pairs.test(newText);
  const a = both ? Array.from(oldText) : oldText, b = both ? Array.from(newText) : newText;
  const limit = Math.min(a.length, b.length);
  let start = 0, end = 0;
  while (start < limit && a[start] === b[start]) start++;
  while (end < limit - start && a[a.length - 1 - end] === b[b.length - 1 - end]) end++;
  const op = [];
  push(op, start); push(op, join(b.slice(start, b.length - end))); push(op, -(a.length - start - end)); push(op, end);
  return op;
}

class Reader {
  constructor(op) { this.parts = [...op]; this.i = 0; }
  peek() { return this.parts[this.i]; }
  take(n) {
    const part = this.parts[this.i];
    if (n === undefined) { this.i++; return part; }
    if (typeof part === "string") {
      const c = chars(part);
      if (c.length === n) { this.i++; return part; }
      this.parts[this.i] = join(c.slice(n));
      return join(c.slice(0, n));
    }
    if (Math.abs(part) === n) { this.i++; return part; }
    this.parts[this.i] = part - Math.sign(part) * n;
    return Math.sign(part) * n;
  }
}

export function compose(a, b) {
  const ra = new Reader(a), rb = new Reader(b), out = [];
  for (;;) {
    const pa = ra.peek(), pb = rb.peek();
    if (pa === undefined && pb === undefined) return out;
    if (pa < 0) { push(out, ra.take()); continue; }
    if (typeof pb === "string") { push(out, rb.take()); continue; }
    if (pa === undefined || pb === undefined) throw new Error("operations do not follow each other");
    const n = Math.min(typeof pa === "string" ? length(pa) : pa, Math.abs(pb));
    const xa = ra.take(n), xb = rb.take(n);
    if (xb > 0) push(out, xa); else if (typeof xa === "number") push(out, -n);
  }
}

/** [a2, b2], so that a then b2 equals b then a2. At the same place, a's text comes first. */
export function transform(a, b) {
  const ra = new Reader(a), rb = new Reader(b), a2 = [], b2 = [];
  for (;;) {
    const pa = ra.peek(), pb = rb.peek();
    if (pa === undefined && pb === undefined) return [a2, b2];
    if (typeof pa === "string") { push(a2, ra.take()); push(b2, length(pa)); continue; }
    if (typeof pb === "string") { push(a2, length(pb)); push(b2, rb.take()); continue; }
    if (pa === undefined || pb === undefined) throw new Error("operations start from different documents");
    const n = Math.min(Math.abs(pa), Math.abs(pb)), xa = ra.take(n), xb = rb.take(n);
    if (xa > 0 && xb > 0) { push(a2, n); push(b2, n); } else if (xa < 0 && xb > 0) push(a2, -n); else if (xb < 0 && xa > 0) push(b2, -n);
  }
}

export function moveCursor(pos, op) {
  let seen = 0, next = pos;
  for (const part of op) {
    if (seen > pos) break;
    if (typeof part === "string") next += length(part);
    else if (part > 0) seen += part;
    else { next -= Math.min(-part, Math.max(0, pos - seen)); seen -= part; }
  }
  return Math.max(0, next);
}
/** Code point position to string index, and back. */
export const toIndex = (text, pos) => (pairs.test(text) ? Array.from(text).slice(0, pos).join("").length : pos);
export const toPos = (text, index) => length(text.slice(0, index));

/** One open document. The editor calls edit() after each change and gets text back through onText. */
export class LiveText {
  constructor(url, { onText, onPeople, onStatus, onFatal }) {
    Object.assign(this, { url, onText, onPeople, onStatus, onFatal });
    this.text = null; this.synced = ""; this.rev = 0; this.flight = null; this.buffer = null; this.people = [];
    this.closed = false; this.delay = 500;
    this.connect();
  }
  connect() {
    this.ws = new WebSocket(this.url);
    this.ws.onmessage = (e) => this.receive(JSON.parse(e.data));
    this.ws.onclose = (e) => {
      if (this.closed) return;
      if (e.code === 4403 || e.code === 4401) { this.onFatal("You no longer have access to this document."); return; }
      if (e.code === 4415) return;
      this.onStatus("Offline. Your changes are kept here and sent when the connection is back.");
      setTimeout(() => this.closed || this.connect(), this.delay);
      this.delay = Math.min(this.delay * 2, 15000);
    };
  }
  close() { this.closed = true; this.ws.close(); }
  get pending() { return Boolean(this.flight || this.buffer); }
  send(message) { if (this.ws.readyState === 1) this.ws.send(JSON.stringify(message)); }
  edit(text) {
    const op = diff(this.text, text);
    if (isNoop(op)) return;
    this.text = text;
    this.onStatus("Saving…");
    if (this.flight) this.buffer = this.buffer ? compose(this.buffer, op) : op;
    else this.launch(op);
  }
  launch(op) {
    this.flight = { op, id: Math.random().toString(36).slice(2) + Date.now().toString(36) };
    this.send({ t: "op", rev: this.rev, op, id: this.flight.id });
  }
  receive(m) {
    if (m.t === "init") {
      this.delay = 500;
      this.you = m.you;
      let text = m.text, mine = null;
      if (this.text !== null) {
        // Reconnected: put the changes the server hasn't seen on top of what it has now.
        if (this.flight && m.ids.includes(this.flight.id)) this.synced = apply(this.synced, this.flight.op);
        [, mine] = transform(diff(this.synced, m.text), diff(this.synced, this.text));
        text = apply(m.text, mine);
      }
      const op = this.text === null ? null : diff(this.text, text);
      this.text = text; this.synced = m.text; this.rev = m.rev; this.flight = this.buffer = null;
      this.onText(text, op, m.can_edit);
      this.onStatus(m.can_edit ? "All changes saved" : "View only");
      this.setPeople(m.people);
      if (mine && !isNoop(mine) && m.can_edit) this.launch(mine);
    } else if (m.t === "ack" || m.t === "op") {
      if (m.rev !== this.rev + 1) { this.send({ t: "resync" }); return; }
      this.rev = m.rev;
      if (m.t === "ack") {
        this.synced = apply(this.synced, this.flight.op);
        this.flight = null;
        if (this.buffer) { const next = this.buffer; this.buffer = null; this.launch(next); }
        return;
      }
      this.synced = apply(this.synced, m.op);
      let op = m.op;
      if (this.flight) [op, this.flight.op] = transform(op, this.flight.op);
      if (this.buffer) [op, this.buffer] = transform(op, this.buffer);
      this.text = apply(this.text, op);
      this.onText(this.text, op, true);
    } else if (m.t === "people") this.setPeople(m.people);
    else if (m.t === "saved") { if (!this.pending) this.onStatus("All changes saved"); }
    else if (m.t === "error") this.onStatus(m.message);
    else if (m.t === "fatal") { this.closed = true; this.onFatal(m.message); }
  }
  setPeople(people) { this.people = people; this.onPeople(people.filter((p) => p.id !== this.you)); }
}
