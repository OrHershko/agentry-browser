"""Feeder for the in-chat Browser card: publishes state.json + frame.jpg of one guest window.

    python -I -u feeder.py run  --out <window dir> --title <text> --static-root <cards dir> [--port 9340] [--interval 2]
                                [--host H] [--card-port 8446] [--open-port 8445] [--pair-file <path>]
    python -I -u feeder.py step --out <window dir> <text> | --clear
    python -I -u feeder.py stop --name bc-<32 hex> --static-root <cards dir>

The files go into a random folder <cards dir>/bc-<32 hex>/, which the plugin's read-only card server publishes as
https://<host>:<card port>/static/bc-<32 hex>/state.json|frame.jpg (card_server.py).
<window dir> holds agent.token (read every tick, never printed, never published) and card_step.txt.
`run` prints ONE JSON line on stdout (name, dir, state, frame, block, open), then loops until the window is gone or SIGINT/SIGTERM,
and always ends by publishing `closed`.

--pair-file <path> (optional): a file holding the pair link `https://<card host>:<open port>/?k=<36 lowercase hex>#agentry-guest|browser`
(exact shape, host must equal the card host, read once). The link then goes into the `open` field of the printed `block` (the chat
card's button can then pair). The key is printed nowhere else: not in the top-level `open` of the JSON line (that one stays
keyless), not in state.json, not on stderr, not in any error text.

state.json (v:1): phase (waiting|working|needs_you|closed: the vocabulary shipped apps decode), saved, step, site,
updated, frame, plus mode (waiting|working|you|needs_you|closed, and the older needs_unlock|escalating), tier (guest|secure|null),
paired (bool) and site_key (only while mode is needs_unlock and /status gave a [a-z]{1,24} site key; otherwise absent).
phase_of() maps /status to (phase, mode); a stack without phase/tier/control falls back to the three-way state/agent rule.

PRIVACY INVARIANT: frame.jpg exists only while /status says the agent is open (agent=open, and state=unlocked or tier=guest/secure)
AND the agent is in control (control=agent; a stack without `control` counts as agent). While the USER is in control (mode
`you`), while waiting, and in every other tick (agent locked, window unreachable, shutdown) the file is deleted in the SAME tick and
state.json says frame:false.
Stale rule: while the agent is open but /snap fails, the previous frame is kept for at most 3 failed ticks, then dropped.
Fixed card text (the agent's card_step.txt is ignored) in `you` and `needs_unlock`, so the agent cannot write over them.
"""
import argparse
import datetime
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

DEFAULT_PORT = 9340
NAME_RE = re.compile(r"^bc-[0-9a-f]{32}$")
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
HOST_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")
SITE_RE = re.compile(r"^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$")
CTRL_RE = re.compile("[\\x00-\\x1f\\x7f-\\x9f\\u2028\\u2029]")
URLQ_RE = re.compile(r"(\w+://[^\s?#]*)[?#]\S*")
STEP_MAX = 80
TITLE_MAX = 40
MAX_FRAME = 2 * 1024 * 1024
STALE_TICKS = 3          # failed /snap ticks during which the previous frame may stay
MISS_LIMIT = 3           # consecutive unreachable /status ticks before `closed`
MAX_AGE_SEC = 24 * 3600

PAIR_FILE_MAX = 512
SITE_KEY_RE = re.compile(r"[a-z]{1,24}")        # used with fullmatch: `$` would accept a trailing newline
TIERS = ("guest", "secure")

DEFAULT_STEP = {
    "waiting": "Starting the browser",
    "needs_you": "Your turn in the browser",
    "working": "Working in the browser",
    "you": "You're in control",
    "needs_unlock": "Not available in this window",
    "escalating": "Please wait",
    "closed": "Session ended",
}
FIXED_STEP_MODES = ("you", "needs_unlock")      # the agent's card_step.txt never overrides these
NO_FRAME_MODES = ("you", "escalating", "waiting")

# /status phase (new stack) -> phase published in state.json (the vocabulary the shipped apps decode)
LEGACY_PHASE = {
    "working": "working",
    "you": "needs_you",
    "needs_unlock": "needs_you",
    "needs_you": "needs_you",
    "waiting": "waiting",
    "escalating": "needs_you",
}

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # loopback only: ignore any proxy env


