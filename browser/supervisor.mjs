// Supervisor: window.mjs (the browser, 127.0.0.1:UPSTREAM_PORT) + controller.mjs (the phone page, 127.0.0.1:UI_PORT) + a FOREGROUND
// `tailscale serve` mapping for the controller. One command starts everything; ANY child exit or signal stops everything (nothing is
// restarted), and stopping also removes the tailscale mapping so the port cannot forward to something else later.
//
//   REMOTE_LOGIN_TOKEN=<hex> node supervisor.mjs <outDir>
// env: TTL_MIN (120)  IDLE_MIN (15)  UPSTREAM_PORT (9340)  UI_PORT (9341)  TS_SERVE_PORT (8445; "0" = do not touch tailscale, local links only)
//      TAILSCALE_BIN (tailscale)  START_URL  HEADLESS  SENSITIVE_EXTRA  AGENTRY_NODE_DIR  CAMOUFOX_INSTALL_DIR  (passed to window.mjs)
//      PAIR_WINDOW_MIN (60, clamp 15..120: how long the link can still be opened for the FIRST pairing; there is no re-pairing)
//      PAIR_LINK_FILE (where the link is written; default: a random name in the OS temp dir)  EXIT_WITH_PARENT=1 (stop when stdin closes)
// The supervisor invents PHONE_TOKEN (screen + typing, known only to the two children) and PAIR_KEY (one pairing link), and writes
//   $PAIR_LINK_FILE = https://<this machine>.ts.net:<port>/?k=<PAIR_KEY>#agentry-guest      <- the link the agent posts to the user
// The agent keeps only REMOTE_LOGIN_TOKEN: it cannot see the phone routes or press the phone's buttons.
// Startup also sweeps stale Playwright temp profiles (os.tmpdir()/*playwright_firefoxdev_profile-*) older than 24 h: a hard kill skips their cleanup.
import { spawn, spawnSync } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const TOKEN = process.env.REMOTE_LOGIN_TOKEN || "";
const OUT = process.argv[2] || "";
const HERE = path.dirname(fileURLToPath(import.meta.url));
if (!OUT) { console.error("usage: supervisor.mjs <outDir>"); process.exit(2); }
if (!/^[0-9a-f]{24,64}$/.test(TOKEN)) { console.error("REMOTE_LOGIN_TOKEN missing (24-64 hex chars)"); process.exit(2); }
const UP_PORT = +(process.env.UPSTREAM_PORT || 9340), UI_PORT = +(process.env.UI_PORT || 9341);
const SERVE_PORT = String(process.env.TS_SERVE_PORT === undefined ? "8445" : process.env.TS_SERVE_PORT);
const TS = process.env.TAILSCALE_BIN || "tailscale";
const PAIR_WINDOW_MIN = String(Math.min(120, Math.max(15, Math.round(+process.env.PAIR_WINDOW_MIN) || 60)));
fs.mkdirSync(OUT, { recursive: true });
const hex = () => crypto.randomBytes(18).toString("hex");
const PHONE_TOKEN = hex(), PAIR_KEY = hex();
const say = (m) => fs.appendFileSync(path.join(OUT, "supervisor.log"), `[sup ${new Date().toISOString().slice(11, 19)}] ${m}\n`);
const tsOn = SERVE_PORT !== "0" && SERVE_PORT !== "";
const PAIR_LINK_FILE = process.env.PAIR_LINK_FILE || path.join(os.tmpdir(), "agentry-pair-" + crypto.randomBytes(9).toString("hex") + ".txt");

let dnsName = "";
if (tsOn) {
  const r = spawnSync(TS, ["status", "--json"], { encoding: "utf8", windowsHide: true, timeout: 15000 });
  try { dnsName = JSON.parse(r.stdout).Self.DNSName.replace(/\.$/, ""); } catch { /* handled below */ }
  if (!dnsName) { console.error("could not read this machine's tailscale name (tailscale status --json)"); process.exit(3); }
}
const UI_HOSTS = tsOn ? [`${dnsName}:${SERVE_PORT}`].concat(SERVE_PORT === "443" ? [dnsName] : []).join(",") : `127.0.0.1:${UI_PORT},localhost:${UI_PORT}`;
const PAIR_LINK = tsOn ? `https://${dnsName}:${SERVE_PORT}/?k=${PAIR_KEY}#agentry-guest` : `http://127.0.0.1:${UI_PORT}/?k=${PAIR_KEY}#agentry-guest`;

// best effort: only dirs named *playwright_firefoxdev_profile-* older than 24 h (a younger one may belong to another Playwright process); symlinks are never followed
function sweepStaleProfiles(dir, now = Date.now()) {
  let n = 0;
  try {
    for (const name of fs.readdirSync(dir)) {
      if (!name.includes("playwright_firefoxdev_profile-")) continue;
      try {
        const p = path.join(dir, name), st = fs.lstatSync(p);
        if (!st.isDirectory() || st.isSymbolicLink() || now - st.mtimeMs < 24 * 3600 * 1000) continue;
        fs.rmSync(p, { recursive: true, force: true }); n++;
      } catch { /* in use or no rights: leave it */ }
    }
  } catch { /* no temp dir to read */ }
  return n;
}
if (tsOn) spawnSync(TS, ["serve", `--https=${SERVE_PORT}`, "off"], { windowsHide: true, timeout: 15000 });   // leftover of a run that was killed hard
try { fs.rmSync(PAIR_LINK_FILE, { force: true }); } catch {}
{ const n = sweepStaleProfiles(os.tmpdir()); if (n) say(`swept ${n} stale browser profile dir(s) older than 24 h`); }

