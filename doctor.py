"""Check and set up the agentry-browser plugin. Standard library only; runs with any Python 3.9+.

    python3 doctor.py                 check everything, print the exact fix for each failure (exit 1 if anything fails)
    python3 doctor.py setup           install the browser runtime into the plugin's data dir, then check
    python3 doctor.py remove-data --yes   delete the plugin's data dir (runtime, browser, cards, logs)
    add --home <HERMES_HOME> to target another profile (default: $HERMES_HOME, else ~/.hermes)

`setup` is the only step that downloads anything. It runs `npm ci` with the plugin's pinned package-lock.json inside
<HERMES_HOME>/plugin-data/agentry-browser/runtime (never a global install) and downloads the Camoufox browser into
<HERMES_HOME>/plugin-data/agentry-browser/camoufox. Nothing is installed at import time or by the agent.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional

try:                                    # imported as part of the plugin
    from . import procs, settings as settings_mod
except ImportError:                     # run as a script
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import procs                        # type: ignore[no-redef]
    import settings as settings_mod     # type: ignore[no-redef]

NODE_MIN = (22, 13)   # camoufox-js needs the built-in node:sqlite (unflagged from 22.13); the native fallback is never built
PLUGIN_DIR = Path(__file__).resolve().parent
SHIPPED = PLUGIN_DIR / "browser"


def _check(name: str, ok: bool, detail: str = "", fix: str = "") -> Dict[str, object]:
    return {"check": name, "ok": ok, "detail": detail, "fix": "" if ok else fix}


def _run(cmd: List[str], env: Optional[dict] = None, cwd: Optional[Path] = None, timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False, env=env, cwd=str(cwd) if cwd else None)


def _node_version(node: str) -> Optional[tuple]:
    try:
        m = re.match(r"v(\d+)\.(\d+)", _run([node, "--version"]).stdout.strip())
        return (int(m.group(1)), int(m.group(2))) if m else None
    except (OSError, subprocess.SubprocessError):
        return None


def _pinned() -> Dict[str, str]:
    return json.loads((SHIPPED / "package.json").read_text(encoding="utf-8"))["dependencies"]


def _installed_version(runtime: Path, pkg: str) -> str:
    try:
        return json.loads((runtime / "node_modules" / pkg / "package.json").read_text(encoding="utf-8")).get("version", "")
    except (OSError, ValueError):
        return ""


def _setup_cmd(home: Path) -> str:
    extra = f' --home "{home}"' if home != settings_mod.hermes_home() else ""
    call = "& " if os.name == "nt" else ""          # PowerShell needs `&` before a quoted program path
    return f'{call}"{sys.executable}" "{PLUGIN_DIR / "doctor.py"}" setup{extra}'


def run_checks(settings=None, home: Optional[Path] = None) -> List[Dict[str, object]]:
    home = home or settings_mod.hermes_home()
    s = settings or settings_mod.load()
    p = settings_mod.paths(home)
    out: List[Dict[str, object]] = []
    setup = _setup_cmd(home)

    node = shutil.which(s.node_bin)
    ver = _node_version(node) if node else None
    out.append(_check("node", bool(ver and ver >= NODE_MIN), f"{node} v{ver[0]}.{ver[1]}" if ver else "not found",
                      "Install Node.js 22.13 or newer (22 LTS) (https://nodejs.org/ or your package manager), make sure `node` is on PATH "
                      "for the Hermes process, or set agentry_browser.node_bin to its full path."))
    npm = shutil.which("npm")
    out.append(_check("npm", bool(npm), npm or "not found", "npm ships with Node.js; reinstall Node.js 22+ so that `npm` is on PATH."))

    runtime = p["runtime"]
    pinned = _pinned()
    have = {k: _installed_version(runtime, k) for k in pinned}
    lock_ok = (runtime / "package-lock.json").is_file() and (runtime / "package-lock.json").read_bytes() == (SHIPPED / "package-lock.json").read_bytes()
    deps_ok = all(have[k] == v for k, v in pinned.items()) and lock_ok
    out.append(_check("npm dependencies", deps_ok, ", ".join(f"{k} {have[k] or 'missing'}" for k in pinned) + f" in {runtime}",
                      f"Run: {setup}"))

    cam_ok, cam_detail = False, "runtime missing"
    if node and deps_ok:
        try:
            r = _run([node, str(runtime / "node_modules" / "camoufox-js" / "dist" / "__main__.js"), "version"],
                     env={**os.environ, "CAMOUFOX_INSTALL_DIR": str(p["camoufox"])}, timeout=60)
            m = re.search(r"Camoufox:\s*(\S.*)", r.stdout)
            cam_detail = (m.group(1).split()[0] if m else (r.stdout + r.stderr).strip()[:120]) + f" in {p['camoufox']}"
            cam_ok = bool(m) and m.group(1).startswith("v")
        except (OSError, subprocess.SubprocessError) as e:
            cam_detail = type(e).__name__
    out.append(_check("Camoufox browser", cam_ok, cam_detail, f"Run: {setup}"))

    if s.tailscale:
        ts = shutil.which(s.tailscale_bin)
        st: dict = {}
        if ts:
            try:
                st = json.loads(_run([ts, "status", "--json"], timeout=15).stdout or "{}")
            except (OSError, ValueError, subprocess.SubprocessError):
                st = {}
        state = st.get("BackendState", "")
        name = str((st.get("Self") or {}).get("DNSName") or "").rstrip(".")
        out.append(_check("tailscale", bool(ts) and state == "Running", f"{ts or 'not found'}; state {state or 'unknown'}",
                          "Install Tailscale (https://tailscale.com/download) on this machine and run `tailscale up`; on macOS with "
                          "the App Store app set agentry_browser.tailscale_bin to /Applications/Tailscale.app/Contents/MacOS/Tailscale."))
        if state == "Running":
            out.append(_check("tailscale MagicDNS name", bool(name), name or "none",
                              "Enable MagicDNS in the Tailscale admin console (DNS page)."))
            out.append(_check("tailscale HTTPS certificates", bool(st.get("CertDomains")), ", ".join(st.get("CertDomains") or []) or "off",
                              "Enable HTTPS Certificates in the Tailscale admin console (DNS page); `tailscale serve --https` needs them."))
            if platform.system() == "Linux" and hasattr(os, "geteuid") and os.geteuid() != 0:
                op = ""
                try:
                    op = (re.search(r'"OperatorUser":\s*"([^"]*)"', _run([ts, "debug", "prefs"], timeout=15).stdout) or [None, ""])[1]
                except (OSError, subprocess.SubprocessError):
                    pass
                user = os.environ.get("USER", "")
                out.append(_check("tailscale serve permission", bool(op) and op == user, f"operator {op or 'not set'}",
                                  f"Run once: sudo tailscale set --operator={user or '$USER'}  (lets this user run `tailscale serve`)."))
    else:
        out.append(_check("tailscale", True, "publishing disabled (agentry_browser.tailscale: false): links work on this machine only"))

    cur = p["current"]
    ours = cur.is_file()
    for label, port in (("browser", s.ports.browser), ("controller", s.ports.controller), ("card files", s.ports.cards)):
        busy = procs.port_in_use(port)
        out.append(_check(f"port {port} ({label})", not busy or ours, "free" if not busy else ("in use (a window of this plugin may be open)" if ours else "in use"),
                          f"Another program listens on 127.0.0.1:{port}. Stop it or set agentry_browser.ports.{'cards' if label == 'card files' else label} "
                          "in the Hermes config."))
    out.append(_check("config", True, f"mirror_lookups={s.mirror_lookups}, idle_minutes={s.idle_minutes:g}, "
                      f"publish ports {s.ports.publish_controller}/{s.ports.publish_cards}, extra sensitive hosts {len(s.sensitive_hosts)}"))
    return out


def setup(home: Path, settings) -> int:
    p = settings_mod.paths(home)
    node = shutil.which(settings.node_bin)
    npm = shutil.which("npm")
    ver = _node_version(node) if node else None
    if not (ver and ver >= NODE_MIN) or not npm:
        print("setup needs Node.js 22.13+ with npm on PATH. Install it first (https://nodejs.org/), then run setup again.")
        return 1
    runtime = p["runtime"]
    runtime.mkdir(parents=True, exist_ok=True)
    for name in ("package.json", "package-lock.json"):
        shutil.copyfile(SHIPPED / name, runtime / name)
    print(f"installing pinned npm dependencies into {runtime} (npm ci) ...", flush=True)
    # --ignore-scripts: no package runs code at install time. The only package with an install script is better-sqlite3 (a native
    # fallback camoufox-js never loads on Node 22.13+, where it uses the built-in node:sqlite).
    r = subprocess.run([npm, "ci", "--omit=dev", "--ignore-scripts", "--no-audit", "--no-fund"], cwd=str(runtime), check=False)
    if r.returncode != 0:
        print("npm ci failed (see above); check the network and run setup again.")
        return 1
    print(f"downloading the Camoufox browser into {p['camoufox']} ...", flush=True)
    r = subprocess.run([node, str(runtime / "node_modules" / "camoufox-js" / "dist" / "__main__.js"), "fetch"],
                       env={**os.environ, "CAMOUFOX_INSTALL_DIR": str(p["camoufox"])}, check=False)
    if r.returncode != 0:
        print("the Camoufox download failed (see above); check the network and run setup again.")
        return 1
    return 0


def print_checks(checks: List[Dict[str, object]]) -> bool:
    ok_all = True
    for c in checks:
        ok_all &= bool(c["ok"])
        print(f"[{'ok' if c['ok'] else 'FAIL'}] {c['check']}: {c['detail']}")
        if not c["ok"]:
            print(f"       fix: {c['fix']}")
    print("all checks passed" if ok_all else "some checks failed: apply the fixes above, then run doctor again")
    return ok_all


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="doctor.py", description="Check or set up the agentry-browser Hermes plugin.")
    ap.add_argument("command", nargs="?", default="check", choices=["check", "setup", "remove-data"])
    ap.add_argument("--home", help="HERMES_HOME of the profile (default: $HERMES_HOME, else ~/.hermes)")
    ap.add_argument("--yes", action="store_true", help="confirm remove-data")
    a = ap.parse_args(argv)
    home = Path(a.home).expanduser() if a.home else settings_mod.hermes_home()
    s = settings_mod.load(home)
    if a.command == "remove-data":
        root = settings_mod.data_dir(home)
        if not a.yes:
            print(f"this deletes {root}; run again with --yes to confirm")
            return 1
        if root.is_dir() and not root.is_symlink():
            shutil.rmtree(root)
        print(f"removed {root}")
        return 0
    if a.command == "setup" and setup(home, s) != 0:
        return 1
    return 0 if print_checks(run_checks(s, home)) else 1


if __name__ == "__main__":
    sys.exit(main())
