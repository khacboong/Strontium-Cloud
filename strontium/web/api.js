// Talks to the server. The session is an HttpOnly cookie that scripts can't read.

export class ApiError extends Error {
  constructor(status, body) { super(body.message || "Something went wrong."); this.status = status; this.code = body.code; this.by = body.by; }
}
export const events = new EventTarget();

let askCode = null;
/** What asks for the two-factor code when a change to the account needs it. It returns whether the code was right. */
export const whenCodeNeeded = (ask) => { askCode = ask; };

export async function api(method, path, body, options = {}) {
  const headers = { "X-Strontium": "1" };
  let payload = body;
  if (body !== undefined && !(body instanceof Blob) && !(body instanceof FormData) && !(body instanceof ArrayBuffer)) {
    headers["Content-Type"] = "application/json";
    payload = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch("/api" + path, { method, headers, body: payload, ...options });
  } catch (e) {
    if (e.name === "AbortError") throw e;
    throw new ApiError(0, { message: "Can't reach your cloud. Check that the home computer is on.", code: "offline" });
  }
  if (!response.ok) {
    const error = new ApiError(response.status, await response.json().catch(() => ({ message: `The server answered with error ${response.status}.` })));
    if (error.code === "verify" && askCode && await askCode()) return api(method, path, body, options);
    if (error.code === "signed_out") events.dispatchEvent(new Event("signed_out"));
    throw error;
  }
  return options.raw ? response : response.json();
}
export const get = (path) => api("GET", path);
export const post = (path, body = {}) => api("POST", path, body);
export const put = (path, body = {}) => api("PUT", path, body);
export const patch = (path, body = {}) => api("PATCH", path, body);
export const del = (path) => api("DELETE", path);

const pause = (ms) => new Promise((r) => setTimeout(r, ms));

class Hasher {
  constructor() { this.worker = new Worker("/web/hash.js", { type: "module" }); this.worker.postMessage(["start"]); }
  call(action, buffer) {
    return new Promise((resolve, reject) => {
      this.worker.onmessage = (e) => resolve(e.data);
      this.worker.onerror = () => reject(new Error("The file couldn't be checked."));
      this.worker.postMessage([action, buffer]);
    });
  }
  async finish() { const result = await this.call("end"); this.worker.terminate(); return result; }
}

/** Sends a file in pieces. The server then compares its SHA-256 with ours.
 * place() is asked once everything has arrived, for the folder where it goes. unpacking(done, total) follows a ZIP. */
export async function upload(blob, options, progress, signal, place, unpacking) {
  for (let attempt = 0; ; attempt++) {
    const start = await post("/uploads", { size: blob.size, ...options });
    const hasher = new Hasher();
    try {
      for (let offset = 0; offset < blob.size;) {
        const piece = blob.slice(offset, offset + start.chunk);
        const buffer = await piece.arrayBuffer();
        const [end] = await Promise.all([sendPiece(start.id, new Blob([buffer]), offset, signal, (at) => progress?.(at / blob.size)?.catch(() => {})), hasher.call("sha", buffer.slice(0))]);
        offset = end;
        await progress?.(offset / Math.max(1, blob.size));
      }
      const { sha } = await hasher.finish();
      let result = await post(`/uploads/${start.id}/finish`, { sha256: sha, ...(place && { parent_id: place() }) });
      for (let delay = 150; result.job; delay = Math.min(delay * 1.5, 400)) {
        await pause(delay);
        const job = await get(`/jobs/${result.job}`);
        if (job.state === "error") throw new ApiError(400, job);
        if (job.state === "done") result = job.node;
        else if (job.total) await unpacking?.(job.done, job.total);
      }
      return result;
    } catch (e) {
      if (e.code === "checksum" && attempt < 2) continue;
      throw e;
    } finally { hasher.worker.terminate(); }
  }
}

/** Continues where it stopped after a pause or an interruption, and checks the SHA-256 at the end.
 * begin(size) returns where to write, or null when the browser should do the download. */
export async function download(href, t, begin, progress) {
  const hasher = new Hasher();
  let done = 0, total = 0, etag = "", expected = "", out = null;
  try {
    for (let tries = 0; ;) {
      if (t.resumed) await t.resumed;
      t.stop.signal.throwIfAborted();
      const link = t.link = new AbortController(), stop = () => link.abort();
      t.stop.signal.addEventListener("abort", stop);
      try {
        const headers = { "X-Strontium": "1", ...(done && { Range: `bytes=${done}-`, "If-Range": etag }) };
        const response = await api("GET", href.replace(/^\/api/, ""), undefined, { raw: true, signal: link.signal, headers });
        if (done && response.status !== 206) throw new ApiError(400, { message: "The file changed while it was downloading. Try again." });
        if (!out) {
          total = Number(response.headers.get("content-length"));
          etag = response.headers.get("etag") || "";
          expected = response.headers.get("x-content-sha256");
          out = await begin(total);
          if (!out) { link.abort(); return false; }
        }
        const reader = response.body.getReader();
        for (let next; !(next = await reader.read()).done;) {
          const piece = next.value;
          await Promise.all([out.write(piece), hasher.call("sha", piece.slice().buffer)]);
          done += piece.length;
          tries = 0;
          await progress(done);
        }
        if (done < total) throw new ApiError(0, { message: "The download was interrupted." });
        break;
      } catch (e) {
        if (t.stop.signal.aborted) throw new DOMException("Stopped", "AbortError");
        if (t.paused || (e.name === "AbortError" && link.signal.aborted)) continue; // paused, and maybe already resumed
        if (!(e instanceof TypeError || e.status === 0) || !etag || ++tries > 6) throw e;
        await pause(Math.min(500 * 2 ** tries, 15000));
      } finally { t.stop.signal.removeEventListener("abort", stop); }
    }
    const { sha } = await hasher.finish();
    if (expected && sha !== expected) throw new ApiError(400, { message: "The download was damaged. Try again." });
    await out.close();
    return true;
  } catch (e) {
    await out?.abort();
    throw e;
  } finally { hasher.worker.terminate(); }
}

