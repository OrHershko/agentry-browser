// The guest browser: one throwaway Camoucat (stealth Firefox, formerly Camoufox) window the agent drives and the user can watch, take over and hand back.
// Loopback only (127.0.0.1). The phone reaches it through controller.mjs, which is the only thing `tailscale serve` exposes.
//
//   REMOTE_LOGIN_TOKEN=<hex> PHONE_TOKEN=<hex> node window.mjs <outDir> [port]     (normally started by supervisor.mjs)
//
// Two roles, two tokens, all routes under /<token>/:
//   AGENT (REMOTE_LOGIN_TOKEN): GET status snap text probe | POST nav back key scroll click insert ask close
//   PHONE (PHONE_TOKEN, known only to the supervisor and controller.mjs): GET status frame | POST pair tap type key scroll back takeover done lock
// The agent drives until the user takes over; while the user is in control every agent route except status/close answers 409, and the
// phone's input routes answer 409 while the agent is in control (one writer per page).
//
// Secure sign-ins (a saved, encrypted profile unlocked with Face ID) are not part of this release: the window holds no saved session,
// writes no profile, and a SENSITIVE host (sensitive.mjs) is never loaded. The agent gets 409 {error:"sensitive_blocked"}, a click or redirect
// to such a host is stopped and the page is parked, and the phone shows "not available in this window" (status.blockedAt changes).
//
// Network guards (all three stay on for every request):
//   1. Playwright route on the context: first request of every frame and every subresource (https only for documents, no userinfo,
//      no private/loopback/tailnet/IP-literal/single-label hosts, no sensitive host).
//   2. PAC file evaluated by Firefox itself for EVERY request incl. redirect hops and WebSockets: private names/addresses and sensitive
//      hosts go to a dead proxy (127.0.0.1:9).
//   3. A redirect chain with any blocked hop parks the page on about:blank; a main frame that lands on a sensitive host is parked too.
//
// env: TTL_MIN (120)  IDLE_MIN (15; 0 = off)  START_URL (https://duckduckgo.com/)  HEADLESS (1; 0 = a visible window on this machine)
//      SENSITIVE_EXTRA (comma list of extra host names)  AGENTRY_NODE_DIR (where `npm ci` installed camoucore + playwright-core)
//      AGENTRY_BROWSER_EXE (the pinned browser executable, browser_build.py)  EXIT_WITH_PARENT=1 (exit when stdin closes)
import http from "node:http";
import dns from "node:dns";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";
import { pathToFileURL } from "node:url";
import { isSensitiveHost, parseExtra, pacSensitiveFunction } from "./sensitive.mjs";

const OUT = process.argv[2]; if (!OUT) { console.error("usage: window.mjs <outDir> [port]"); process.exit(2); }
const PORT = +(process.argv[3] || 9340);
const HEX = /^[0-9a-f]{24,64}$/;
const TOKEN = process.env.REMOTE_LOGIN_TOKEN || "", PHONE_TOKEN = process.env.PHONE_TOKEN || "";
if (!HEX.test(TOKEN)) { console.error("REMOTE_LOGIN_TOKEN missing (24-64 hex chars)"); process.exit(2); }
// fail closed: the two roles are never merged (the agent must not be able to see the phone's screen routes or press its buttons)
if (!HEX.test(PHONE_TOKEN) || PHONE_TOKEN === TOKEN) { console.error("PHONE_TOKEN must be 24-64 hex chars and differ from REMOTE_LOGIN_TOKEN"); process.exit(2); }
const NODE_DIR = process.env.AGENTRY_NODE_DIR || "";
if (!NODE_DIR || !fs.existsSync(path.join(NODE_DIR, "node_modules", "camoucore"))) { console.error("AGENTRY_NODE_DIR has no node_modules/camoucore: run the plugin's setup (doctor.py setup)"); process.exit(2); }
const BROWSER_EXE = process.env.AGENTRY_BROWSER_EXE || "";
if (!BROWSER_EXE || !fs.existsSync(BROWSER_EXE)) { console.error("AGENTRY_BROWSER_EXE is not a file: run the plugin's setup (doctor.py setup)"); process.exit(2); }
const TTL_MS = Math.max(5, +(process.env.TTL_MIN || 120)) * 60 * 1000;
const IDLE_MS = (process.env.IDLE_MIN === undefined || process.env.IDLE_MIN === "" ? 15 : +process.env.IDLE_MIN) * 60 * 1000;
const HEADLESS = process.env.HEADLESS !== "0";
const EXTRA = parseExtra(process.env.SENSITIVE_EXTRA);
const sensitive = (h) => isSensitiveHost(h, EXTRA);
const START_URL = process.env.START_URL || "https://duckduckgo.com/";
{
  let ok = false;
  try { const x = new URL(START_URL), h = x.hostname; ok = x.protocol === "https:" && !x.username && !x.password && h.includes(".") && !h.includes(":") && !/^[\d.]+$/.test(h) && !sensitive(h); } catch {}
  if (!ok) { console.error("START_URL must be a public https page that is not a sensitive site"); process.exit(2); }
}
const t0 = Date.now();
fs.mkdirSync(OUT, { recursive: true });
const log = (...a) => process.stderr.write("[window] " + a.join(" ") + "\n");

