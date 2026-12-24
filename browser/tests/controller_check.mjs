// Real controller.mjs against a stub window (no browser, no network):   node browser/tests/controller_check.mjs
// Checks the access rules (Host, pairing once, cookie, Origin, content type, route allow-list, no vault/unlock/escalation routes) and that
// the served page's script parses and boots in a tiny fake DOM (catches backslashes eaten by the template literal).
import http from "node:http";
import crypto from "node:crypto";
import path from "node:path";
import vm from "node:vm";
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const UI = 9393, STUB = 9394;
const PHONE = crypto.randomBytes(18).toString("hex"), PAIR = crypto.randomBytes(18).toString("hex");
const calls = [];
let stubStatus = { tier: "guest", phase: "working", control: "agent", host: "www.paypal.com", site: "paypal.com", guestLogins: [], blockedAt: null };
const stub = http.createServer((q, r) => {
  const parts = q.url.split("/").filter(Boolean);
  let b = ""; q.on("data", (c) => { b += c; });
  q.on("end", () => {
    calls.push([parts[0] === PHONE ? "phone" : "other", parts[1] || "", b]);
    if (parts[1] === "frame") { r.writeHead(200, { "content-type": "image/jpeg", "x-vw": "430", "x-vh": "860", "x-site": stubStatus.site }); return r.end(Buffer.from([0xff, 0xd8, 0xff, 0xd9])); }
    r.writeHead(200, { "content-type": "application/json" });
    r.end(parts[1] === "status" ? JSON.stringify(stubStatus) : '{"ok":1}');
  });
});
await new Promise((r) => stub.listen(STUB, "127.0.0.1", r));
let ok = true;
const check = (c, m, x) => { if (c) console.log("ok   " + m); else { ok = false; console.log("FAIL " + m + (x === undefined ? "" : " " + JSON.stringify(x))); } };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const base = `http://127.0.0.1:${UI}`;
const child = spawn(process.execPath, [path.join(HERE, "..", "controller.mjs")], { stdio: "ignore",
  env: { ...process.env, PHONE_TOKEN: PHONE, PAIR_KEY: PAIR, UI_HOSTS: `127.0.0.1:${UI}`, UI_PORT: String(UI), UPSTREAM_PORT: String(STUB), TS_SERVE_PORT: "" } });
