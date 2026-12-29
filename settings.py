"""Settings and paths of the agentry-browser plugin.

Config lives in the Hermes profile's config.yaml under ``agentry_browser:`` (read with ``hermes_cli.config.load_config``), e.g.::

    agentry_browser:
      mirror_lookups: false        # true = every web lookup in a chat session is shown in the window first
      idle_minutes: 15
      sensitive_hosts: [intranet.example.com]
      ports: {browser: 9340, controller: 9341, cards: 9342, publish_controller: 8445, publish_cards: 8446}

Every value is validated; anything wrong falls back to the default (never to something more permissive).
All files live under ``<HERMES_HOME>/plugin-data/agentry-browser/``; nothing is written inside the plugin directory.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

PLUGIN_NAME = "agentry-browser"
SECTION = "agentry_browser"
PLUGIN_DIR = Path(__file__).resolve().parent
BROWSER_DIR = PLUGIN_DIR / "browser"
CARD_DIR = PLUGIN_DIR / "card"

HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")
DEFAULT_CHAT_PLATFORMS = ("tui", "cli", "desktop", "webui")


def hermes_home() -> Path:
    try:
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home())
    except Exception:
        env = os.environ.get("HERMES_HOME")
        if env:
            return Path(env)
        if PLUGIN_DIR.parent.name == "plugins":         # <home>/plugins/<this plugin>: doctor.py run from a plain shell
            return PLUGIN_DIR.parent.parent             # (on Windows the home is %LOCALAPPDATA%\\hermes, not ~/.hermes)
        return Path.home() / ".hermes"


def data_dir(home: Optional[Path] = None) -> Path:
    return (home or hermes_home()) / "plugin-data" / PLUGIN_NAME


@dataclass(frozen=True)
class Ports:
    browser: int = 9340
    controller: int = 9341
    cards: int = 9342
    publish_controller: int = 8445
    publish_cards: int = 8446


@dataclass(frozen=True)
class Settings:
    mirror_lookups: bool = False
    idle_minutes: float = 15
    ttl_minutes: float = 120
    sensitive_hosts: Tuple[str, ...] = ()
    ports: Ports = field(default_factory=Ports)
    tailscale: bool = True
    tailscale_bin: str = "tailscale"
    node_bin: str = "node"
    headless: bool = True
    start_url: str = "https://duckduckgo.com/"
    search_url: str = "https://duckduckgo.com/?q="
    chat_platforms: Tuple[str, ...] = DEFAULT_CHAT_PLATFORMS


def _port(v: Any, default: int) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 65535 else default


def _num(v: Any, default: float, lo: float, hi: float) -> float:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and lo <= v <= hi else default


def _https(v: Any, default: str) -> str:
    return v if isinstance(v, str) and re.match(r"^https://[a-z0-9.-]+\.[a-z]{2,}(/|$)", v, re.I) and len(v) <= 300 else default


def _bin(v: Any, default: str) -> str:
    return v.strip() if isinstance(v, str) and v.strip() and "\n" not in v and len(v) <= 400 else default


def parse(section: Any) -> Settings:
    s = section if isinstance(section, dict) else {}
    d = Settings()
    p = s.get("ports") if isinstance(s.get("ports"), dict) else {}
    dp = Ports()
    ports = Ports(**{k: _port(p.get(k), getattr(dp, k)) for k in dp.__dataclass_fields__})
    if len({ports.browser, ports.controller, ports.cards}) != 3:
        ports = dp                                     # local ports must differ; on a clash use the defaults
    raw_hosts = s.get("sensitive_hosts") if isinstance(s.get("sensitive_hosts"), list) else []
    hosts = tuple(h.strip().lower().rstrip(".") for h in raw_hosts if isinstance(h, str) and HOST_RE.match(h.strip().lower().rstrip(".")))
    plats = s.get("chat_platforms")
    chat = tuple(x for x in plats if isinstance(x, str) and x) if isinstance(plats, list) else d.chat_platforms
    return Settings(
        mirror_lookups=s.get("mirror_lookups") is True,
        idle_minutes=_num(s.get("idle_minutes"), d.idle_minutes, 1, 240),
        ttl_minutes=_num(s.get("ttl_minutes"), d.ttl_minutes, 5, 720),
        sensitive_hosts=hosts,
        ports=ports,
        tailscale=s.get("tailscale") is not False,
        tailscale_bin=_bin(s.get("tailscale_bin"), d.tailscale_bin),
        node_bin=_bin(s.get("node_bin"), d.node_bin),
        headless=s.get("headless") is not False,
        start_url=_https(s.get("start_url"), d.start_url),
        search_url=_https(s.get("search_url"), d.search_url),
        chat_platforms=chat,
    )


def _scalar(text: str) -> Any:
    t = text.strip()
    if len(t) > 1 and t[0] == t[-1] and t[0] in "'\"":
        return t[1:-1]
    if t.startswith("[") and t.endswith("]"):
        return [_scalar(x) for x in t[1:-1].split(",") if x.strip()]
    if t.startswith("{") and t.endswith("}"):
        return {k.strip(): _scalar(v) for k, sep, v in (x.partition(":") for x in t[1:-1].split(",")) if sep}
    if t.lower() in ("true", "false"):
        return t.lower() == "true"
    for kind in (int, float):
        try:
            return kind(t)
        except ValueError:
            pass
    return t


def _section_without_yaml(text: str) -> Dict[str, Any]:
    """Our section only, for a Python without PyYAML (the README's Windows one): scalars, lists and the `ports` map."""
    out: Dict[str, Any] = {}
    inside, indent, key = False, 0, ""
    for raw in text.splitlines():
        line = re.sub(r"(^|\s)#.*$", "", raw).rstrip()
        body = line.lstrip()
        if not body:
            continue
        depth = len(line) - len(body)
        if depth == 0:
            inside, indent = line == f"{SECTION}:", 0
            continue
        if not inside:
            continue
        indent = indent or depth
        if body.startswith("- "):
            if not isinstance(out.get(key), list):
                out[key] = []
            out[key].append(_scalar(body[2:]))
            continue
        name, sep, value = body.partition(":")
        if not sep:
            continue
        if depth == indent:
            key = name.strip()
            out[key] = _scalar(value) if value.strip() else {}
        elif isinstance(out.get(key), dict):
            out[key][name.strip()] = _scalar(value)
    return out


def load(home: Optional[Path] = None) -> Settings:
    """Inside Hermes: the active profile's config. Outside (doctor.py run by hand) or for another `home`: its config.yaml."""
    if home is None:
        try:
            from hermes_cli.config import load_config
            return parse((load_config() or {}).get(SECTION))
        except Exception:                               # noqa: BLE001 - not running inside Hermes
            pass
    try:
        text = ((home or hermes_home()) / "config.yaml").read_text(encoding="utf-8-sig")
        try:
            import yaml                                 # present wherever Hermes is installed; optional for doctor.py
        except ImportError:
            return parse(_section_without_yaml(text))
        cfg = yaml.safe_load(text) or {}
        return parse(cfg.get(SECTION) if isinstance(cfg, dict) else None)
    except Exception:                                   # noqa: BLE001 - no file, bad yaml: defaults
        return Settings()


def paths(home: Optional[Path] = None) -> Dict[str, Path]:
    root = data_dir(home)
    return {
        "root": root,
        "runtime": root / "runtime",          # package.json + package-lock.json + node_modules (npm ci)
        "camoucat": root / "camoucat",        # the browser binary, one folder per pinned version (browser_build.py)
        "windows": root / "windows",          # one folder per window: logs, agent.token, pair link
        "cards": root / "cards",              # bc-<32 hex>/state.json + frame.jpg, served by card_server.py
        "current": root / "current.json",     # the open window: {"token", "out"}
    }