// ---- address guards ----
const okHost = (u) => { try { const x = new URL(u); return x.protocol === "https:" && !sensitive(x.hostname); } catch { return false; } };
// the browser may only talk to PUBLIC hosts: never loopback/LAN/tailnet/CGNAT, IP literals, single-label names (MagicDNS, localhost),
// trailing-dot names, rebinding helpers, or any name that RESOLVES to a private address
const v4Private = (a, b, c, d) => a === 0 || a === 10 || a === 127 || a >= 224 || (a === 100 && b >= 64 && b <= 127) || (a === 169 && b === 254) || (a === 172 && b >= 16 && b <= 31) || (a === 192 && (b === 168 || b === 0)) || (a === 198 && (b === 18 || b === 19));
// "64:ff9b::a00:1" -> [0x64, 0xff9b, 0, 0, 0, 0, 0x0a00, 1]; null when not an IPv6 literal
const expand6 = (ip) => {
  if (typeof ip !== "string" || ip.indexOf(":") < 0) return null;
  const dz = ip.indexOf("::");
  if (dz >= 0 && ip.indexOf("::", dz + 1) >= 0) return null;
  const groups = (s) => {
    if (!s) return [];
    const out = [];
    for (const p of s.split(":")) {
      if (p.indexOf(".") >= 0) {   // an IPv4 tail (e.g. ::ffff:1.2.3.4) counts as two groups
        const m = p.match(/^(\d+)\.(\d+)\.(\d+)\.(\d+)$/);
        if (!m || +m[1] > 255 || +m[2] > 255 || +m[3] > 255 || +m[4] > 255) return null;
        out.push((+m[1] << 8) | +m[2], (+m[3] << 8) | +m[4]);
      } else if (/^[0-9a-f]{1,4}$/.test(p)) out.push(parseInt(p, 16));
      else return null;
    }
    return out;
  };
  const h = groups(dz >= 0 ? ip.slice(0, dz) : ip);
  if (!h) return null;
  if (dz < 0) return h.length === 8 ? h : null;
  const t = groups(ip.slice(dz + 2));
  if (!t || h.length + t.length > 7) return null;
  return h.concat(new Array(8 - h.length - t.length).fill(0), t);
};
const privateIp = (ip) => {
  ip = String(ip).toLowerCase();
  const m4 = ip.match(/^(?:::ffff:)?(\d+)\.(\d+)\.(\d+)\.(\d+)$/);
  if (m4) return v4Private(+m4[1], +m4[2], +m4[3], +m4[4]);
  const g = expand6(ip);
  if (!g) return false;
  const last32 = () => v4Private(g[6] >> 8, g[6] & 0xff, g[7] >> 8, g[7] & 0xff);   // the IPv4 carried in the low 32 bits
  if (g[0] === 0x0064 && g[1] === 0xff9b && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0) return last32();   // NAT64 64:ff9b::/96
  if (g[0] === 0x2002) return v4Private(g[1] >> 8, g[1] & 0xff, g[2] >> 8, g[2] & 0xff);   // 6to4 2002::/16 (IPv4 in bits 16-47)
  if (g[5] === 0xffff && g[0] === 0 && g[1] === 0 && g[2] === 0 && g[3] === 0 && g[4] === 0) return last32();   // IPv4-mapped ::ffff:0:0/96
  if (g[0] === 0 && g[1] === 0 && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0) return last32();   // IPv4-compatible ::/96 (also :: and ::1)
  if ((g[0] & 0xfe00) === 0xfc00) return true;   // fc00::/7 unique local
  if (g[0] >>> 8 === 0xfe) return true;          // fe80::/10 link-local and fec0::/10 site-local
  if (g[0] >>> 8 === 0xff) return true;          // ff00::/8 multicast
  return false;
};
const dnsMemo = new Map();   // host -> { t, bad }
const resolvesPrivate = async (h) => {
  const c = dnsMemo.get(h); if (c && Date.now() - c.t < 5 * 60 * 1000) return c.bad;
  let bad = true;   // a name we cannot resolve is blocked: the browser would fail on it anyway
  try { const r = await Promise.race([dns.promises.lookup(h, { all: true }), new Promise((_, rej) => setTimeout(() => rej(new Error("dns timeout")), 3000))]); bad = r.some((a) => privateIp(a.address)); } catch { bad = true; }
  dnsMemo.set(h, { t: Date.now(), bad }); if (dnsMemo.size > 500) dnsMemo.delete(dnsMemo.keys().next().value);
  return bad;
};
// the name alone says "not a public host" (no DNS needed)
const privateName = (h) => {
  h = String(h || "").toLowerCase();
  if (!h || h.endsWith(".") || !h.includes(".") || h.includes(":") || h.startsWith("[") || /^[\d.]+$/.test(h)) return true;
  return /(^|\.)(localhost|local|internal|lan|home\.arpa|ts\.net|nip\.io|sslip\.io|xip\.io|localtest\.me|lvh\.me)$/.test(h);
};
const hostBlocked = async (h) => privateName(h) || resolvesPrivate(String(h || "").toLowerCase());
// the URL the agent sees never carries credentials: query (tokens in OAuth redirects) or fragment (#access_token=...)
const cleanUrl = (u) => String(u).split(/[?#]/)[0];
// "sensitive" (truthy) | true | false. isNav = top-level navigation.
const urlBlocked = async (u, isNav) => {
  let x; try { x = new URL(u); } catch { return true; }
  if (x.protocol === "data:" || x.protocol === "blob:" || x.protocol === "about:") return isNav ? u !== "about:blank" : (x.protocol === "about:" && u !== "about:blank");
  // a sensitive host is never loaded, whatever the request type and whatever the scheme (plain http included)
  if ((x.protocol === "https:" || x.protocol === "http:") && sensitive(x.hostname)) return "sensitive";
  if (x.protocol !== "https:" && !(x.protocol === "http:" && !isNav)) return true;
  if (x.username || x.password) return true;
  if (isNav && !okHost(x.href)) return true;
  return hostBlocked(x.hostname.toLowerCase());   // trailing-dot / single-label / IP / private names are refused inside hostBlocked
};
let blockedAt = null;   // ISO time of the last blocked sensitive top-level navigation (no host, no URL): the phone shows a notice
const noteBlocked = (h) => { blockedAt = new Date().toISOString(); log("blocked sensitive host", h ? "(top level)" : ""); };

// Camoucat has no CDP, so redirect hops and private-name resolution are stopped by a PAC file Firefox evaluates for EVERY request incl. each
// redirect hop. Anything private or sensitive goes to a dead proxy (127.0.0.1:9). The PAC carries the same address guards as guard 1 (IPv6
// answers included: isInNet is IPv4-only, so privateIp decodes the IPv6 literal and any IPv4 embedded in a translation prefix).
const GUARD_SRC = [v4Private, expand6, privateIp].map((f) => `const ${f.name} = ${f.toString()};`).join("\n");
const PAC = `${pacSensitiveFunction(EXTRA)}
${GUARD_SRC}
function FindProxyForURL(url, host) {
  var h = host.toLowerCase().replace(/\\.+$/, "");
  if (isSensitive(h)) return "PROXY 127.0.0.1:9";
  if (h === "localhost" || /\\.localhost$/.test(h) || /\\.ts\\.net$/.test(h) || /\\.local$/.test(h) || /\\.internal$/.test(h)) return "PROXY 127.0.0.1:9";
  if (/^[0-9.]+$/.test(h) || h.indexOf(":") >= 0 || h.indexOf("[") >= 0) return "PROXY 127.0.0.1:9";
  var ip = dnsResolve(h);
  if (!ip || privateIp(ip)) return "PROXY 127.0.0.1:9";
  return "DIRECT";
}`;

// ---- the browser ----
const nodeRequire = createRequire(path.join(NODE_DIR, "package.json"));
const pw = nodeRequire("playwright-core");
let browser, ctx, page;
async function launchBrowser() {
  process.env.CAMOUCAT_TELEMETRY = "0";   // the library's anti-bot outcome reports stay off
  const { launchOptions } = await import(pathToFileURL(path.join(NODE_DIR, "node_modules", "camoucore", "dist", "camoucat", "src", "index.js")).href);
  const opts = await launchOptions({ headless: HEADLESS, humanize: false, i_know_what_im_doing: false,
    executable_path: BROWSER_EXE, telemetry: false, firefox_user_prefs: {
    "media.gmp-manager.updateEnabled": false,   // no media plugin downloads outside the pinned build
    "network.proxy.type": 2, "network.proxy.autoconfig_url": "data:application/x-ns-proxy-autoconfig," + encodeURIComponent(PAC),
    "network.proxy.allow_hijacking_localhost": true, "network.proxy.no_proxies_on": "" } });
  browser = await pw.firefox.launch(opts);
  ctx = await browser.newContext({ viewport: { width: 430, height: 860 }, serviceWorkers: "block" });   // a worker's own requests would bypass guard 1
  page = await ctx.newPage();
  // Guard 1: the first request of every frame (also cross-process iframes) and every subresource
  await ctx.route("**/*", async (r) => {
    const q = r.request();
    let top = false; try { top = q.isNavigationRequest() && q.frame().parentFrame() === null; } catch {}
    const bl = await urlBlocked(q.url(), top);
    if (bl) {
      if (bl === "sensitive") { let h = ""; try { h = new URL(q.url()).hostname; } catch {} log("blocked", q.resourceType(), "sensitive", h); if (top) noteBlocked(h); }
      else log("blocked", q.resourceType(), q.url().split("?")[0].slice(0, 80));
      return r.abort("blockedbyclient");
    }
    return r.continue();
  });
  // Guard 3: if ANY hop of a redirect chain is blocked, log it and park the page (the hop itself is already stopped by the PAC)
  page.on("request", async (rq) => {
    try {
      for (let h = rq.redirectedFrom(); h; h = h.redirectedFrom()) {
        const bl = await urlBlocked(h.url(), false);
        if (!bl) continue;
        const main = rq.isNavigationRequest() && rq.frame() === page.mainFrame();
        if (bl === "sensitive") { let hn = ""; try { hn = new URL(h.url()).hostname; } catch {} log("blocked redirect chain sensitive", hn); if (main) { noteBlocked(hn); page.goto("about:blank").catch(() => {}); } return; }
        log("blocked redirect chain", h.url().split("?")[0].slice(0, 80));
        if (rq.frame() === page.mainFrame()) page.goto("about:blank").catch(() => {});
        return;
      }
    } catch { /* request gone */ }
  });
  ctx.on("page", (p) => { if (p !== page) p.close().catch(() => {}); });   // popups / target=_blank
  // a blocked top-level navigation (e.g. a redirect hop the PAC sent to the dead proxy) leaves Firefox's error page reporting the BLOCKED
  // url: park it, so the window never "is on" a sensitive or private address (nothing was loaded from it)
  page.on("framenavigated", (f) => {
    try {
      if (f !== page.mainFrame() || f.url() === "about:blank") return;
      const x = new URL(f.url()), h = x.hostname;
      if (h && sensitive(h)) { noteBlocked(h); log("parked a page on a sensitive host"); page.goto("about:blank").catch(() => {}); return; }
      if (x.protocol !== "https:" || privateName(h)) { log("parked a page on a non-public address"); page.goto("about:blank").catch(() => {}); }
    } catch { /* page closing */ }
  });
}

// ---- state ----
// control: who drives the page (agent | user). ask: the agent asked for a human. guestLogins: HOST names a password was typed on.
let control = "agent", ask = false, paired = false, closing = false, taps = 0, doneCount = 0, doneAt = null;
const guestLogins = new Set();
const phaseOf = () => (control === "user" ? "you" : ask ? "needs_you" : "working");
let chain = Promise.resolve();
const run = (fn) => { const p = chain.then(fn); chain = p.catch(() => {}); return p; };
const readJson = (req) => new Promise((res) => {   // null = body too large
  let b = "", over = false;
  req.on("data", (c) => { if (over) return; b += c; if (b.length > 20000) { over = true; res(null); } });
  req.on("end", () => { if (over) return; try { res(JSON.parse(b || "{}")); } catch { res({}); } });
  req.on("error", () => res(null));
});
const send = (res, code, body, type = "application/json") => { res.writeHead(code, { "content-type": type + "; charset=utf-8", "cache-control": "no-store" }); res.end(typeof body === "string" || Buffer.isBuffer(body) ? body : JSON.stringify(body)); };
const tokEq = (t, want) => { const a = Buffer.from(t || ""), b = Buffer.from(want); return a.length === b.length && crypto.timingSafeEqual(a, b); };
const PHONE_ROUTES = new Set(["frame", "pair", "tap", "type", "key", "scroll", "back", "takeover", "done", "lock"]);
const PHONE_INPUT = new Set(["tap", "type", "key", "scroll", "back"]);
const AGENT_ROUTES = new Set(["snap", "text", "probe", "nav", "back", "key", "scroll", "click", "insert", "ask", "close"]);
// at most one screenshot in flight, reused for 300 ms: a flood of /frame cannot queue unbounded work
let frameBuf = null, frameAt = 0, frameBusy = null;
const getFrame = () => {
  if (frameBuf && Date.now() - frameAt < 300) return Promise.resolve(frameBuf);
  if (!frameBusy) frameBusy = run(() => page.screenshot({ type: "jpeg", quality: 60, timeout: 8000 }))
    .then((b) => { frameBuf = b; frameAt = Date.now(); return b; }).finally(() => { frameBusy = null; });
  return frameBusy;
};
// before text/keys go into the page, note the HOST name if the focused element is a password input (never any value)
async function notePwTyped() {
  const isPw = await run(() => page.evaluate(() => { const a = document.activeElement; return !!a && a.tagName === "INPUT" && String(a.type).toLowerCase() === "password"; })).catch(() => false);
  if (!isPw) return;
  try { const h = new URL(page.url()).hostname; if (h && guestLogins.size < 20) guestLogins.add(h); } catch {}
}
const SHARED_SUFFIX = /(^|\.)(github\.io|herokuapp\.com|netlify\.app|vercel\.app|pages\.dev|blogspot\.com|wordpress\.com|web\.app|firebaseapp\.com|appspot\.com)$/;   // tenants of these are separate sites
const regDomain = (h0) => { const h = String(h0).replace(/\.+$/, ""); if (SHARED_SUFFIX.test(h)) return h.split(".").slice(-3).join("."); const p = h.split("."); return p.length >= 3 && p[p.length - 1].length === 2 && ["co", "org", "ac", "gov", "com", "net", "edu"].includes(p[p.length - 2]) ? p.slice(-3).join(".") : p.slice(-2).join("."); };
const escapeRe = (s) => String(s).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
// "Sign out and hand back": clear the cookies of every host a password was typed on (its registrable domain)
async function signOutGuest() {
  log("sign-out", guestLogins.size + " host(s)");
  for (const h of guestLogins) { try { await ctx.clearCookies({ domain: new RegExp("(^|\\.)" + escapeRe(regDomain(h)) + "$") }); } catch {} }
}

async function shutdown(why) {
  if (closing) return; closing = true; log("closing:", why);
  try { if (browser) await browser.close(); } catch {}
  setTimeout(() => process.exit(0), 300);
}
setTimeout(() => shutdown("ttl"), TTL_MS).unref();
// idle expiry: the agent token travels through chat history, so it dies soon after the last real action (polling status/frame/snap does not count)
let lastAuth = Date.now();
setInterval(() => log("alive", Math.round((Date.now() - t0) / 60000) + "min"), 10 * 60 * 1000).unref();

const server = http.createServer(async (req, res) => {
  try {
    const u = new URL(req.url, "http://x");
    const parts = u.pathname.split("/").filter(Boolean);
    const phone = tokEq(parts[0], PHONE_TOKEN), agent = tokEq(parts[0], TOKEN);
    if (!phone && !agent) return send(res, 404, "not found", "text/plain");
    const route = parts[1] || "";
    if (!(route === "status" || (phone && PHONE_ROUTES.has(route)) || (agent && AGENT_ROUTES.has(route)))) return send(res, 404, { error: "route" });
    if (agent && route !== "status" && route !== "close" && control === "user") return send(res, 409, { error: "user in control" });   // the user took over: the agent is paused completely
    if (phone && PHONE_INPUT.has(route) && control !== "user") return send(res, 409, { error: "agent in control" });
    if (!page && route !== "status" && route !== "close" && route !== "lock") return send(res, 503, { error: "starting" });
    if (route !== "frame" && route !== "status" && route !== "snap") lastAuth = Date.now();
    if (req.method === "GET" && route === "frame") {
      const buf = await getFrame();
      let site = ""; try { const h = new URL(page.url()).hostname; if (h) site = regDomain(h); } catch {}   // the phone shows this on every frame, so it updates on navigation
      res.writeHead(200, { "content-type": "image/jpeg", "cache-control": "no-store", "x-vw": "430", "x-vh": "860", "x-site": site }); return res.end(buf);
    }
    if (req.method === "GET" && route === "snap") {
      const buf = await run(() => page.screenshot({ type: "jpeg", quality: 70, timeout: 8000 }));
      res.writeHead(200, { "content-type": "image/jpeg", "cache-control": "no-store" }); return res.end(buf);
    }
    if (req.method === "GET" && route === "status") {
      const url = page ? page.url() : ""; let host = ""; try { host = new URL(url).hostname; } catch {}
      const site = host ? regDomain(host) : "";   // registrable domain, the only part the phone shows as "where you are" (anti-phishing)
      // host names only, never a URL, a value or a token. vaultSaved/state are fixed: this window never saves a session.
      return send(res, 200, { host, site, title: page ? (await page.title().catch(() => "")).slice(0, 40) : "", tier: "guest", control, phase: phaseOf(),
        agent: control === "agent" ? "open" : "locked", paired, taps, doneCount, doneAt, vaultSaved: false, loggedIn: false, state: "locked",
        blockedAt, guestLogins: [...guestLogins].slice(0, 5) });
    }
    if (req.method === "GET" && route === "text") {
      const t = await run(() => page.evaluate(() => document.body ? document.body.innerText.slice(0, 8000) : ""));
      return send(res, 200, { url: cleanUrl(page.url()), title: (await page.title().catch(() => "")).slice(0, 120), text: t });
    }
    if (req.method === "GET" && route === "probe") {   // geometry + focus only, never any field value
      const r = await run(() => page.evaluate(() => {
        const a = document.activeElement, rc = (e) => { const b = e.getBoundingClientRect(); return [Math.round(b.x), Math.round(b.y), Math.round(b.width), Math.round(b.height)]; };
        return { active: a ? { tag: a.tagName, type: a.type || "", ph: (a.placeholder || a.getAttribute("aria-label") || "").slice(0, 40), filled: !!(a.value && a.value.length) } : null,
                 inputs: [...document.querySelectorAll("input,button")].filter((e) => e.offsetParent).slice(0, 12).map((e) => ({ tag: e.tagName, type: e.type || "", ph: (e.placeholder || e.innerText || "").slice(0, 30), rect: rc(e) })) };
      }));
      return send(res, 200, r);
    }
    if (req.method !== "POST") return send(res, 405, { error: "method" });
    const b = await readJson(req);
    if (b === null) return send(res, 413, { error: "body too large" });
    if (route === "tap") {
      taps++; await run(() => page.mouse.click(+b.x, +b.y));
      // flags only, never a value: does the tap leave a text field focused, and is it a password field
      const f = await run(() => page.evaluate(() => { const a = document.activeElement; if (!a) return { edit: false, pw: false }; if (a.isContentEditable) return { edit: true, pw: false }; if (a.tagName === "TEXTAREA") return { edit: true, pw: false }; if (a.tagName !== "INPUT") return { edit: false, pw: false }; return { edit: !/^(button|submit|reset|checkbox|radio|file|image|range|color)$/i.test(a.type || "text"), pw: String(a.type).toLowerCase() === "password" }; })).catch(() => ({ edit: false, pw: false }));
      return send(res, 200, { ok: 1, edit: !!f.edit, pw: !!f.pw });
    }
    if (route === "type") {
      const text = String(b.text || "").slice(0, 200);
      await notePwTyped();
      await run(async () => { if (text) await page.keyboard.type(text, { delay: 15 }); if (b.enter) await page.keyboard.press("Enter"); });
      return send(res, 200, { ok: 1 });   // never echo or log the text
    }
    if (route === "key") {
      const k = String(b.key || "");
      if (!/^[A-Za-z0-9+]{1,24}$/.test(k)) return send(res, 400, { error: "key" });
      await notePwTyped(); await run(() => page.keyboard.press(k)); return send(res, 200, { ok: 1 });
    }
    if (route === "scroll") { await run(() => page.mouse.wheel(0, Math.max(-5000, Math.min(5000, +b.dy || 0)))); return send(res, 200, { ok: 1 }); }
    if (agent && route === "click") {   // by visible text or CSS selector; the navigation guards still judge where it lands
      const t = String(b.text || ""), sel = String(b.selector || "");
      if (!t && !sel) return send(res, 400, { error: "text or selector" });
      if (!okHost(page.url())) return send(res, 400, { error: "page host not allowed" });
      try { await run(() => (t ? page.getByText(t, { exact: !!b.exact }).nth(+b.nth || 0) : page.locator(sel).nth(+b.nth || 0)).click({ timeout: 8000 })); }
      catch (e) { return send(res, 200, { ok: 0, error: String(e.message).split("\n")[0].slice(0, 200) }); }
      return send(res, 200, { ok: 1, url: cleanUrl(page.url()) });
    }
    if (agent && route === "insert") {   // real key events into the focused (or given) field; submitting stays a separate click
      const text = String(b.text || "");
      if (!text || text.length > 6000) return send(res, 400, { error: "text" });
      if (!okHost(page.url())) return send(res, 400, { error: "page host not allowed" });
      try {
        if (b.selector) await run(() => page.locator(String(b.selector)).nth(+b.nth || 0).click({ timeout: 8000 }));
        await notePwTyped();
        if (b.clear) { await run(() => page.keyboard.press("Control+A")); await run(() => page.keyboard.press("Backspace")); }
        await run(() => page.keyboard.type(text, { delay: 4 }));
      } catch (e) { return send(res, 200, { ok: 0, error: String(e.message).split("\n")[0].slice(0, 200) }); }
      return send(res, 200, { ok: 1 });   // never echo the text back
    }
    if (route === "back") { await run(() => page.goBack({ waitUntil: "domcontentloaded", timeout: 15000 }).catch(() => {})); return send(res, 200, { ok: 1 }); }
    if (route === "nav") {
      let s = false; try { const x = new URL(String(b.url)); s = (x.protocol === "https:" || x.protocol === "http:") && sensitive(x.hostname); } catch {}
      if (s) { noteBlocked(""); return send(res, 409, { error: "sensitive_blocked" }); }   // never loaded; the page stays where it is
      if (!okHost(String(b.url))) return send(res, 400, { error: "host not allowed" });
      let failed = "";   // blocked by a guard, unresolvable, refused or timed out: the window keeps (or parks) the page, never fakes success
      await run(() => page.goto(String(b.url), { waitUntil: "domcontentloaded", timeout: 30000 }).catch((e) => { failed = String(e.message || e).split("\n")[0].slice(0, 120); }));
      return send(res, 200, failed ? { ok: 0, error: "not loaded", detail: failed, url: cleanUrl(page.url()) } : { ok: 1, url: cleanUrl(page.url()) });
    }
    // the first pairing wins and never wipes the window; a second one is refused (no re-pairing)
    if (route === "pair") { if (paired) return send(res, 403, { error: "pairing closed" }); paired = true; log("paired"); return send(res, 200, { ok: 1 }); }
    if (route === "takeover") { control = "user"; ask = false; log("user in control"); return send(res, 200, { ok: 1 }); }
    if (route === "done") {   // Hand back: the agent drives again
      if (control !== "user") return send(res, 200, { ok: 1, already: 1 });   // idempotent
      if (b.signOut === true) await signOutGuest();
      guestLogins.clear(); control = "agent"; ask = false; doneCount++; doneAt = new Date().toISOString(); log("user handed back"); return send(res, 200, { ok: 1 });
    }
    if (route === "ask") { ask = true; log("agent asked for the user"); return send(res, 200, { ok: 1 }); }   // no free text is stored
    if (route === "lock" || route === "close") { send(res, 200, { ok: 1 }); return shutdown(route + " requested"); }
    return send(res, 404, { error: "route" });
  } catch (e) { return send(res, 500, { error: String(e.message || e).slice(0, 120) }); }
});

await launchBrowser();
server.listen(PORT, "127.0.0.1", () => {
  lastAuth = Date.now();
  if (IDLE_MS > 0) setInterval(() => { if (Date.now() - lastAuth > IDLE_MS) shutdown("idle " + Math.round(IDLE_MS / 60000) + "min"); }, Math.min(30 * 1000, Math.max(200, Math.floor(IDLE_MS / 2)))).unref();
  process.stdout.write("READY\n");
  log("listening on", String(PORT));
  page.goto(START_URL, { waitUntil: "domcontentloaded", timeout: 30000 }).then(() => log("first page loaded"), (e) => log("first page:", String(e.message).slice(0, 80)));
});
server.on("error", (e) => { log("server error:", e.code || e.message); shutdown("server error"); });
if (process.env.EXIT_WITH_PARENT === "1") { process.stdin.on("end", () => shutdown("supervisor gone")); process.stdin.on("error", () => {}); process.stdin.resume(); }
process.on("SIGTERM", () => shutdown("sigterm"));
process.on("SIGINT", () => shutdown("sigint"));
