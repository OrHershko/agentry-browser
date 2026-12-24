// The phone page: serves the control page and forwards ONLY allow-listed calls to window.mjs (PHONE role).
// This is the one thing `tailscale serve` exposes, and every device on the tailnet can reach it, so "tailnet only" is NOT the access control:
//  1. Host must be in UI_HOSTS (blocks DNS rebinding); cross-site Sec-Fetch-Site is refused.
//  2. Opening /?k=<PAIR_KEY> sets an HttpOnly Secure SameSite=Strict session cookie and redirects to /. The key works ONCE (first wins, no
//     re-pairing) and only within PAIR_WINDOW_MIN minutes of start.
//  3. Every other route needs that cookie. POSTs also need Origin == https://<Host> and Content-Type application/json (blocks CSRF).
//  4. Routes are an allow-list: GET / frame status open; POST tap type key scroll back takeover done lock. Nothing that reads page text, cookies or storage.
// Env (set by supervisor.mjs): PHONE_TOKEN PAIR_KEY UI_HOSTS UPSTREAM_PORT UI_PORT [PAIR_WINDOW_MIN (60, clamp 15..120)] [TS_SERVE_PORT]
import http from "node:http";
import crypto from "node:crypto";

const PHONE = process.env.PHONE_TOKEN || "";
const PAIR = process.env.PAIR_KEY || "";
const UP = +(process.env.UPSTREAM_PORT || 9340);
const PORT = +(process.env.UI_PORT || 9341);
const HOSTS = new Set(String(process.env.UI_HOSTS || "").toLowerCase().split(",").map((s) => s.trim()).filter(Boolean));
if (!/^[0-9a-f]{24,64}$/.test(PHONE) || !/^[0-9a-f]{24,64}$/.test(PAIR) || !HOSTS.size) { console.error("PHONE_TOKEN, PAIR_KEY and UI_HOSTS are required"); process.exit(2); }
// local runs only (tailscale publishing off, hosts are 127.0.0.1:<port> / localhost:<port>): the POST Origin check also accepts http://<host>
const LOCAL_HTTP_ORIGIN = !process.env.TS_SERVE_PORT;
const clampNum = (v, d, lo, hi) => Math.min(hi, Math.max(lo, Number.isFinite(+v) && +v > 0 ? +v : d));
const PAIR_WINDOW_MS = clampNum(process.env.PAIR_WINDOW_MIN, 60, 15, 120) * 60 * 1000, T0 = Date.now();

const GET_ROUTES = new Set(["frame", "status"]);
const POST_ROUTES = new Set(["tap", "type", "key", "scroll", "back", "takeover", "done", "lock"]);
let SESS = null, pairings = 0;

const eq = (a, b) => { const x = Buffer.from(String(a || "")), y = Buffer.from(String(b || "")); return x.length === y.length && x.length > 0 && crypto.timingSafeEqual(x, y); };
const cookieOf = (req, name) => { for (const c of String(req.headers.cookie || "").split(";")) { const [k, ...v] = c.trim().split("="); if (k === name) return v.join("="); } return ""; };
const sessionOk = (req) => SESS !== null && eq(cookieOf(req, "s"), SESS);
const CSP = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self' blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'";
const jsonOut = (res, code, o) => { res.writeHead(code, { "content-type": "application/json; charset=utf-8", "cache-control": "no-store", "x-content-type-options": "nosniff" }); res.end(JSON.stringify(o)); };

function proxy(req, res, route, body) {
  const opts = { host: "127.0.0.1", port: UP, path: `/${PHONE}/${route}`, method: req.method, headers: {} };
  if (body) { opts.headers["content-type"] = "application/json"; opts.headers["content-length"] = Buffer.byteLength(body); }
  const p = http.request(opts, (r) => {
    const h = {}; for (const k of ["content-type", "x-vw", "x-vh", "x-site"]) if (r.headers[k]) h[k] = r.headers[k];
    h["cache-control"] = "no-store"; h["x-content-type-options"] = "nosniff";
    res.writeHead(r.statusCode || 502, h);
    r.pipe(res);
  });
  p.on("error", () => { try { res.writeHead(502); res.end("upstream"); } catch {} });
  if (body) p.write(body);
  p.end();
}

