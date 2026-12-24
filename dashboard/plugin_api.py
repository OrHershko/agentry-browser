"""Mounted by Hermes under its existing dashboard authentication boundary.

Reports the live browser window the Agentry app pins at the top of the chat:

    GET /api/plugins/agentry-browser/current
        {"open": false}
        {"open": true, "card": {"v": 1, "title": "…", "state": "https://HOST/…/state.json",
                                 "frame": "…/frame.jpg", "open": "https://HOST:8445/…"}}

``card`` is exactly the JSON body of the ```browser block the assistant writes. ``open`` is true only while the
window is live.

The window is opened by a different process (the plugin's own Hermes process), so this route reads the window/card
state from files under the plugin data dir and never calls into that process. A stale or dead window is reported as
closed. There is no unauthenticated surface: this router is mounted inside Hermes' existing dashboard auth boundary.
"""
from __future__ import annotations

import importlib.util
import json
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import APIRouter

# Dashboard APIs are loaded by filename, outside the CLI plugin's namespace (same shape as hermes-ios-push).
_SPEC = importlib.util.spec_from_file_location("agentry_browser_settings", Path(__file__).resolve().parent.parent / "settings.py")
_settings = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _settings
_SPEC.loader.exec_module(_settings)

router = APIRouter()

# The feeder republishes state.json every 2 s while the window is alive; older than this is a dead feeder.
_STALE_AFTER_SECONDS = 60
_FOLDER_RE = re.compile(r"/static/(bc-[0-9a-f]{32})/state\.json$")


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _is_live(state_path: Path, now: Optional[float] = None) -> bool:
    """True while the card folder's state.json exists, is not `closed`, and was refreshed recently."""
    now = time.time() if now is None else now
    try:
        state = _read_json(state_path)
        mtime = state_path.stat().st_mtime
    except OSError:
        return False
    if not isinstance(state, dict) or state.get("phase") == "closed":
        return False
    return now - mtime <= _STALE_AFTER_SECONDS


def _live_card(paths: Optional[Dict[str, Path]] = None) -> Optional[dict]:
    """The open window's card block, or None when no window is live.

    `paths` is the result of ``settings.paths()``; None reads the real plugin data dir. Kept a plain function so
    tests can point it at a temp dir. Fail closed: any unreadable or unexpected file means no window.
    """
    p = paths if paths is not None else _settings.paths()
    current = _read_json(p["current"])
    if not (isinstance(current, dict) and isinstance(current.get("token"), str) and current.get("token")
            and isinstance(current.get("out"), str) and current.get("out")):
        return None
    block = _read_json(Path(current["out"]) / "block.json")
    if not isinstance(block, dict):
        return None
    state_url = block.get("state")
    if not isinstance(state_url, str):
        return None
    match = _FOLDER_RE.search(state_url)
    if not match:
        return None
    if not _is_live(p["cards"] / match.group(1) / "state.json"):
        return None
    return block


@router.get("/current")
def current() -> Dict[str, Any]:
    card = _live_card()
    if card is None:
        return {"open": False}
    return {"open": True, "card": card}
