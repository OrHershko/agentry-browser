// Real window.mjs with a real Camoucat, loopback only, no tailscale, no controller. Run in the foreground after setup:
//   AGENTRY_NODE_DIR=<data>/runtime AGENTRY_BROWSER_EXE=<data>/camoucat/159.0-beta.48/<executable> node browser/tests/guest_check.mjs
// Uses the public internet for the network checks (duckduckgo.com, postman-echo.com); without it those are reported as SKIPPED, never faked.
//  stack A (port 9397): G1 starts at once, G2 never loads a sensitive host, G3 removed routes are gone, G4 phone/agent exclusivity,
//                       G5 pairing once, G7 private addresses never load, G6 leaves no browser profile behind
//  stack B (port 9398, IDLE_MIN=0.08): G12 a real action resets the idle timer, polling does not
import crypto from "node:crypto";
import http from "node:http";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
if (!process.env.AGENTRY_NODE_DIR || !process.env.AGENTRY_BROWSER_EXE) { console.log("set AGENTRY_NODE_DIR and AGENTRY_BROWSER_EXE (see the README)"); process.exit(2); }
const RUN = fs.mkdtempSync(path.join(os.tmpdir(), "agentry-gc-"));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const results = {}; let anyFail = false;
const check = (g, n, c, x) => { (results[g] ||= { ok: 0, fail: 0, skip: 0 }); if (c === "skip") { results[g].skip++; console.log(`skip ${g} ${n}`); return; }
  if (c) results[g].ok++; else { results[g].fail++; anyFail = true; } console.log(`${c ? "ok  " : "FAIL"} ${g} ${n}${c ? "" : " " + JSON.stringify(x)}`); };
const tmpProfiles = () => { try { return new Set(fs.readdirSync(os.tmpdir()).filter((f) => /^playwright.*profile/i.test(f))); } catch { return new Set(); } };