const PAGE = `<!doctype html><html lang="en" dir="ltr"><head><meta charset="utf-8">
<meta name="color-scheme" content="dark">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no,viewport-fit=cover">
<title>Remote browser</title><style>
*{box-sizing:border-box}
html,body{height:100%;margin:0;overflow:hidden;background:#0e0e10;color:#e8ecf4;font:15px -apple-system,Segoe UI,Arial,sans-serif}
[hidden]{display:none!important}
.gate{display:block;height:100dvh;overflow:auto;background:#0e0e10;color:#ececf0;font-family:-apple-system,BlinkMacSystemFont,"SF Pro Text","Segoe UI",system-ui,sans-serif;padding:calc(env(safe-area-inset-top) + 32px) 20px}
.gate h2{margin:4px 0 0;font-size:28px;line-height:34px;font-weight:600}
#app{display:flex;flex-direction:column;height:100dvh;position:relative;background:#0b0b0d;--accent:#0a5fd0;--line:#2a2a2e;--muted:#8d8d96;--text:#f2f2f5}
#app button{font:inherit;color:inherit;border:0;cursor:pointer;-webkit-tap-highlight-color:transparent}
#wrap{flex:1 1 auto;min-height:0;display:flex;align-items:center;justify-content:center;background:#0b0b0d;position:relative;z-index:1;overflow:hidden}
#f{max-width:100%;max-height:100%;width:auto;height:auto;display:block;touch-action:none;-webkit-user-select:none;user-select:none;-webkit-touch-callout:none}
.fl{position:absolute;z-index:30;display:flex;align-items:center;color:var(--text);background:rgba(32,32,36,.74);-webkit-backdrop-filter:blur(24px) saturate(180%);backdrop-filter:blur(24px) saturate(180%);border:1px solid rgba(255,255,255,.14);box-shadow:0 8px 24px rgba(0,0,0,.3)}
@media (prefers-reduced-transparency:reduce){.fl{background:#232327;-webkit-backdrop-filter:none;backdrop-filter:none}}
#st{left:50%;transform:translateX(-50%);bottom:calc(env(safe-area-inset-bottom) + 84px);max-width:calc(100% - 48px);min-height:40px;border-radius:20px;padding:0 18px;justify-content:center;font-size:15px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;direction:ltr;pointer-events:none;opacity:0}
#st.on{opacity:1}
@media (prefers-reduced-motion:no-preference){#st{transition:opacity .25s ease-out}}
#dm{left:50%;transform:translateX(-50%);top:calc(env(safe-area-inset-top) + 12px);max-width:calc(100% - 40px);min-height:34px;border-radius:17px;padding:0 16px;justify-content:center;font-size:16px;font-weight:700;letter-spacing:.2px;pointer-events:none;direction:ltr;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#mn{flex:none;width:44px;height:44px;border-radius:50%;justify-content:center;padding:0;background:rgba(255,255,255,.12)}
.dots{width:4px;height:4px;border-radius:50%;background:currentColor;box-shadow:-8px 0 currentColor,8px 0 currentColor}
.dock{left:12px;right:12px;bottom:calc(env(safe-area-inset-bottom) + 12px);height:60px;border-radius:30px;padding:0 8px;gap:10px;justify-content:space-between;font-size:16px;font-weight:500}
#dk{flex:1;min-width:0;overflow:hidden;line-height:20px;display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2}
.cta{min-height:44px;padding:0 22px;border-radius:22px;background:var(--accent);color:#fff;font-size:17px;font-weight:600;white-space:nowrap}
.cta:active,#mn:active{opacity:.7}
.in{position:absolute;left:0;bottom:0;width:1px;height:1px;opacity:0;overflow:hidden;pointer-events:none;z-index:1}
.in input{width:1px;height:1px;border:0;padding:0;background:transparent;color:transparent;caret-color:transparent;font-size:16px;direction:ltr;outline:0}
#sheet,#hsheet{position:absolute;inset:0;z-index:40;display:flex;flex-direction:column;justify-content:flex-end;background:rgba(0,0,0,.5)}
#sheet .pnl,#hsheet .pnl{background:#1a1a1d;border-radius:16px 16px 0 0;padding:6px 0 calc(env(safe-area-inset-bottom) + 12px);max-height:84%;overflow:auto}
.sh{margin:0;padding:16px 20px 6px;color:var(--muted);font-size:13px;line-height:20px}
.it{display:flex;align-items:center;width:100%;min-height:52px;padding:0 20px;font-size:17px;background:none;text-align:left}
.it+.it{border-top:1px solid var(--line)}
.it:active{background:#222226}
.keys{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;padding:2px 20px 4px}
.keys button{min-height:48px;border-radius:12px;background:#26262b;font-size:17px}
body.kb .dock{display:none}
body.kb #wrap{align-items:flex-start;justify-content:center}
body.kb #f{width:100%;max-width:none;max-height:none;height:auto}
</style></head><body>
<div id="gate" class="gate"><h2 id="gh">Starting…</h2></div>
<div id="app" hidden>
<div id="wrap"><img id="f" alt=""></div>
<div class="fl" id="st" role="status" aria-live="polite"></div>
<div class="fl" id="dm" hidden aria-label="Current site"></div>
<div class="fl dock"><button class="fl" id="mn" style="position:static;box-shadow:none;border:0" aria-label="Options" aria-haspopup="dialog" aria-expanded="false" onclick="sheet(true)"><span class="dots"></span></button><span id="dk">Agent is using the browser</span><button class="cta" id="cta" onclick="takeover()">Take over</button></div>
<div class="in"><input id="t" type="text" inputmode="text" enterkeyhint="go" autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false" aria-label="Keyboard input"></div>
<div id="sheet" hidden onclick="if(event.target===this)sheet(false)"><div class="pnl" role="dialog" aria-label="Browser controls">
<p class="sh">Page</p>
<button class="it" onclick="post('back',{});sheet(false)">Back to the previous page</button>
<button class="it" onclick="closeNow();sheet(false)">Close this window</button>
<p class="sh">Keys</p><div class="keys"><button onclick="key('Tab')">Tab</button><button onclick="key('Enter')">Enter</button><button onclick="key('Backspace')">Delete</button></div>
</div></div>
<div id="hsheet" hidden onclick="if(event.target===this)hbShow(false)"><div class="pnl" role="dialog" aria-label="Hand back"><p class="sh" id="hbt"></p><button class="it" onclick="finishBack(false)">Hand back signed in</button><button class="it" onclick="finishBack(true)">Sign out and hand back</button><button class="it" onclick="hbShow(false)">Cancel</button></div></div>
</div>
<script>
const $=id=>document.getElementById(id);
let vw=430,vh=860,live=false,phase='working',logins=[],blockedAt=null,field=false,site='';const img=$('f'),tin=$('t');
const INP=['tap','type','key','scroll','back'];
const canTouch=()=>phase==='you';
async function post(p,b){if(INP.indexOf(p)>=0&&!canTouch()){if(p!=='scroll')say('Take over to use the page');return null}
  try{return await fetch(p,{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(b||{})})}catch(e){return null}finally{setTimeout(tick1,250)}}
async function tick1(){try{const r=await fetch('frame?'+Date.now());if(!r.ok)return;vw=+r.headers.get('x-vw')||430;vh=+r.headers.get('x-vh')||860;const s=r.headers.get('x-site');if(s!==null){site=s;paintDomain()}const u=URL.createObjectURL(await r.blob());const o=img.src;img.src=u;if(o&&o.startsWith('blob:'))URL.revokeObjectURL(o)}catch(e){}}
(function loop(){(live?tick1():Promise.resolve()).finally(()=>setTimeout(loop,700))})();
let lastT=0,tapY=0.3;
function zoomFrame(){if(!document.body.classList.contains('kb')){img.style.marginTop='';return}
  const w=$('wrap'),ih=img.getBoundingClientRect().height,wh=w.clientHeight;
  img.style.marginTop=(-Math.min(Math.max(tapY*ih-wh/2,0),Math.max(ih-wh,0)))+'px'}
tin.addEventListener('focus',()=>{document.body.classList.add('kb');zoomFrame();setTimeout(zoomFrame,350)});
tin.addEventListener('blur',()=>{document.body.classList.remove('kb');zoomFrame()});
img.addEventListener('load',zoomFrame);window.addEventListener('resize',zoomFrame);
if(window.visualViewport)window.visualViewport.addEventListener('resize',zoomFrame);
function dot(cx,cy){const w=$('wrap'),b=w.getBoundingClientRect(),d=document.createElement('div');d.style.cssText='position:absolute;left:'+(cx-b.left-13)+'px;top:'+(cy-b.top-13)+'px;width:26px;height:26px;border-radius:50%;background:rgba(255,60,60,.5);border:2px solid #fff;pointer-events:none;z-index:5';w.appendChild(d);setTimeout(()=>d.remove(),600)}
let toastT=0;
function say(m){const e=$('st');e.textContent=m;e.classList.add('on');clearTimeout(toastT);toastT=setTimeout(()=>e.classList.remove('on'),2600)}
function setField(on){field=on;if(!on)try{tin.blur()}catch(e){}paintDock()}
function offField(){if(field)setField(false)}
function paintDomain(){const d=$('dm');if(phase==='you'&&site){d.textContent=site;d.hidden=false}else{d.hidden=true}}
function paintDock(){const d=$('dk'),c=$('cta');c.hidden=false;paintDomain();
  if(phase!=='you'&&field){field=false;try{tin.blur()}catch(e){}}
  if(phase==='you'){d.textContent=field?'Text field selected':"You're in control";c.textContent=field?'Keyboard':'Hand back';c.onclick=field?openType:handback}
  else if(phase==='needs_you'){d.textContent='The agent needs you';c.textContent='Take over';c.onclick=takeover}
  else{d.textContent='Agent is using the browser';c.textContent='Take over';c.onclick=takeover}}
function openType(){try{tin.focus()}catch(e){}}
function sheet(o){$('sheet').hidden=!o;$('mn').setAttribute('aria-expanded',o?'true':'false')}
window.addEventListener('keydown',e=>{if(e.key==='Escape'){sheet(false);hbShow(false)}});
let shadow='',composing=false;
function sendType(s){if(s)post('type',{text:s,enter:false})}
function syncField(){const v=tin.value;let i=0;while(i<shadow.length&&i<v.length&&shadow[i]===v[i])i++;
  const del=shadow.length-i,add=v.slice(i);shadow=v;
  (async()=>{for(let n=0;n<del;n++)await post('key',{key:'Backspace'});sendType(add)})();
  if(shadow.length>150){tin.value='';shadow=''}}
tin.addEventListener('compositionstart',()=>{composing=true});
tin.addEventListener('compositionend',()=>{composing=false;syncField()});
tin.addEventListener('input',()=>{if(!composing)syncField()});
tin.addEventListener('keydown',e=>{
  if(e.key==='Enter'){e.preventDefault();post('key',{key:'Enter'});tin.value='';shadow='';return}
  if(e.key==='Backspace'&&!tin.value){e.preventDefault();post('key',{key:'Backspace'})}});
tin.addEventListener('focus',()=>{tin.value='';shadow=''});
async function tapAt(cx,cy){
  const now=Date.now();if(now-lastT<300)return;lastT=now;
  if(!canTouch()){say('Take over to use the page');return}
  const r=img.getBoundingClientRect();
  if(cy<r.top||cy>r.bottom||cx<r.left||cx>r.right)return;
  const x=(cx-r.left)/r.width*vw,y=(cy-r.top)/r.height*vh;tapY=y/vh;dot(cx,cy);
  const res=await post('tap',{x:Math.round(x),y:Math.round(y)});
  if(!(res&&res.ok)){say('Tap failed, try again');return}
  let j={};try{j=await res.clone().json()}catch(e){}
  setField(!!j.edit)}
let ts=null,moved=false,lastY=0,pend=0,sct=0;
img.addEventListener('touchstart',e=>{const t=e.touches[0];ts={x:t.clientX,y:t.clientY};lastY=t.clientY;moved=false;pend=0},{passive:true});
img.addEventListener('touchmove',e=>{if(!ts)return;e.preventDefault();const t=e.touches[0];
  if(!moved&&Math.hypot(t.clientX-ts.x,t.clientY-ts.y)>10)moved=true;
  if(moved){const r=img.getBoundingClientRect();pend+=(lastY-t.clientY)/r.height*vh*1.1;lastY=t.clientY;
    const now=Date.now();if(now-sct>140&&Math.abs(pend)>5){sct=now;const d=pend;pend=0;post('scroll',{dy:Math.round(d)});lastT=now;offField()}}},{passive:false});
img.addEventListener('touchend',e=>{const t=e.changedTouches[0];e.preventDefault();if(!t||!ts)return;const was=moved;ts=null;
  if(was){if(Math.abs(pend)>2)post('scroll',{dy:Math.round(pend)});pend=0;return}
  tapAt(t.clientX,t.clientY)},{passive:false});
img.addEventListener('touchcancel',()=>{ts=null;moved=false});
img.addEventListener('click',e=>tapAt(e.clientX,e.clientY));
function key(k){post('key',{key:k})}
function handback(){if(logins.length){hbShow(true);return}finishBack(false)}
function hbShow(o){if(o)$('hbt').textContent='You signed in to '+logins.join(', ');$('hsheet').hidden=!o}
async function takeover(){const r=await post('takeover',{});if(!(r&&r.ok)){say('Cannot take over right now');return}await poll()}
async function finishBack(so){hbShow(false);const r=await post('done',{signOut:!!so});if(!(r&&r.ok)){say('Not handed back, try again');return}
  say(so?'Signed out. The agent continues':'The agent continues');poll()}
async function closeNow(){say('Closing…');await post('lock',{})}
function signInSecurely(){say('Not available in this window')}
async function poll(){
  try{const r=await(await fetch('status')).json();
    if(!live){live=true;$('gate').hidden=true;$('app').hidden=false;tick1()}
    phase=['working','you','needs_you'].indexOf(r.phase)>=0?r.phase:'working';
    site=typeof r.site==='string'?r.site:site;
    logins=Array.isArray(r.guestLogins)?r.guestLogins.filter(x=>typeof x==='string').slice(0,5):[];
    if(typeof r.blockedAt==='string'&&r.blockedAt!==blockedAt){if(blockedAt!==null||Date.now()-Date.parse(r.blockedAt)<10000)say('That site is not available in this window');blockedAt=r.blockedAt}
    paintDock();
    try{const h=window.webkit&&window.webkit.messageHandlers&&window.webkit.messageHandlers.agentry;if(h)h.postMessage({phase:phase,site:null})}catch(e){}
  }catch(e){if(live)say('Cannot reach the browser')}}
window.agentry={takeover:takeover,handback:handback,signInSecurely:signInSecurely,get phase(){return phase}};
poll();setInterval(poll,3000);
</script></body></html>`;