# ---------------------------------------------------------------- helpers

def clean_step(text):
    """Single line, no control characters, no URL query/fragment, at most 80 chars."""
    s = str(text)
    for ch in ("\r\n", "\n", "\r", "\t"):
        s = s.replace(ch, " ")
    s = URLQ_RE.sub(r"\1", s)
    s = CTRL_RE.sub("", s)
    return s.strip()[:STEP_MAX].strip()


def clean_title(text):
    s = CTRL_RE.sub(" ", str(text)).strip()
    return s[:TITLE_MAX].strip()


def clean_site(host):
    if not isinstance(host, str):
        return None
    h = host.strip().lower().rstrip(".")
    if h.startswith("www."):
        h = h[4:]
    return h if h and SITE_RE.match(h) else None


def clean_site_key(v):
    """A site key such as `example`: only [a-z]{1,24}, else None (dots, uppercase, too long, non-strings, newlines)."""
    if isinstance(v, str) and SITE_KEY_RE.fullmatch(v):
        return v
    return None


def clean_tier(v):
    return v if isinstance(v, str) and v in TIERS else None


def _live(st):
    """Is a browser window up (not the locked/waiting stack)? New stacks say so with tier, old ones with state=unlocked."""
    tier = st.get("tier")
    if tier is None:
        return st.get("state") == "unlocked"
    return tier in TIERS


def phase_of(st):
    """/status dict -> (legacy_phase, mode). Pure.

    New stack: st["phase"] in LEGACY_PHASE decides (mode is that phase, legacy_phase the old-vocabulary equivalent).
    Old stack (no or unknown phase): the three-way rule, mode == legacy_phase."""
    p = st.get("phase")
    if isinstance(p, str) and p in LEGACY_PHASE:
        return LEGACY_PHASE[p], p
    live = _live(st)
    agent_open = live and st.get("agent") == "open"
    ph = "working" if agent_open else ("needs_you" if live else "waiting")
    return ph, ph


def frame_allowed(st, mode):
    """Privacy invariant: a picture may be published only while the agent is open AND in control."""
    if st.get("agent") != "open":
        return False
    if "control" in st and st["control"] != "agent":     # a missing key = old stack = agent; anything else is not
        return False
    if not _live(st):
        return False
    return mode not in NO_FRAME_MODES


