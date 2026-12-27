// Runs in a worker: SHA-256 for checking uploads, and CRC-32 for ZIP files.
// Browsers offer SHA-256 only for whole files in memory, which fails for large ones.

const K = new Int32Array(64);
const START = new Int32Array(8);
{
  const frac = (x) => ((x - Math.floor(x)) * 2 ** 32) | 0;
  let n = 2, found = 0;
  while (found < 64) {
    let prime = true;
    for (let i = 2; i * i <= n; i++) if (n % i === 0) { prime = false; break; }
    if (prime) { if (found < 8) START[found] = frac(Math.sqrt(n)); K[found++] = frac(Math.cbrt(n)); }
    n++;
  }
}
const CRC = new Uint32Array(256).map((_, n) => { for (let k = 0; k < 8; k++) n = n & 1 ? 0xedb88320 ^ (n >>> 1) : n >>> 1; return n; });
const W = new Int32Array(64);

export class Sha256 {
  constructor() { this.h = START.slice(); this.tail = new Uint8Array(64); this.used = 0; this.total = 0; }
  block(data, p) {
    const h = this.h;
    for (let i = 0; i < 16; i++, p += 4) W[i] = (data[p] << 24) | (data[p + 1] << 16) | (data[p + 2] << 8) | data[p + 3];
    for (let i = 16; i < 64; i++) {
      const x = W[i - 15], y = W[i - 2];
      W[i] = (W[i - 16] + W[i - 7] + (((x >>> 7) | (x << 25)) ^ ((x >>> 18) | (x << 14)) ^ (x >>> 3)) +
        (((y >>> 17) | (y << 15)) ^ ((y >>> 19) | (y << 13)) ^ (y >>> 10))) | 0;
    }
    let a = h[0], b = h[1], c = h[2], d = h[3], e = h[4], f = h[5], g = h[6], q = h[7];
    for (let i = 0; i < 64; i++) {
      const t1 = (q + (((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^ ((e >>> 25) | (e << 7))) + (g ^ (e & (f ^ g))) + K[i] + W[i]) | 0;
      const t2 = ((((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10))) + ((a & b) | (c & (a | b)))) | 0;
      q = g; g = f; f = e; e = (d + t1) | 0; d = c; c = b; b = a; a = (t1 + t2) | 0;
    }
    h[0] += a; h[1] += b; h[2] += c; h[3] += d; h[4] += e; h[5] += f; h[6] += g; h[7] += q;
  }
  add(data) {
    this.total += data.length;
    let p = 0;
    if (this.used) {
      p = Math.min(64 - this.used, data.length);
      this.tail.set(data.subarray(0, p), this.used);
      this.used += p;
      if (this.used < 64) return;
      this.block(this.tail, 0);
      this.used = 0;
    }
    for (; p + 64 <= data.length; p += 64) this.block(data, p);
    this.tail.set(data.subarray(p));
    this.used = data.length - p;
  }
  hex() {
    const bits = this.total * 8, end = new Uint8Array(this.used < 56 ? 64 - this.used : 128 - this.used);
    end[0] = 0x80;
    const view = new DataView(end.buffer);
    view.setUint32(end.length - 8, Math.floor(bits / 2 ** 32));
    view.setUint32(end.length - 4, bits >>> 0);
    this.add(end);
    return [...this.h].map((x) => (x >>> 0).toString(16).padStart(8, "0")).join("");
  }
}

export function crc32(data, crc = 0) {
  crc = ~crc;
  for (let i = 0; i < data.length; i++) crc = CRC[(crc ^ data[i]) & 255] ^ (crc >>> 8);
  return ~crc >>> 0;
}

if (typeof WorkerGlobalScope !== "undefined" && globalThis instanceof WorkerGlobalScope) {
  let sha = null, crc = 0;
  onmessage = ({ data: [action, buffer] }) => {
    if (action === "start") { sha = new Sha256(); crc = 0; return; }
    if (action === "sha") { sha.add(new Uint8Array(buffer)); postMessage(null); return; }
    if (action === "file") { // the CRC-32 of a whole file
      crc = 0;
      (async () => {
        for (let p = 0; p < buffer.size; p += 8 << 20) crc = crc32(new Uint8Array(await buffer.slice(p, p + (8 << 20)).arrayBuffer()), crc);
      })().then(() => postMessage({ crc }), () => postMessage({ failed: true }));
      return;
    }
    if (action === "crc") { crc = crc32(new Uint8Array(buffer), crc); postMessage(null); return; }
    postMessage({ sha: sha.hex(), crc });
  };
}