async function startStack({ port, env = {}, name }) {
  const PHONE = crypto.randomBytes(18).toString("hex"), AGENT = crypto.randomBytes(18).toString("hex"), OUT = path.join(RUN, name);
  const e = { ...process.env, REMOTE_LOGIN_TOKEN: AGENT, PHONE_TOKEN: PHONE, TTL_MIN: "30", EXIT_WITH_PARENT: "1", ...env };
  const child = spawn(process.execPath, [path.join(HERE, "..", "window.mjs"), OUT, String(port)], { env: e, stdio: ["pipe", "pipe", "pipe"], windowsHide: true });
  const S = { name, child, log: "", exited: false };
  child.stdout.on("data", (d) => (S.log += d)); child.stderr.on("data", (d) => (S.log += d)); child.on("exit", () => (S.exited = true));
  const call = async (tok, method, p, b) => {
    const r = await fetch(`http://127.0.0.1:${port}/${tok}/${p}`, { method, headers: { "content-type": "application/json" }, body: method === "POST" ? JSON.stringify(b || {}) : undefined, signal: AbortSignal.timeout(60000) });
    const ct = r.headers.get("content-type") || ""; let j = null, len = null;
    if (/json/.test(ct)) j = await r.json().catch(() => null); else len = Buffer.from(await r.arrayBuffer()).length;
    return { s: r.status, j, ct, len };
  };
  S.phone = (p, b) => call(PHONE, "POST", p, b); S.phoneGet = (p) => call(PHONE, "GET", p);
  S.agentGet = (p) => call(AGENT, "GET", p); S.agentPost = (p, b) => call(AGENT, "POST", p, b);
  S.status = async () => (await S.agentGet("status")).j;
  S.until = async (fn, ms = 30000) => { const t = Date.now(); for (;;) { if (await fn().catch(() => false)) return true; if (Date.now() - t > ms) return false; await sleep(400); } };
  for (let i = 0; i < 480 && !/listening on/.test(S.log) && !S.exited; i++) await sleep(250);
  S.up = /listening on/.test(S.log);
  S.stop = async () => { if (!S.exited) { await S.agentPost("close", {}).catch(() => {}); for (let i = 0; i < 60 && !S.exited; i++) await sleep(250); } if (!S.exited) { child.kill(); await sleep(1000); } };
  return S;
}
// a public fixture page: postman-echo.com echoes our html as text/html (no quotes in the html: JSON would escape them)
const fixture = (html) => "https://postman-echo.com/response-headers?" + new URLSearchParams({ "Content-Type": "text/html", x: html }).toString();
const profilesBefore = tmpProfiles();
const stacks = [];
try {
  // ================= stack A =================
  const A = await startStack({ port: 9397, name: "A", env: { SENSITIVE_EXTRA: "example.net" } }); stacks.push(A);
  check("G1", "stack A is listening", A.up, A.log.slice(-400));
  const s0 = await A.status();
  check("G1", "guest window: phase working, control agent, agent open, not paired, nothing saved", s0.tier === "guest" && s0.phase === "working" && s0.control === "agent" && s0.agent === "open" && s0.paired === false && s0.vaultSaved === false && s0.blockedAt === null, s0);
  const sn = await A.agentGet("snap");
  check("G1", "agent snap -> 200 image/jpeg", sn.s === 200 && /image\/jpeg/.test(sn.ct) && sn.len > 1000, sn);
  const net = await A.until(async () => /first page loaded/.test(A.log), 45000);
  const land = await A.status();
  check("G1", "landing page duckduckgo.com loaded", net ? /duckduckgo\.com$/.test(land.host) : "skip");
  check("G1", "status exposes the registrable domain (site)", net ? land.site === "duckduckgo.com" : "skip");
  const tx = await A.agentGet("text");
  check("G1", "agent text -> 200 with url and text", tx.s === 200 && typeof tx.j?.url === "string" && typeof tx.j?.text === "string", tx);

  // ---- G3: routes that do not exist in this release ----
  for (const r of ["cookies", "storage", "reqlog", "auth", "headers", "reqkeys", "captures", "frame"]) { const x = await A.agentGet(r); check("G3", `agent GET ${r} -> 404`, x.s === 404, x); }
  for (const r of ["fetch", "apiget", "unlock", "unlock-vaultkey", "goto", "login", "dismiss", "takeover", "done", "pair", "lock", "tap", "type"]) { const x = await A.agentPost(r, {}); check("G3", `agent token on ${r} -> 404`, x.s === 404, x); }
  for (const r of ["nav", "click", "insert", "ask", "close", "unlock", "escalate"]) { const x = await A.phone(r, { url: "https://example.com/" }); check("G3", `phone token on ${r} -> 404`, x.s === 404, x); }
  for (const r of ["snap", "text", "probe"]) { const x = await A.phoneGet(r); check("G3", `phone GET ${r} -> 404`, x.s === 404, x); }

  // ---- G5 pairing once, never wipes ----
  const url0 = (await A.agentGet("text")).j?.url;
  check("G5", "first pair -> 200", (await A.phone("pair", {})).s === 200);
  check("G5", "second pair -> 403", (await A.phone("pair", {})).s === 403);
  const st5 = await A.status();
  check("G5", "paired true, page unchanged, agent still open", st5.paired === true && st5.agent === "open" && (await A.agentGet("text")).j?.url === url0, st5);

  // ---- G4 exclusivity ----
  check("G4", "phone frame while the agent works -> 200", (await A.phoneGet("frame")).s === 200);
  for (const r of ["tap", "type", "key", "scroll", "back"]) { const x = await A.phone(r, { x: 10, y: 10, text: "a", key: "Tab", dy: 5 }); check("G4", `phone ${r} while agent drives -> 409`, x.s === 409 && x.j?.error === "agent in control", x); }
  check("G4", "agent key with a bad key name -> 400", (await A.agentPost("key", { key: "a\nb" })).s === 400);
  check("G4", "agent ask -> phase needs_you", (await A.agentPost("ask", {})).s === 200 && (await A.status()).phase === "needs_you");
  check("G4", "takeover -> phase you, control user", (await A.phone("takeover", {})).s === 200 && (await A.status()).control === "user");
  for (const r of ["snap", "text", "probe"]) { const x = await A.agentGet(r); check("G4", `agent ${r} while the user controls -> 409`, x.s === 409, x); }
  check("G4", "agent nav while the user controls -> 409", (await A.agentPost("nav", { url: "https://duckduckgo.com/" })).s === 409);
  const tp = await A.phone("tap", { x: 215, y: 430 });
  check("G4", "phone tap after takeover -> 200 {ok, edit, pw}", tp.s === 200 && tp.j?.ok === 1 && typeof tp.j?.edit === "boolean", tp);
  const dn = await A.phone("done", {}), sd = await A.status();
  check("G4", "Hand back -> control agent, doneCount 1, still nothing saved", dn.s === 200 && sd.control === "agent" && sd.doneCount === 1 && sd.vaultSaved === false && sd.phase === "working", sd);
  check("G4", "a second Hand back is idempotent", (await A.phone("done", {})).s === 200 && (await A.status()).doneCount === 1);

  // ---- G2 sensitive hosts never load ----
  const hostBefore = (await A.status()).host;
  for (const u of ["https://github.com/login", "https://accounts.google.com/", "https://www.paypal.com/", "https://www.reddit.com/", "https://x.com/", "https://www.gov.uk/",
    "https://onlinebanking.example.com/", "https://www.apple.com/", "http://www.reddit.com/", "https://WWW.GITHUB.COM./", "https://user:pw@github.com/", "https://www.example.net/"]) {
    const x = await A.agentPost("nav", { url: u }); check("G2", `nav ${u} -> 409 sensitive_blocked`, x.s === 409 && x.j?.error === "sensitive_blocked", x); }
  const sB = await A.status();
  check("G2", "page host unchanged and blockedAt set (the phone shows 'not available in this window')", sB.host === hostBefore && typeof sB.blockedAt === "string" && sB.phase === "working", sB);
  check("G2", "the status never says needs_unlock (no 'Sign in securely' in this release)", sB.phase !== "needs_unlock" && !("needsUnlock" in sB), sB);
  if (net) {
    for (const [target, re] of [["https://github.com/", /(^|\.)github\.com$/], ["https://www.paypal.com/", /(^|\.)paypal\.com$/], ["https://github.com./", /github\.com\.?$/]]) {
      const rd = await A.agentPost("nav", { url: "https://duckduckgo.com/l/?uddg=" + encodeURIComponent(target) }); await sleep(3500);
      const s2 = await A.status();
      check("G2", `redirect hop duckduckgo -> ${target}: the page never ends there`, rd.s === 200 && !re.test(s2.host || ""), { rd, host: s2.host });
    }
    const emb = await A.agentPost("nav", { url: fixture("<h1>embeds</h1><img src=https://avatars.githubusercontent.com/u/1><iframe src=https://x.com/></iframe><script src=https://github.com/x.js></script><img src=http://www.reddit.com/p.png>") });
    await sleep(5000);
    const sE = await A.status();
    if (emb.s === 200 && sE.host === "postman-echo.com") {
      check("G2", "a public page that embeds sensitive hosts loads itself", true);
      check("G2", "log: the sensitive subresources were blocked", /blocked image sensitive avatars\.githubusercontent\.com/.test(A.log) && /blocked (document|subdocument) sensitive x\.com/.test(A.log) && /blocked script sensitive github\.com/.test(A.log), A.log.slice(-900));
    } else check("G2", "fixture page (postman-echo.com) reachable", "skip");
    // ---- G7 private addresses never load ----
    for (const u of ["https://localtest.me/", "https://127.0.0.1/", "https://[::1]/", "https://foo.ts.net/", "https://router.local/"]) {
      const x = await A.agentPost("nav", { url: u }); await sleep(800);
      const h = (await A.status()).host;
      check("G7", `nav ${u} never loads a private address`, (x.s === 400 || x.s === 200) && !/127\.0\.0\.1|localtest\.me|::1|ts\.net|\.local$/.test(h || ""), { x, h });
    }
    // a loopback listener that counts hits: a public page redirects to it, the browser must never reach it
    let hits = 0;
    const trap = http.createServer((q, r) => { hits++; r.end("LOOPBACK"); });
    await new Promise((r) => trap.listen(9395, "127.0.0.1", r));
    const pr = await A.agentPost("nav", { url: "https://postman-echo.com/redirect-to?url=" + encodeURIComponent("http://127.0.0.1:9395/hit") }); await sleep(3500);
    const sR = await A.status();
    trap.close();
    check("G7", "a public page that redirects to a loopback port: no request reaches it", pr.s === 200 && hits === 0, { pr, hits });
    check("G7", "...and the window is parked, never 'on' the loopback address", !/127\.0\.0\.1/.test(sR.host || ""), sR.host);
  } else check("G2", "network checks", "skip");
  check("G2", "the log never shows a sensitive page load", !/first page loaded[\s\S]*first page loaded/.test(A.log));
  const during = tmpProfiles();
  await A.stop();
  check("G6", "stack A exited on close", A.exited, A.log.slice(-300));
  await sleep(1000);
  const left = [...tmpProfiles()].filter((f) => !profilesBefore.has(f));
  check("G6", "no browser profile of this run is left in the temp dir", left.length === 0, { left, during: [...during].filter((f) => !profilesBefore.has(f)) });

  // ================= stack B: idle =================
  const B = await startStack({ port: 9398, name: "B", env: { IDLE_MIN: "0.08" } }); stacks.push(B);
  check("G12", "stack B is listening", B.up, B.log.slice(-300));
  await sleep(2800);
  check("G12", "a real action (/text) before the idle limit", (await B.agentGet("text")).s === 200 && !B.exited);
  await sleep(3000);
  check("G12", "the real action reset the idle timer", !B.exited);
  const t0 = Date.now();
  while (!B.exited && Date.now() - t0 < 12000) { await B.agentGet("snap").catch(() => null); await B.phoneGet("frame").catch(() => null); await B.status().catch(() => null); await sleep(900); }
  check("G12", "polling status/snap/frame does not keep it alive: exits with 'closing: idle'", B.exited && /closing: idle/.test(B.log), B.log.slice(-300));
} catch (e) { anyFail = true; console.log("FAIL exception " + (e && e.stack ? e.stack.split("\n").slice(0, 3).join(" | ") : e)); }
finally {
  for (const S of stacks) { try { await S.stop(); } catch {} }
  try { fs.rmSync(RUN, { recursive: true, force: true }); } catch {}
}
console.log("\n" + Object.entries(results).sort().map(([g, r]) => `${g}: ${r.ok} ok, ${r.fail} fail${r.skip ? ", " + r.skip + " skipped" : ""}`).join("\n"));
console.log(anyFail ? "\nGUEST CHECK FAILED" : "\nGUEST CHECK PASSED");
if (anyFail) for (const S of stacks) console.log(`--- ${S.name} log tail ---\n` + S.log.slice(-900));
process.exit(anyFail ? 1 : 0);
