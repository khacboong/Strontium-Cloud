// Signing in with Google or Microsoft. The browser leaves this page and comes back with a ticket,
// which only works together with a secret that stayed in this tab.
import { post } from "./api.js";
import { Sha256 } from "./hash.js";
import { attempt, el } from "./ui.js";

export const NAMES = { google: "Google", microsoft: "Microsoft" };
const KEY = "strontium-login";

export async function goTo(provider, { invite = "", link = false } = {}) {
  const secret = Array.from(crypto.getRandomValues(new Uint8Array(32)), (b) => b.toString(16).padStart(2, "0")).join("");
  const hash = new Sha256();
  hash.add(new TextEncoder().encode(secret));
  const { url } = await post(`/auth/${provider}/start`, { return_to: `${location.origin}/`, challenge: hash.hex(), invite, link });
  sessionStorage.setItem(KEY, JSON.stringify({ secret, provider, link }));
  location.assign(url);
}

/** What this tab started before it left, once. */
export function started() {
  const saved = JSON.parse(sessionStorage.getItem(KEY) || "null");
  sessionStorage.removeItem(KEY);
  return saved;
}

export const logo = (provider) => el("img", { class: "logo", src: `/web/${provider}.svg`, alt: "" });

export function providerButtons(providers, options = () => ({})) {
  if (!providers?.length) return null;
  return el("div", { class: "col tight" }, el("div", { class: "or" }, "or"), providers.map((p) =>
    el("button", { type: "button", class: "btn", onclick: (e) => attempt(() => goTo(p, options()), e.target.closest("form")?.querySelector(".error")) }, logo(p), `Continue with ${NAMES[p]}`)));
}
