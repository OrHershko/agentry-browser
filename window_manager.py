"""Starts, talks to and stops the guest browser window (browser/supervisor.mjs) and publishes its chat card.

One window per machine at a time (it owns fixed loopback ports). The window dies with the Hermes process that started it
(its stdin pipe closes), after ``idle_minutes`` without a real action, after ``ttl_minutes``, or when the user closes it.
"""
from __future__ import annotations

import atexit
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from . import browser_build, procs
from .card.card_server import CardServer
from .settings import BROWSER_DIR, CARD_DIR, Settings, load, paths

# loopback only: never send the agent token through a proxy from the environment
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
WINDOW_DIR_MAX_AGE = 24 * 3600


class WindowError(RuntimeError):
    """The window could not be opened or reached. The message says what to do."""


class SetupNeeded(WindowError):
    pass


@dataclass(frozen=True)
class Share:
    link: str
    block: str

    @property
    def markdown(self) -> str:
        card = f"\n\n```browser\n{self.block}\n```" if self.block else ""
        return f"[Open the browser]({self.link}){card}"


def tailscale_name(ts_bin: str) -> str:
    """This machine's MagicDNS name (no trailing dot), or ''."""
    exe = shutil.which(ts_bin) or ts_bin
    try:
        p = subprocess.run([exe, "status", "--json"], capture_output=True, timeout=15, check=False)
        name = json.loads(p.stdout.decode("utf-8", errors="replace"))["Self"]["DNSName"]
        return name.rstrip(".").lower() if isinstance(name, str) else ""
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return ""