const kids = new Map();
let stopping = false;
async function stopAll(why) {
  if (stopping) return; stopping = true; say("stopping: " + why);
  // ask the window to close its browser properly first (a hard kill could orphan it), wait up to 10 s, then kill whatever is left
  if (kids.has("window")) {
    try { await fetch(`http://127.0.0.1:${UP_PORT}/${TOKEN}/close`, { method: "POST", body: "{}", signal: AbortSignal.timeout(2500) }); } catch {}
    for (let i = 0; i < 100 && kids.has("window"); i++) await new Promise((r) => setTimeout(r, 100));
  }
  for (const [, k] of kids) { try { k.kill(); } catch {} }
  if (tsOn) { try { spawnSync(TS, ["serve", `--https=${SERVE_PORT}`, "off"], { windowsHide: true, timeout: 15000 }); say("tailscale serve off"); } catch {} }
  try { fs.rmSync(PAIR_LINK_FILE, { force: true }); } catch {}
  setTimeout(() => process.exit(0), 600);
}

function start(name, args, env, exe) {
  const logFd = fs.openSync(path.join(OUT, name + ".log"), "a");
  // stdin is a pipe we never write to: when this supervisor dies, the pipe closes and the child exits by itself (EXIT_WITH_PARENT)
  const p = spawn(exe || process.execPath, args, { env: { ...process.env, ...env, EXIT_WITH_PARENT: "1" }, stdio: ["pipe", logFd, logFd], windowsHide: true });
  kids.set(name, p);
  say(`${name} started pid=${p.pid}`);
  p.on("error", (e) => say(`${name} failed to start: ${e.code || e.message}`));
  p.on("exit", (code, sig) => { kids.delete(name); stopAll(`${name} exited code=${code} sig=${sig}`); });
}

// window.mjs answers on its port only after the browser is up; the controller and the link come after that
start("window", [path.join(HERE, "window.mjs"), OUT, String(UP_PORT)], { REMOTE_LOGIN_TOKEN: TOKEN, PHONE_TOKEN, TTL_MIN: String(process.env.TTL_MIN || 120) });
const upReady = async () => { try { const r = await fetch(`http://127.0.0.1:${UP_PORT}/${TOKEN}/status`, { signal: AbortSignal.timeout(1500) }); return r.ok; } catch { return false; } };
(async () => {
  for (let i = 0; i < 240 && !stopping && !(await upReady()); i++) await new Promise((r) => setTimeout(r, 500));
  if (stopping) return;
  if (!(await upReady())) return stopAll("the browser did not come up within 120 s");
  start("controller", [path.join(HERE, "controller.mjs")],
    { PHONE_TOKEN, PAIR_KEY, UI_HOSTS, UPSTREAM_PORT: String(UP_PORT), UI_PORT: String(UI_PORT), REMOTE_LOGIN_TOKEN: "",
      TS_SERVE_PORT: tsOn ? SERVE_PORT : "", PAIR_LINK_FILE, PAIR_WINDOW_MIN, TAILSCALE_BIN: TS });
  await new Promise((r) => setTimeout(r, 1500));
  if (stopping) return;
  const finish = () => { fs.writeFileSync(PAIR_LINK_FILE, PAIR_LINK + "\n", { mode: 0o600 }); say("pair link file written"); console.log("READY pair_link_file=" + PAIR_LINK_FILE); };   // path only, never the key
  if (!tsOn) return finish();
  // FOREGROUND serve (no --bg): the tailnet mapping lives exactly as long as this child process
  start("tailscale_serve", ["serve", `--https=${SERVE_PORT}`, `http://127.0.0.1:${UI_PORT}`], {}, TS);
  await new Promise((r) => setTimeout(r, 3000));
  try { const r = await fetch(`https://${dnsName}:${SERVE_PORT}/`, { signal: AbortSignal.timeout(6000) }); say("tailscale serve on (probe HTTP " + r.status + ")"); finish(); }   // 403 without a cookie is the expected answer
  catch (e) { say("tailscale serve FAILED: " + (e.cause?.code || e.message)); stopAll("tailscale serve does not answer"); }
})();
for (const s of ["SIGTERM", "SIGINT", "SIGHUP"]) { try { process.on(s, () => stopAll(s)); } catch { /* not on this platform */ } }
if (process.env.EXIT_WITH_PARENT === "1") { process.stdin.on("end", () => stopAll("parent gone")); process.stdin.on("error", () => {}); process.stdin.resume(); }
say(`supervisor up; ports ${UP_PORT}/${UI_PORT}; tailscale ${tsOn ? "on " + SERVE_PORT : "off"}`);
setInterval(() => say(`alive kids=${[...kids.keys()].join(",") || "none"}`), 15 * 60 * 1000).unref();