async function sendPiece(id, piece, offset, signal, moved) {
  const end = offset + piece.size;
  let at = offset;
  for (let tries = 0; at < end;) {
    let sending = true;
    (async () => { // fetch() doesn't tell how far it is, so ask the server what has arrived
      for (;;) {
        await pause(250);
        const seen = sending && await get(`/uploads/${id}`).catch(() => null);
        if (!sending) return;
        if (seen && seen.offset > at) moved(seen.offset);
      }
    })();
    try {
      at = (await api("PUT", `/uploads/${id}?offset=${at}`, piece.slice(at - offset), { signal })).offset;
    } catch (e) {
      if (e.name === "AbortError" || ++tries > 6 || !(e.status === 0 || e.status >= 500 || e.code === "wrong_offset")) throw e;
      await pause(Math.min(1000 * 2 ** tries, 20000));
      at = (await get(`/uploads/${id}`).catch(() => ({ offset: at }))).offset;
    } finally { sending = false; }
  }
  return at;
}

export const safeName = (name) => name.replace(/[\\/:*?"<>|\u0000-\u001f\u007f]/g, "_").trim().replace(/\.+$/, "_") || "_";

/** Packs a folder into one ZIP. File contents are only read when they're sent, so memory use stays low.
 * files: [{path: "sub/a.txt", file: File}], folders: ["sub/empty"] */
export async function zipFolder(files, folders, progress, signal) {
  const total = files.reduce((n, f) => n + f.file.size, 0);
  const parts = [], central = [], text = new TextEncoder();
  let offset = 0, done = 0;
  const add = (path, size, crc, modified, body) => {
    const name = text.encode(path), d = new Date(Math.max(modified || Date.now(), 315619200000));
    const time = (d.getHours() << 11) | (d.getMinutes() << 5) | (d.getSeconds() >> 1);
    const day = ((d.getFullYear() - 1980) << 9) | ((d.getMonth() + 1) << 5) | d.getDate();
    const common = (view, p) => {
      view.setUint16(p, 20, true); view.setUint16(p + 2, 0x800, true); view.setUint16(p + 4, 0, true);
      view.setUint16(p + 6, time, true); view.setUint16(p + 8, day, true); view.setUint32(p + 10, crc, true);
      view.setUint32(p + 14, size, true); view.setUint32(p + 18, size, true); view.setUint16(p + 22, name.length, true);
    };
    const local = new DataView(new ArrayBuffer(30));
    local.setUint32(0, 0x04034b50, true); common(local, 4);
    parts.push(local.buffer, name); if (body) parts.push(body);
    const entry = new DataView(new ArrayBuffer(46));
    entry.setUint32(0, 0x02014b50, true); entry.setUint16(4, 20, true); common(entry, 6);
    entry.setUint32(42, offset, true);
    central.push(entry.buffer, name);
    offset += 30 + name.length + size;
  };
  for (const folder of folders) add(folder + "/", 0, 0, 0, null);
  // Starting a worker takes longer than reading a small file, so a few of them do all the files.
  const crcs = new Array(files.length), readers = Array.from({ length: Math.min(4, files.length) }, () => new Hasher());
  let next = 0;
  try {
    await Promise.all(readers.map(async (reader) => {
      while (next < files.length) {
        signal?.throwIfAborted();
        const n = next++, { path, file } = files[n], { crc, failed } = await reader.call("file", file);
        if (failed) throw new Error(`“${path}” can't be read.`);
        crcs[n] = crc;
        done += file.size;
        await progress?.(done / Math.max(1, total));
      }
    }));
  } finally { readers.forEach((r) => r.worker.terminate()); }
  files.forEach(({ path, file }, n) => add(path, file.size, crcs[n], file.lastModified, file));
  const directory = new Blob(central), end = new DataView(new ArrayBuffer(22)), count = files.length + folders.length;
  end.setUint32(0, 0x06054b50, true); end.setUint16(8, count, true); end.setUint16(10, count, true);
  end.setUint32(12, directory.size, true); end.setUint32(16, offset, true);
  return new Blob([...parts, directory, end.buffer]);
}
/** A plain ZIP holds up to 4 GB and 65,535 files, so a large folder becomes several. Each is {files, folders}.
 * A file that doesn't fit in any is in one by itself, with alone: true. */
export function zipLoads(files, folders) {
  const loads = [], alone = [];
  let load = null, room = 0;
  const start = () => loads.push(load = { files: [], folders: [] }) && (room = 3.9e9);
  const take = (list, item, bytes) => {
    if (!load || bytes > room || load.files.length + load.folders.length >= 65000) start();
    load[list].push(item);
    room -= bytes;
  };
  for (const f of folders) take("folders", f, 400 + 6 * f.length);
  for (const f of files) {
    const bytes = f.file.size + 400 + 6 * f.path.length;
    if (bytes > 3.9e9) alone.push({ files: [f], folders: [], alone: true }); else take("files", f, bytes);
  }
  if (!load && !alone.length) start(); // an empty folder
  return [...loads, ...alone];
}