http.createServer((req, res) => {
  const deny = (code, msg) => { res.writeHead(code, { "content-type": "text/plain; charset=utf-8", "cache-control": "no-store" }); res.end(msg || "no"); };
  const host = String(req.headers.host || "").toLowerCase();
  if (!HOSTS.has(host)) { console.log("refused host"); return deny(421); }
  const sfs = req.headers["sec-fetch-site"];
  if (sfs && sfs !== "same-origin" && sfs !== "none") return deny(403);
  const u = new URL(req.url, "http://x");
  const route = u.pathname.split("/").filter(Boolean)[0] || "";

  if (!route) {
    if (req.method !== "GET") return deny(405);
    const k = u.searchParams.get("k");
    if (k !== null) {
      if (sessionOk(req)) { res.writeHead(302, { location: "/", "cache-control": "no-store" }); return res.end(); }   // reload of an already paired view
      if (Date.now() - T0 < PAIR_WINDOW_MS && pairings < 1 && eq(k, PAIR)) {
        pairings++;   // counted before the async call so concurrent requests cannot pair twice
        const pr = http.request({ host: "127.0.0.1", port: UP, path: `/${PHONE}/pair`, method: "POST", headers: { "content-type": "application/json", "content-length": 2 } }, (r) => {
          r.resume();
          if (r.statusCode !== 200) return deny(403, "pair link expired or already used");   // the window refused (already paired): the key stays spent
          SESS = crypto.randomBytes(24).toString("hex");
          console.log("paired");
          res.writeHead(302, { location: "/", "set-cookie": `s=${SESS}; HttpOnly; Secure; SameSite=Strict; Path=/; Max-Age=14400`, "cache-control": "no-store" });
          res.end();
        });
        pr.on("error", () => { pairings--; deny(502, "upstream"); });
        pr.end("{}");
        return;
      }
      console.log("pairing refused (expired, used up or wrong key)");
      return deny(403, "pair link expired or already used");
    }
    if (!sessionOk(req)) return deny(403, "pair link required");
    res.writeHead(200, { "content-type": "text/html; charset=utf-8", "cache-control": "no-store", "x-content-type-options": "nosniff",
      "referrer-policy": "no-referrer", "content-security-policy": CSP });
    return res.end(PAGE);
  }
  // presence probe for the app: unauthenticated on purpose, says only whether a window is open (no host, title, key)
  if (req.method === "GET" && route === "open") return jsonOut(res, 200, { open: true, until: null });
  if (!sessionOk(req)) return deny(403);
  if (req.method === "GET" && GET_ROUTES.has(route)) return proxy(req, res, route, null);
  if (req.method === "POST" && POST_ROUTES.has(route)) {
    if (req.headers.origin !== "https://" + host && !(LOCAL_HTTP_ORIGIN && req.headers.origin === "http://" + host)) return deny(403);
    if (!/^application\/json\b/i.test(String(req.headers["content-type"] || ""))) return deny(415);
    let body = "", over = false;
    req.on("data", (c) => { if (over) return; body += c; if (body.length > 4096) { over = true; deny(413); } });
    req.on("end", () => { if (!over) proxy(req, res, route, body || null); });
    return;
  }
  return deny(404);
}).listen(PORT, "127.0.0.1", () => console.log("controller on " + PORT + " -> " + UP));
if (process.env.EXIT_WITH_PARENT === "1") {
  process.stdin.on("error", () => {});
  process.stdin.on("end", async () => {   // the supervisor is gone (a hard kill gives no signal on Windows): undo what it set up
    console.log("supervisor gone: cleaning up");
    try { const { spawnSync } = await import("node:child_process"); if (process.env.TS_SERVE_PORT) spawnSync(process.env.TAILSCALE_BIN || "tailscale", ["serve", `--https=${process.env.TS_SERVE_PORT}`, "off"], { windowsHide: true, timeout: 15000 }); } catch {}
    try { if (process.env.PAIR_LINK_FILE) (await import("node:fs")).rmSync(process.env.PAIR_LINK_FILE, { force: true }); } catch {}
    process.exit(0);
  });
  process.stdin.resume();
}