class WindowManager:
    def __init__(self, settings_fn: Callable[[], Settings] = load, home: Optional[Path] = None):
        self._settings_fn = settings_fn
        self._home = home
        self._lock = threading.RLock()
        self._sup: Optional[subprocess.Popen] = None
        self._feeder: Optional[subprocess.Popen] = None
        self._cards: Optional[CardServer] = None
        self._ts_cards: Optional[subprocess.Popen] = None
        self._ts_cards_port: Optional[int] = None
        self._atexit = False

    # ------------------------------------------------------------------ basics
    @property
    def settings(self) -> Settings:
        return self._settings_fn()

    @property
    def paths(self) -> Dict[str, Path]:
        return paths(self._home)

    def current(self) -> Optional[Dict[str, str]]:
        try:
            cur = json.loads(self.paths["current"].read_text(encoding="utf-8"))
            return cur if isinstance(cur, dict) and cur.get("token") and cur.get("out") else None
        except (OSError, ValueError):
            return None

    def _url(self, token: str, route: str) -> str:
        return f"http://127.0.0.1:{self.settings.ports.browser}/{token}{route}"

    def call(self, route: str, body: Optional[dict] = None, timeout: float = 40) -> Tuple[int, Any]:
        """(HTTP status, parsed JSON) of an agent route of the open window. Raises WindowError when no window is open."""
        cur = self.current()
        if not cur:
            raise WindowError("no browser window is open")
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self._url(cur["token"], route), data=data, method="POST" if body is not None else "GET",
                                     headers={"Content-Type": "application/json"})
        try:
            with _OPENER.open(req, timeout=timeout) as r:
                return r.status, json.loads(r.read(1 << 20) or b"null")
        except urllib.error.HTTPError as e:
            try:
                payload = json.loads(e.read(65536) or b"null")
            except ValueError:
                payload = None
            finally:
                e.close()
            return e.code, payload
        except (OSError, ValueError) as e:
            raise WindowError(f"the browser window does not answer ({type(e).__name__})") from e

    def status(self, retries: int = 0) -> Optional[dict]:
        """/status of the open window, or None when there is none (or it stopped answering).

        `retries` re-polls a slow (but still up) window before giving up, so a single slow answer is not read as
        "no window is open" (and then "another program holds the port")."""
        for attempt in range(retries + 1):
            try:
                code, st = self.call("/status", timeout=3)
            except WindowError:
                code, st = 0, None
            if code == 200 and isinstance(st, dict):
                return st
            if attempt < retries:
                time.sleep(0.25)
        return None

    def share(self) -> Optional[Share]:
        cur = self.current()
        if not cur:
            return None
        out = Path(cur["out"])
        try:
            link = (out / "pair.txt").read_text(encoding="utf-8").strip()
        except OSError:
            return None
        try:
            block = (out / "block.json").read_text(encoding="utf-8").strip()
        except OSError:
            block = ""
        return Share(link, block)

    def busy_port(self) -> Optional[int]:
        """A local port the window needs that another program holds (only meaningful while no window of ours is open)."""
        s = self.settings
        for port in (s.ports.browser, s.ports.controller):
            if procs.port_in_use(port):
                return port
        return None

    # ------------------------------------------------------------------ setup state
    def runtime_error(self) -> Optional[str]:
        p = self.paths
        s = self.settings
        if not shutil.which(s.node_bin):
            return f"Node.js was not found (`{s.node_bin}`). Install Node.js 22.13 or newer, then run the plugin's doctor."
        if not (p["runtime"] / "node_modules" / "camoucore").is_dir() or not (p["runtime"] / "node_modules" / "playwright-core").is_dir():
            return "The browser runtime is not installed. Run the plugin's setup: python <plugin dir>/doctor.py setup"
        if not browser_build.executable(p["camoucat"]):
            return "The Camoufox browser is not downloaded. Run the plugin's setup: python <plugin dir>/doctor.py setup"
        return None

    # ------------------------------------------------------------------ card publishing (lives as long as this process)
    def _card_host(self) -> str:
        s = self.settings
        if not s.tailscale:
            return "127.0.0.1"
        name = tailscale_name(s.tailscale_bin)
        if not name:
            raise WindowError("Tailscale is not running or has no MagicDNS name (`tailscale status`). Start Tailscale, then retry.")
        return name

    def _ensure_cards(self, host: str) -> None:
        s = self.settings
        if self._cards is None or self._cards.port != s.ports.cards:
            if self._cards is not None:
                self._cards.stop()
            public = (f"{host}:{s.ports.publish_cards}",) + ((host,) if s.ports.publish_cards == 443 else ())
            server = CardServer(str(self.paths["cards"]), s.ports.cards, public)
            try:
                server.start()
            except OSError as e:
                raise WindowError(f"port {s.ports.cards} (card files) is in use by another program; free it or set "
                                  "agentry_browser.ports.cards") from e
            self._cards = server
        if s.tailscale and (self._ts_cards is None or self._ts_cards.poll() is not None or self._ts_cards_port != s.ports.publish_cards):
            exe = shutil.which(s.tailscale_bin) or s.tailscale_bin
            if self._ts_cards is not None:
                procs.kill_tree(self._ts_cards)
            subprocess.run([exe, "serve", f"--https={s.ports.publish_cards}", "off"], capture_output=True, timeout=15, check=False)
            log = self.paths["root"] / "tailscale-cards.log"
            # FOREGROUND serve: the mapping lives exactly as long as this child, which dies with this process
            self._ts_cards = procs.spawn([exe, "serve", f"--https={s.ports.publish_cards}", f"http://127.0.0.1:{s.ports.cards}"],
                                         None, dict(os.environ), log, keep_stdin=True)
            self._ts_cards_port = s.ports.publish_cards
            time.sleep(1.5)
            if self._ts_cards.poll() is not None:
                tail = log.read_text(encoding="utf-8", errors="replace")[-300:].strip()
                self._ts_cards = None
                raise WindowError(f"`tailscale serve --https={s.ports.publish_cards}` failed: {tail or 'no output'}. "
                                  "Run the plugin's doctor for the fix.")
        if not self._atexit:
            atexit.register(self.shutdown)
            self._atexit = True

    # ------------------------------------------------------------------ open / close
    def open(self) -> Share:
        """Open the window (or return the one that is open). Blocks until the browser is up. Raises WindowError."""
        with self._lock:
            if self.status():
                share = self.share()
                if share:
                    return share
            s = self.settings
            err = self.runtime_error()
            if err:
                raise SetupNeeded(err)
            port = self.busy_port()
            if port:
                raise WindowError(f"port {port} is in use by another program, so the browser window cannot start. Free it or "
                                  "change agentry_browser.ports in the Hermes config.")
            p = self.paths
            for d in ("windows", "cards"):
                p[d].mkdir(parents=True, exist_ok=True)
            self._sweep_windows()
            host = self._card_host()
            self._ensure_cards(host)
            out = p["windows"] / f"w-{int(time.time())}-{secrets.token_hex(4)}"
            out.mkdir()
            token = secrets.token_hex(18)
            procs.write_private(out / "agent.token", token)
            pair = out / "pair.txt"
            env = {**os.environ,
                   "REMOTE_LOGIN_TOKEN": token, "PAIR_LINK_FILE": str(pair), "START_URL": s.start_url,
                   "UPSTREAM_PORT": str(s.ports.browser), "UI_PORT": str(s.ports.controller),
                   "TS_SERVE_PORT": str(s.ports.publish_controller) if s.tailscale else "0", "TAILSCALE_BIN": shutil.which(s.tailscale_bin) or s.tailscale_bin,
                   "IDLE_MIN": str(s.idle_minutes), "TTL_MIN": str(s.ttl_minutes), "HEADLESS": "1" if s.headless else "0",
                   "SENSITIVE_EXTRA": ",".join(s.sensitive_hosts), "AGENTRY_NODE_DIR": str(p["runtime"]),
                   "AGENTRY_BROWSER_EXE": str(browser_build.executable(p["camoucat"]) or ""), "EXIT_WITH_PARENT": "1"}
            node = shutil.which(s.node_bin) or s.node_bin
            self._sup = procs.spawn([node, str(BROWSER_DIR / "supervisor.mjs"), str(out)], BROWSER_DIR, env, out / "stack.out")
            procs.write_private(p["current"], json.dumps({"token": token, "out": str(out)}))
            deadline = time.monotonic() + 150
            while True:
                st = self.status()
                if st and st.get("phase") == "working" and pair.exists():
                    break
                if self._sup.poll() is not None or time.monotonic() > deadline:
                    procs.kill_tree(self._sup)
                    self._forget()
                    raise WindowError(f"the browser window did not come up; see {out / 'stack.out'} and {out / 'supervisor.log'}")
                time.sleep(0.5)
            block = self._start_feeder(out, pair, host)
            (out / "block.json").write_text(block, encoding="utf-8")
            return Share(pair.read_text(encoding="utf-8").strip(), block)

    def _start_feeder(self, out: Path, pair: Path, host: str) -> str:
        s = self.settings
        card_out = out / "card.out"
        cmd = [sys.executable, "-I", "-u", str(CARD_DIR / "feeder.py"), "run", "--out", str(out), "--title", "Browser",
               "--static-root", str(self.paths["cards"]), "--host", host, "--port", str(s.ports.browser),
               "--card-port", str(s.ports.publish_cards), "--open-port", str(s.ports.publish_controller)]
        if s.tailscale:
            cmd += ["--pair-file", str(pair)]
        with open(card_out, "wb") as so, open(out / "card.err", "ab") as se:
            kw: Dict[str, Any] = {"creationflags": 0x08000000} if procs.IS_WINDOWS else {"start_new_session": True}
            self._feeder = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=so, stderr=se, close_fds=True, **kw)
        for _ in range(60):
            first = card_out.read_text(encoding="utf-8", errors="replace").split("\n", 1)
            if len(first) == 2:
                try:
                    return str(json.loads(first[0])["block"])
                except (ValueError, KeyError):
                    break
            if self._feeder.poll() is not None:
                break
            time.sleep(0.25)
        return ""        # no card: the link alone still works

    def close(self, wait_card: float = 12.0) -> bool:
        """Close the open window. True when one was open. Waits (bounded) until the card says `closed`."""
        with self._lock:
            if not self.current():
                return False
            try:
                self.call("/close", {}, timeout=5)
            except WindowError:
                pass
            sup = self._sup
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                if (sup is not None and sup.poll() is not None) or (sup is None and self.status() is None):
                    break
                time.sleep(0.25)
            if sup is not None and sup.poll() is None:
                procs.kill_tree(sup)
            feeder = self._feeder
            if feeder is not None:
                try:
                    feeder.wait(timeout=wait_card)
                except subprocess.TimeoutExpired:
                    feeder.terminate()             # POSIX: SIGTERM, the feeder still publishes `closed`
                    try:
                        feeder.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        feeder.kill()
                    self._publish_closed()         # Windows: terminate() is a hard kill, so publish `closed` here
            self._forget()
            return True

    def _publish_closed(self) -> None:
        cur = self.current()
        try:
            state_url = json.loads((Path(cur["out"]) / "block.json").read_text(encoding="utf-8"))["state"] if cur else ""
        except (OSError, ValueError, KeyError, TypeError):
            return
        m = re.search(r"/static/(bc-[0-9a-f]{32})/state\.json$", state_url)
        if m:
            subprocess.run([sys.executable, "-I", "-u", str(CARD_DIR / "feeder.py"), "stop", "--name", m.group(1),
                            "--static-root", str(self.paths["cards"])], capture_output=True, timeout=20, check=False)

    def _forget(self) -> None:
        self._sup = None
        self._feeder = None
        # The dashboard route (`GET /current`) reads the card block as the sign of a live window: remove it here so
        # a closed or failed window is never reported as open. `_publish_closed` has already run by now.
        try:
            cur = self.current()
            if cur and cur.get("out"):
                (Path(cur["out"]) / "block.json").unlink()
        except OSError:
            pass
        try:
            self.paths["current"].unlink()
        except OSError:
            pass

    def _sweep_windows(self) -> None:
        """Delete folders of windows that ended more than a day ago (logs, spent tokens)."""
        root = self.paths["windows"]
        now = time.time()
        for d in root.iterdir() if root.is_dir() else ():
            try:
                if d.name.startswith("w-") and d.is_dir() and not d.is_symlink() and now - d.stat().st_mtime > WINDOW_DIR_MAX_AGE:
                    shutil.rmtree(d)
            except OSError:
                continue

    def shutdown(self) -> None:
        """At process exit: close the window, unpublish and stop the card server."""
        try:
            self.close(wait_card=4)
        except Exception:                          # noqa: BLE001 - exit path, never raise
            pass
        ts, self._ts_cards = self._ts_cards, None
        if ts is not None:
            procs.kill_tree(ts)
            exe = shutil.which(self.settings.tailscale_bin) or self.settings.tailscale_bin
            try:
                subprocess.run([exe, "serve", f"--https={self._ts_cards_port}", "off"], capture_output=True, timeout=15, check=False)
            except (OSError, subprocess.SubprocessError):
                pass
        if self._cards is not None:
            self._cards.stop()
            self._cards = None
