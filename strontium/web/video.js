// Plays videos and music, with a choice of speed, and of quality for videos.
//
// Auto starts with the best quality. A file that the browser can play is used as it is, until it stops because the
// connection is too slow. From then on the server sends pieces in lower qualities, and hls.js picks the one that fits.
import { get } from "./api.js";
import { el, icon, menu } from "./ui.js";

const SPEEDS = [0.5, 0.75, 1, 1.25, 1.5, 1.75, 2];
const HIGHEST = 1080;

function picker(label, entries) {
  const text = el("span");
  const box = el("button", { class: "pick", type: "button", title: label, "aria-haspopup": "menu", onclick: () => {
    const rect = box.getBoundingClientRect();
    menu(rect.left, rect.bottom + 6, entries().map(([name, on, action]) => [on && "check", name, action]));
  } }, text, icon("down"));
  return { box, set(value) { text.textContent = value; box.setAttribute("aria-label", `${label}: ${value}`); } };
}

/** link: the addresses of a node. Returns the player, its buttons, and stop(). onfail: nothing can play it. */
export function mediaPlayer(type, link, onfail) {
  const player = el(type, { controls: true, playsinline: true });
  let info = null, choice = "auto", source = "", hls = null, over = false, tried = new Set(), timer = 0, stops = [], saved = 0, jumped = 0, recovered = false;

  const speed = picker("Speed", () => SPEEDS.map((s) => [s === 1 ? "Normal" : `${s}×`, s === player.playbackRate, () => {
    player.defaultPlaybackRate = player.playbackRate = s; // the default counts after another quality was loaded
  }]));
  const showSpeed = () => speed.set(`${player.playbackRate}×`);
  player.addEventListener("ratechange", showSpeed);
  showSpeed();

  const quality = picker("Quality", () => ["auto", ...info.qualities].map((q) => [q === "auto" ? "Auto" : `${q}p`, q === choice, () => pick(q)]));
  quality.box.hidden = true;
  const direct = () => !info || (info.browser && info.quality <= HIGHEST);
  function showQuality() {
    if (!info) return;
    const [short, long] = [player.videoWidth, player.videoHeight].sort((a, b) => a - b);
    const now = Math.max(short, long * 9 / 16); // as the server counts it
    const near = now && info.qualities.reduce((a, b) => (Math.abs(b - now) < Math.abs(a - now) ? b : a));
    quality.set(choice !== "auto" ? `${choice}p` : near ? `Auto (${near}p)` : "Auto");
  }
  player.addEventListener("resize", showQuality);

  function pick(q) {
    if (q === choice) return;
    choice = q;
    showQuality();
    if (q === "auto" ? source === "file" : q === info.qualities[0] && direct()) load("file");
    else load("pieces", q === "auto" ? info.qualities[0] : q);
  }

  // Not the autoplay attribute: with that the player counts as paused until enough has arrived.
  const play = () => player.play().catch(() => {}); // a browser may want a click first

  /** what: "file" for the original, or "pieces" with the quality to begin with. */
  async function load(what, first) {
    clearTimeout(timer);
    stops = [];
    if (what === source && what === "file") return;
    if (what === "pieces" && hls) { // Hls sorts the qualities from low to high
      hls.currentLevel = choice === "auto" ? -1 : info.qualities.length - 1 - info.qualities.indexOf(choice);
      return;
    }
    const at = player.readyState ? player.currentTime : saved, paused = source !== "" && player.paused;
    saved = at;
    source = what;
    tried.add(what);
    hls?.destroy();
    hls = null;
    if (what === "pieces") {
      const { default: Hls } = await import("./hls.js").catch(() => ({}));
      if (over || source !== what || hls) return;
      if (Hls?.isSupported()) { startHls(Hls, at, first); if (!paused) play(); return; }
      if (!player.canPlayType("application/vnd.apple.mpegurl")) { failed(); return; }
      player.src = link.video(choice === "auto" ? "/all.m3u8" : `/${choice}.m3u8`); // older iPhones choose by themselves
      source = "own";
    } else {
      player.src = link.content;
      expect(6000);
    }
    if (at) player.addEventListener("loadedmetadata", () => { player.currentTime = at; }, { once: true });
    if (!paused) play();
  }

  function startHls(Hls, at, first) {
    const patient = { default: { maxTimeToFirstByteMs: 40000, maxLoadTimeMs: 90000, timeoutRetry: { maxNumRetry: 3, retryDelayMs: 0, maxRetryDelayMs: 0 }, errorRetry: { maxNumRetry: 4, retryDelayMs: 1000, maxRetryDelayMs: 8000 } } };
    hls = new Hls({
      enableWorker: false, startPosition: at || -1, startLevel: info.qualities.length - 1 - info.qualities.indexOf(first),
      abrEwmaDefaultEstimate: 8e6, testBandwidth: false, maxBufferLength: 24, fragLoadPolicy: patient, // the server may still be converting
    });
    const mine = hls;
    hls.on(Hls.Events.ERROR, (_, error) => {
      if (!error.fatal || mine !== hls) return;
      if (error.type === Hls.ErrorTypes.MEDIA_ERROR && !recovered) { recovered = true; hls.recoverMediaError(); return; }
      failed();
    });
    hls.loadSource(link.video("/all.m3u8"));
    hls.attachMedia(player);
    if (choice !== "auto") hls.on(Hls.Events.MANIFEST_PARSED, () => { if (choice !== "auto") hls.currentLevel = info.qualities.length - 1 - info.qualities.indexOf(choice); });
  }

  /** Try the other way to play it, once. */
  function failed() {
    if (over) return;
    if (!tried.has("file")) load("file");
    else if (info && !tried.has("pieces")) load("pieces", info.qualities[0]);
    else onfail();
  }
  player.onerror = () => { if (!hls && player.getAttribute("src")) failed(); };

  // ---- noticing that the original is too much for the connection ----

  function lower() {
    if (over || source !== "file" || choice !== "auto" || !info) return;
    // If it couldn't even begin, one step down hardly helps. It goes up again by itself when there is room.
    const next = player.currentTime ? info.qualities[1] : info.qualities.find((q) => q <= 480);
    load("pieces", next ?? info.qualities[0]);
  }
  function expect(patience) {
    clearTimeout(timer);
    timer = setTimeout(() => { if (player.readyState < 3 && !player.ended && !player.paused) lower(); }, patience);
  }
  player.addEventListener("seeking", () => { jumped = performance.now(); });
  player.addEventListener("waiting", () => {
    if (source !== "file") return;
    const now = performance.now();
    if (now - jumped < 1000) { expect(4000); return; } // loading another place takes a moment on any connection
    stops = [...stops.filter((t) => now - t < 30000), now];
    if (stops.length > 2) lower(); else expect(1500);
  });
  player.addEventListener("playing", () => clearTimeout(timer));

  (async () => {
    if (type === "video") info = await get(link.video("").replace(/^\/api/, "")).catch(() => null); // null: the server can't convert it
    if (over) return;
    if (info) { quality.box.hidden = false; showQuality(); }
    direct() ? load("file") : load("pieces", info.qualities[0]);
  })();

  return {
    player, tools: [quality.box, speed.box],
    stop() {
      over = true;
      clearTimeout(timer);
      hls?.destroy();
      hls = null;
      player.pause();
      player.removeAttribute("src");
      player.load();
    },
  };
}