try {
  await sleep(700);
  const req = (p, o = {}) => fetch(base + p, { redirect: "manual", ...o });
  const rawStatus = (host) => new Promise((res) => { const q = http.request({ host: "127.0.0.1", port: UI, path: "/", headers: { host } }, (r) => { r.resume(); res(r.statusCode); }); q.on("error", () => res(0)); q.end(); });
  check((await rawStatus("evil.example.com")) === 421, "wrong Host header -> 421 (DNS rebinding)");
  check((await rawStatus(`127.0.0.1:${UI}`)) === 403, "a listed Host passes the Host check (then needs the cookie)");
  check((await req("/")).status === 403, "no cookie -> 403 pair link required");
  check((await req("/status")).status === 403, "status without cookie -> 403");
  check((await req("/?k=" + "0".repeat(36))).status === 403, "wrong pair key -> 403");
  const p1 = await req("/?k=" + PAIR);
  const cookie = (p1.headers.get("set-cookie") || "").split(";")[0];
  check(p1.status === 302 && /^s=[0-9a-f]{48}$/.test(cookie), "first pairing -> 302 + session cookie");
  check(/HttpOnly/.test(p1.headers.get("set-cookie")) && /Secure/.test(p1.headers.get("set-cookie")) && /SameSite=Strict/.test(p1.headers.get("set-cookie")), "cookie is HttpOnly Secure SameSite=Strict");
  check(calls.filter((c) => c[1] === "pair").length === 1, "pairing told the window once");
  check((await req("/?k=" + PAIR)).status === 403, "the pair link works once (second use -> 403)");
  const H = { cookie, origin: base, "content-type": "application/json" };
  const page = await req("/", { headers: { cookie } });
  const html = await page.text();
  check(page.status === 200 && /default-src 'none'/.test(page.headers.get("content-security-policy") || ""), "page served with CSP");
  check(!/unlock|enroll|passkey|escalate|Face ID|vault|1Password/i.test(html.replace(/signInSecurely/g, "")), "the page has no vault, unlock, enrollment or Face ID code");
  check((await req("/status", { headers: { cookie } })).status === 200, "status with cookie -> 200");
  check((await req("/frame", { headers: { cookie } })).status === 200, "frame with cookie -> 200");
  for (const r of ["tap", "type", "key", "scroll", "back", "takeover", "done", "lock"]) {
    const x = await req("/" + r, { method: "POST", headers: H, body: "{}" }); check(x.status === 200, `POST ${r} with cookie+Origin+JSON -> 200`, x.status);
  }
  check((await req("/tap", { method: "POST", headers: { ...H, origin: "https://evil.example.com" }, body: "{}" })).status === 403, "POST with a foreign Origin -> 403");
  check((await req("/tap", { method: "POST", headers: { cookie, "content-type": "application/json" }, body: "{}" })).status === 403, "POST without Origin -> 403");
  check((await req("/tap", { method: "POST", headers: { ...H, "content-type": "text/plain" }, body: "{}" })).status === 415, "POST text/plain -> 415");
  check((await req("/tap", { method: "POST", headers: { ...H, "sec-fetch-site": "cross-site" }, body: "{}" })).status === 403, "cross-site fetch -> 403");
  check((await req("/tap", { method: "POST", headers: H, body: "x".repeat(5000) })).status === 413, "oversized body -> 413");
  for (const r of ["unlock", "enroll", "passkey-add", "passkey-unlock", "passkey-remove", "escalate", "goto", "login", "dismiss", "pair", "text", "snap", "cookies", "nav", "close", "finish", "mode"]) {
    const g = await req("/" + r, { headers: { cookie } }), p = await req("/" + r, { method: "POST", headers: H, body: "{}" });
    check(g.status === 404 && p.status === 404, `route ${r} does not exist (GET and POST -> 404)`, [g.status, p.status]);
  }
  check(calls.every((c) => c[0] === "phone"), "every upstream call used the phone token");
  const open = await (await req("/open")).json();
  check(open.open === true && Object.keys(open).sort().join() === "open,until", "presence probe says only open/until");
  // the served script boots in a fake DOM and reaches the control view
  const els = new Map();
  const el = (id) => { if (!els.has(id)) els.set(id, { id, hidden: id === "app", textContent: "", value: "", style: {}, onclick: null, classList: { add() {}, remove() {}, contains: () => false }, addEventListener() {}, setAttribute() {}, getBoundingClientRect: () => ({ top: 0, left: 0, width: 1, height: 1, bottom: 1, right: 1 }), appendChild() {}, remove() {}, blur() {}, focus() {} }); return els.get(id); };
  const posted = [];
  const fakeFetch = (p, o) => { posted.push(String(p).split("?")[0]); return fetch(`${base}/${String(p).replace(/^\//, "")}`, { ...(o || {}), headers: { ...(o && o.headers), cookie, origin: base } }); };
  const win = { addEventListener() {}, visualViewport: null };
  const ctx = vm.createContext({ document: { getElementById: el, body: { classList: { add() {}, remove() {}, contains: () => false } }, createElement: () => el("x" + Math.random()) },
    fetch: fakeFetch, window: win, URL, setTimeout, setInterval: () => 0, clearTimeout, Date, JSON, Math, console });
  const js = html.match(/<script>([\s\S]*)<\/script>/)[1];
  vm.runInContext(js, ctx, { filename: "served-page.js" });
  await sleep(1200);
  check(el("app").hidden === false && el("gate").hidden === true, "page boots into the control view after the first status");
  check(el("cta").textContent === "Take over" && el("dk").textContent === "Agent is using the browser", "dock: agent working -> Take over", [el("cta").textContent, el("dk").textContent]);
  check(typeof win.agentry?.takeover === "function" && typeof win.agentry?.signInSecurely === "function" && win.agentry.phase === "working", "window.agentry is there for the app");
  check(posted.includes("status"), "the page polled status");
  // anti-phishing: the registrable domain is shown prominently only while the user is in control, and updates on navigation
  check(el("dm").hidden === true, "domain banner hidden while the agent drives", el("dm").hidden);
  stubStatus.phase = "you"; stubStatus.control = "user"; stubStatus.host = "login.paypal.com"; stubStatus.site = "paypal.com";
  await win.agentry.takeover();   // the real user action: posts takeover, then polls status
  check(el("dm").hidden === false && el("dm").textContent === "paypal.com", "domain banner shows the registrable domain while the user is in control", [el("dm").hidden, el("dm").textContent]);
  stubStatus.host = "paypal.com.evil.io"; stubStatus.site = "evil.io";
  await sleep(1400);   // frame refreshes pick up the new site within ~700 ms
  check(el("dm").textContent === "evil.io", "domain banner updates on navigation", el("dm").textContent);
} catch (e) { ok = false; console.log("FAIL exception " + (e.stack || e)); }
finally { child.kill(); stub.close(); }
console.log(ok ? "\nCONTROLLER CHECK PASSED" : "\nCONTROLLER CHECK FAILED");
process.exit(ok ? 0 : 1);