def iso_utc(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def atomic_write(path, data):
    """Write temp file in the same folder, then os.replace: a reader sees the old or the new file, never half of one."""
    d = os.path.dirname(path)
    tmp = os.path.join(d, ".tmp-%s-%s" % (os.path.basename(path), secrets.token_hex(4)))
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    try:
        for i in range(12):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:      # Windows: a reader has the destination open right now
                time.sleep(0.02 * (i + 1))
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def remove_file(path):
    for i in range(12):
        try:
            os.remove(path)
            return True
        except FileNotFoundError:
            return True
        except PermissionError:
            time.sleep(0.02 * (i + 1))
        except OSError:
            break
    return not os.path.exists(path)


def encode_state(state):
    return json.dumps(state, ensure_ascii=True, separators=(",", ":")).encode("ascii")


def read_step(outdir):
    """The agent's card_step.txt, sanitised; None when absent or empty."""
    try:
        with open(os.path.join(outdir, "card_step.txt"), "rb") as f:
            raw = f.read(4096)
    except OSError:
        return None
    s = clean_step(raw.decode("utf-8-sig", errors="replace"))
    return s or None


def cleanup_old(static_root, now=None, max_age=MAX_AGE_SEC, keep=None):
    """Delete bc-<32 hex> folders older than max_age. Only exact-name real directories; links are never touched or followed."""
    now = time.time() if now is None else now
    removed = []
    try:
        entries = list(os.scandir(static_root))
    except OSError:
        return removed
    for e in entries:
        try:
            if not NAME_RE.match(e.name) or e.name == keep:
                continue
            if e.is_symlink() or not e.is_dir(follow_symlinks=False):
                continue
            if hasattr(e, "is_junction") and e.is_junction():
                continue
            newest = e.stat(follow_symlinks=False).st_mtime
            sj = os.path.join(e.path, "state.json")
            try:
                if not os.path.islink(sj):
                    newest = max(newest, os.stat(sj).st_mtime)
            except OSError:
                pass
            if now - newest <= max_age:
                continue
            shutil.rmtree(e.path)
            removed.append(e.name)
        except OSError:
            continue
    return removed


# ---------------------------------------------------------------- the feeder

class Feeder:
    def __init__(self, outdir, folder, port=DEFAULT_PORT, grace=10.0, clock=time.monotonic):
        self.outdir = outdir
        self.folder = folder
        self.port = port
        self.grace = grace
        self.clock = clock
        self.t0 = clock()
        self.state_path = os.path.join(folder, "state.json")
        self.frame_path = os.path.join(folder, "frame.jpg")
        self.phase = "waiting"
        self.mode = "waiting"
        self.tier = None
        self.site_key = None
        self.paired = False
        self.saved = False
        self.site = None
        self.step = None
        self.frame_on = False
        self.seen = False        # has the stack answered at least once
        self.misses = 0
        self.stale = 0
        self.closed = False
        self._last_updated = None

    # --- talking to the stack (token read per call, never kept in a message or file)
    def _url(self, route):
        with open(os.path.join(self.outdir, "agent.token"), encoding="utf-8") as f:
            token = f.read().strip()
        if not TOKEN_RE.match(token):
            raise ValueError("agent.token unusable")
        return "http://127.0.0.1:%d/%s/%s" % (self.port, token, route)

    def fetch_status(self):
        try:
            with _OPENER.open(self._url("status"), timeout=5) as r:
                if r.status != 200:
                    return None
                d = json.loads(r.read(65536))
        except urllib.error.HTTPError as e:
            e.close()
            return None
        except Exception:
            return None
        return d if isinstance(d, dict) else None

    def fetch_snap(self):
        try:
            with _OPENER.open(self._url("snap"), timeout=12) as r:
                if r.status != 200:
                    return None
                b = r.read(MAX_FRAME + 1)
        except urllib.error.HTTPError as e:     # 403 {"error":"locked"} etc.
            e.close()
            return None
        except Exception:
            return None
        if len(b) > MAX_FRAME or len(b) < 100 or b[:3] != b"\xff\xd8\xff" or b[-2:] != b"\xff\xd9":
            return None
        return b

    # --- publishing
    def _now_str(self):
        t = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
        if self._last_updated is not None and t <= self._last_updated:
            t = self._last_updated + datetime.timedelta(seconds=1)   # `updated` must differ on every publish
        self._last_updated = t
        return iso_utc(t)

    def publish(self):
        if self.phase == "closed" or self.mode in FIXED_STEP_MODES or self.step_override is None:
            step = DEFAULT_STEP.get(self.mode) or DEFAULT_STEP[self.phase]
        else:
            step = self.step_override
        state = {"v": 1, "phase": self.phase, "saved": bool(self.saved), "step": step, "site": self.site,
                 "updated": self._now_str(), "frame": bool(self.frame_on),
                 "mode": self.mode, "tier": self.tier, "paired": bool(self.paired)}
        if self.mode == "needs_unlock" and self.site_key is not None:
            state["site_key"] = self.site_key
        atomic_write(self.state_path, encode_state(state))

    step_override = None

    def drop_frame(self):
        remove_file(self.frame_path)
        self.frame_on = False
        self.stale = 0

    def tick(self):
        """One poll+publish. Returns False once the session is finished (closed published)."""
        if self.closed:
            return False
        self.step_override = read_step(self.outdir)
        st = self.fetch_status()
        if st is None:
            self.drop_frame()    # cannot prove the agent routes are open -> no picture
            if self.seen or self.clock() - self.t0 >= self.grace:
                self.misses += 1
            if self.misses >= MISS_LIMIT:
                self.close()
                return False
            self.publish()
            return True
        self.seen = True
        self.misses = 0
        try:
            if "vaultSaved" in st:   # new stack: only a real vault save counts (a guest Hand back also bumps doneCount)
                if st.get("vaultSaved") is True:
                    self.saved = True
            elif int(st.get("doneCount") or 0) >= 1:
                self.saved = True
        except (TypeError, ValueError):
            pass
        self.site = clean_site(st.get("host"))
        self.phase, self.mode = phase_of(st)
        self.tier = clean_tier(st.get("tier"))
        self.paired = st.get("paired") is True
        self.site_key = clean_site_key(st.get("needsUnlock")) if self.mode == "needs_unlock" else None
        if frame_allowed(st, self.mode):
            data = self.fetch_snap()
            if data is not None:
                try:
                    atomic_write(self.frame_path, data)
                    self.frame_on = True
                    self.stale = 0
                except OSError:
                    data = None
            if data is None:
                self.stale += 1
                if not self.frame_on or self.stale > STALE_TICKS:
                    self.drop_frame()
        else:
            self.drop_frame()
        self.publish()
        return True

    def close(self):
        """Publish `closed`, delete the frame. Idempotent."""
        if self.closed:
            return
        self.closed = True
        self.step_override = None
        self.drop_frame()
        self.phase = "closed"
        self.mode = "closed"
        self.site_key = None
        try:
            self.publish()
        except OSError:
            pass


# ---------------------------------------------------------------- host / block

def resolve_host(arg_host):
    cands = []
    if arg_host:
        cands.append(arg_host)
    elif os.environ.get("CARD_HOST"):
        cands.append(os.environ["CARD_HOST"])
    else:
        for exe in ("tailscale.exe", "tailscale"):
            try:
                p = subprocess.run([exe, "status", "--json"], capture_output=True, timeout=15, check=False)
                name = json.loads(p.stdout.decode("utf-8", errors="replace"))["Self"]["DNSName"]
                if isinstance(name, str) and name:
                    cands.append(name)
                    break
            except Exception:
                continue
    for c in cands:
        h = c.strip().rstrip(".").lower()
        if HOST_RE.match(h):
            return h
    return None


def read_pair_link(path, host, open_port):
    """Read the pair link file once; return the link, or None when unreadable or not EXACTLY
    https://<host>:<open_port>/?k=<36 lowercase hex>#agentry-(guest|browser). Nothing from the file is ever echoed."""
    try:
        with open(path, "rb") as f:
            raw = f.read(PAIR_FILE_MAX + 1)
        if len(raw) > PAIR_FILE_MAX:
            return None
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    link = text.strip()
    if not link.isascii() or not re.fullmatch(r"https://%s:%d/\?k=[0-9a-f]{36}#agentry-(guest|browser)" % (re.escape(host), open_port), link):
        return None
    return link


def keyless_open(link, host, open_port):
    """The same link without the key (`.../#agentry-guest`), safe for the top-level `open` field."""
    return "https://%s:%d/#%s" % (host, open_port, link.rsplit("#", 1)[1])


def card_base(host, name, card_port=443):
    """https://<host>[:<card_port>]/static/<name>: the port is left out when it is 443."""
    netloc = host if card_port == 443 else "%s:%d" % (host, card_port)
    return "https://%s/static/%s" % (netloc, name)


def build_block(title, host, name, open_port, open_url=None, card_port=443):
    base = card_base(host, name, card_port)
    body = {"v": 1, "title": title, "state": base + "/state.json", "frame": base + "/frame.jpg",
            "open": open_url or "https://%s:%d/#agentry-guest" % (host, open_port)}
    return json.dumps(body, ensure_ascii=True, separators=(",", ":"))


# ---------------------------------------------------------------- commands

def cmd_run(a):
    title = clean_title(a.title)
    if not title:
        print("feeder: --title is empty", file=sys.stderr)
        return 2
    host = resolve_host(a.host)
    if not host:
        print("feeder: no host: pass --host, set CARD_HOST, or make `tailscale status --json` work", file=sys.stderr)
        return 2
    if not os.path.isdir(a.static_root):
        print("feeder: static root is not a directory: %s" % a.static_root, file=sys.stderr)
        return 2
    if not os.path.isdir(a.out):
        print("feeder: --out is not a directory: %s" % a.out, file=sys.stderr)
        return 2
    pair_link = None
    if a.pair_file is not None:
        pair_link = read_pair_link(a.pair_file, host, a.open_port)
        if pair_link is None:       # no detail on purpose: the file content must never reach a log
            print("feeder: --pair-file is unreadable or not https://<card host>:<port>/?k=<36 hex>#agentry-guest|browser", file=sys.stderr)
            return 2
    name = "bc-" + secrets.token_hex(16)
    folder = os.path.join(a.static_root, name)
    os.mkdir(folder)
    cleanup_old(a.static_root, keep=name)
    feeder = Feeder(a.out, folder, port=a.port, grace=a.grace)

    stop = threading.Event()

    def on_signal(signum, frame):
        stop.set()

    for sn in ("SIGINT", "SIGTERM", "SIGBREAK"):
        if hasattr(signal, sn):
            try:
                signal.signal(getattr(signal, sn), on_signal)
            except (ValueError, OSError):
                pass

    alive = feeder.tick()          # first state.json at once
    base = card_base(host, name, a.card_port)
    line = {"name": name, "dir": os.path.abspath(folder).replace("\\", "/"), "state": base + "/state.json",
            "frame": base + "/frame.jpg", "block": build_block(title, host, name, a.open_port, pair_link, a.card_port),
            "open": keyless_open(pair_link, host, a.open_port) if pair_link else "https://%s:%d/#agentry-guest" % (host, a.open_port)}
    print(json.dumps(line, ensure_ascii=True, separators=(",", ":")), flush=True)
    nxt = time.monotonic() + a.interval
    try:
        while alive and not stop.is_set():
            if stop.wait(max(0.0, nxt - time.monotonic())):
                break
            nxt = time.monotonic() + a.interval
            try:
                alive = feeder.tick()
            except OSError as e:
                print("feeder: tick failed: %s" % type(e).__name__, file=sys.stderr, flush=True)
    finally:
        feeder.close()
    return 0


def cmd_step(a):
    path = os.path.join(a.out, "card_step.txt")
    if a.clear:
        remove_file(path)
        return 0
    if a.text is None:
        print("feeder: step needs <text> or --clear", file=sys.stderr)
        return 2
    if not os.path.isdir(a.out):
        print("feeder: --out is not a directory: %s" % a.out, file=sys.stderr)
        return 2
    atomic_write(path, clean_step(a.text).encode("utf-8"))
    return 0


def cmd_stop(a):
    if not NAME_RE.match(a.name):
        print("feeder: --name must look like bc-<32 hex>", file=sys.stderr)
        return 2
    folder = os.path.join(a.static_root, a.name)
    if os.path.islink(folder) or not os.path.isdir(folder):
        print("feeder: no such folder", file=sys.stderr)
        return 1
    saved = False
    try:
        with open(os.path.join(folder, "state.json"), "rb") as f:
            saved = json.loads(f.read(4096)).get("saved") is True
    except Exception:
        pass
    remove_file(os.path.join(folder, "frame.jpg"))
    fd = Feeder(a.static_root, folder)    # outdir unused: only publish() is called
    fd.saved = saved
    fd.close()
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="feeder.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--out", required=True)
    r.add_argument("--title", required=True)
    r.add_argument("--port", type=int, default=DEFAULT_PORT)
    r.add_argument("--interval", type=float, default=2.0)
    r.add_argument("--host", default=None)
    r.add_argument("--static-root", required=True)
    r.add_argument("--open-port", type=int, default=8445)
    r.add_argument("--card-port", type=int, default=8446, help="https port the card files are published on (443 = left out of the URL)")
    r.add_argument("--pair-file", default=None, help="file holding the pair link; goes into the block's `open` (key printed only there)")
    r.add_argument("--grace", type=float, default=10.0, help="seconds at start during which an unreachable stack is not counted")
    s = sub.add_parser("step")
    s.add_argument("--out", required=True)
    s.add_argument("--clear", action="store_true")
    s.add_argument("text", nargs="?")
    p = sub.add_parser("stop")
    p.add_argument("--name", required=True)
    p.add_argument("--static-root", required=True)
    a = ap.parse_args(argv)
    return {"run": cmd_run, "step": cmd_step, "stop": cmd_stop}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
