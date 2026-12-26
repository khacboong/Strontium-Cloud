// Light, dark and the accent color. Runs before the page is drawn, so nothing flashes.
(() => {
  const COLORS = { green: "#0b7a5c", blue: "#2563c9", violet: "#6d4bd1", red: "#c03050", orange: "#b4560f", slate: "#475a66" };
  const system = matchMedia("(prefers-color-scheme: dark)"), root = document.documentElement;
  const read = (key) => { try { return localStorage.getItem(key); } catch { return null; } };
  const parts = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
  const hex = (rgb) => `#${rgb.map((v) => Math.round(v).toString(16).padStart(2, "0")).join("")}`;
  const mix = (a, b, share) => a.map((v, i) => v * share + b[i] * (1 - share));
  const light = (rgb) => { const [r, g, b] = rgb.map((v) => ((v /= 255) <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
  const contrast = (a, b) => { const [x, y] = [light(a), light(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };

  /** Any color works: it is made darker or lighter until text in it can be read. strontium/desktop/theme.py does the same. */
  function shades(color, dark) {
    const surface = parts(dark ? "#161e1b" : "#ffffff"), end = dark ? [255, 255, 255] : [0, 0, 0], picked = parts(color);
    const fit = (back, need, towards) => { for (let share = 1; share > 0; share -= 0.05) { const c = mix(picked, towards, share); if (contrast(c, back) >= need) return c; } return towards; };
    const accent = fit(surface, dark ? 7 : 5, end);
    return { "--accent": hex(accent), "--on-accent": dark ? "#0a1512" : "#ffffff", "--select": hex(mix(accent, surface, dark ? 0.22 : 0.14)), "--rail-accent": hex(fit(parts("#14201c"), 7, [255, 255, 255])) };
  }
  function apply() {
    const choice = theme.mode, dark = choice === "dark" || (choice === "system" && system.matches);
    root.dataset.theme = dark ? "dark" : "light";
    for (const [name, value] of Object.entries(shades(COLORS[theme.color] || theme.color, dark))) root.style.setProperty(name, value);
  }
  const color = read("color"), theme = {
    COLORS, mode: ["light", "dark"].includes(read("theme")) ? read("theme") : "system", color: color in COLORS || /^#[0-9a-f]{6}$/i.test(color || "") ? color : "green",
    set(changes) {
      Object.assign(theme, changes);
      try { localStorage.setItem("theme", theme.mode); localStorage.setItem("color", theme.color); } catch { /* private mode */ }
      apply();
    },
  };
  window.strontiumTheme = theme;
  system.addEventListener("change", apply);
  apply();
})();
