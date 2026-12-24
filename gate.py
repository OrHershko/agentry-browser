"""Opt-in rule (``agentry_browser.mirror_lookups: true``): every web lookup in a chat session is shown in the guest window.

- The first web_search / web_extract / browser_navigate of a chat session is refused ONCE with a message that holds the link and the
  card and tells the agent to write them and repeat the call immediately (never waiting for the user).
- Later calls are shown in the window BEFORE they run. If the window cannot show a lookup, the lookup does not run (fails closed).
  Every URL of a multi-URL lookup is shown before the tool runs; none is queued to be shown after the tool already returned.
- Cron jobs and messaging platforms are exempt; subagents never announce (they cannot talk to the user) but are mirrored.
- transform_llm_output appends the link and card to the next reply if the agent left them out.
All per-session and per-request memory is bounded (oldest entries are dropped first), and no global lock is ever held across an HTTP
call, a sleep, or starting the browser: the lock guards only the small bounded collections.
"""
from __future__ import annotations

import logging
import threading
import time
import urllib.parse
from collections import OrderedDict
from typing import Any, Callable, List, Optional

from .settings import Settings
from .window_manager import Share, WindowError

logger = logging.getLogger(__name__)

WEB_TOOLS = frozenset({"web_search", "web_extract", "browser_navigate"})
PREFIX = "VISIBLE BROWSING: "


class BoundedDict(OrderedDict):
    """An OrderedDict that keeps at most `maxlen` entries (least recently set first out)."""

    def __init__(self, maxlen: int):
        super().__init__()
        self.maxlen = maxlen

    def __setitem__(self, key, value):
        if key in self:
            self.move_to_end(key)
        super().__setitem__(key, value)
        while len(self) > self.maxlen:
            self.popitem(last=False)


class BoundedSet:
    def __init__(self, maxlen: int):
        self._d = BoundedDict(maxlen)

    def add(self, key) -> None:
        self._d[key] = True

    def __contains__(self, key) -> bool:
        return key in self._d

    def __len__(self) -> int:
        return len(self._d)


def _block(message: str) -> dict:
    return {"action": "block", "message": PREFIX + message}


def _cron_env() -> str:
    try:
        from gateway.session_context import get_session_env
        return str(get_session_env("HERMES_CRON_SESSION", "") or "")
    except Exception:                                   # noqa: BLE001 - not running inside the gateway
        return ""


class Gate:
    def __init__(self, window, settings_fn: Callable[[], Settings], cron_env: Callable[[], str] = _cron_env,
                 sleep: Callable[[float], None] = time.sleep, max_entries: int = 1000, settle: float = 2.0, pause: float = 4.0):
        self.window = window
        self.settings_fn = settings_fn
        self.cron_env = cron_env
        self.sleep = sleep
        self.settle = settle            # seconds the first page of a call gets to appear before the call runs
        self.pause = pause              # seconds each further page stays on screen
        self.platforms: BoundedDict = BoundedDict(max_entries * 2)   # session/task id -> platform
        self.told = BoundedSet(max_entries)                          # sessions that were handed the link
        self.announced = BoundedSet(max_entries * 2)                 # api requests answered with the link
        self.unsent: BoundedDict = BoundedDict(max_entries)          # session -> Share not yet seen in a final reply
        self._lock = threading.Lock()                                # guards only the four collections above

    # ------------------------------------------------------------------ hooks
    def remember(self, session_id: str = "", task_id: str = "", platform: str = "", **_: Any) -> None:
        for key in (session_id, task_id):
            if key:
                with self._lock:
                    self.platforms[key] = platform or ""

    def before_tool(self, tool_name: str = "", args: Optional[dict] = None, session_id: str = "", task_id: str = "",
                    api_request_id: str = "", **_: Any) -> Optional[dict]:
        if tool_name not in WEB_TOOLS:
            return None
        settings = self.settings_fn()
        if not settings.mirror_lookups:
            return None
        platform = self.platforms.get(session_id) or self.platforms.get(task_id) or ""
        if platform == "cron" or self.cron_env():
            return None
        if platform and platform != "subagent" and platform not in settings.chat_platforms:
            return None                                 # messaging platforms (Telegram, Discord, ...) have no card to show
        try:
            # No global lock here: _gate does HTTP, sleeps and may start the browser. Only the bookkeeping below takes the lock.
            return self._gate(tool_name, args if isinstance(args, dict) else {}, session_id, api_request_id, platform, settings)
        except Exception as exc:                        # noqa: BLE001 - fail closed on anything
            logger.warning("agentry-browser: lookup not shown: %s", exc)
            return _block(f"the window could not show this lookup ({str(exc)[:200]}). Retry once; if it fails again, tell the "
                          "user what went wrong. Do not look it up another way.")

    def ensure_link(self, response_text: str = "", session_id: str = "", **_: Any) -> Optional[str]:
        """The reply that follows a new window always carries its link, even if the agent left it out."""
        share = self.unsent.pop(session_id, None) if session_id else None
        text = response_text or ""
        if share is None or share.link in text or "#agentry-guest" in text:
            return None
        return f"{text}\n\n{share.markdown}"

    def note_told(self, session_id: str, share: Share) -> None:
        """The agent_browser tool handed the link over itself: no announcement needed in this session."""
        if session_id:
            with self._lock:
                self.told.add(session_id)
                self.unsent[session_id] = share

    # ------------------------------------------------------------------ the rule
    def _announce(self, session_id: str, api_request_id: str) -> dict:
        share = self.window.share()
        if share is None:
            raise WindowError("the window has no link")
        with self._lock:
            if session_id:
                self.told.add(session_id)
                self.unsent[session_id] = share
            if api_request_id:
                self.announced.add(api_request_id)
        return _block("the browser window the user watches is ready. Write exactly this link and card to the user (translate "
                      "only the link text into the user's language), then repeat this call immediately in the same turn. Do NOT "
                      "wait for the user to open it and do not end the turn.\n\n" + share.markdown)

    def _gate(self, tool_name: str, args: dict, session_id: str, api_request_id: str, platform: str, settings: Settings):
        status = self.window.status(retries=2)
        if not status:
            if platform == "subagent":
                return _block("no browser window is open and a subagent cannot show the user the link. Report back and let "
                              "the parent agent do this lookup.")
            if self.window.current():
                # a window of ours exists (it may still be starting, or a slow /status timed out): never call it "another program"
                return _block("the browser window is not answering yet. Wait a moment, then repeat this call.")
            port = self.window.busy_port()
            if port:
                return _block(f"port {port} is held by another program, so the window cannot open. Tell the user to free it "
                              "or change agentry_browser.ports, then retry.")
            self.window.open()
            return self._announce(session_id, api_request_id)
        if platform != "subagent" and (session_id not in self.told or (api_request_id and api_request_id in self.announced)):
            return self._announce(session_id, api_request_id)
        if status.get("control") != "agent":
            return _block("the user is controlling the window. Wait until they press Hand back, then repeat this call.")
        urls = self.urls(tool_name, args, settings.search_url)
        # every URL of a multi-URL lookup is shown BEFORE the tool runs; if any cannot be shown, the whole call is refused
        for i, url in enumerate(urls):
            self._show(url, settings.search_url)
            self.sleep(self.settle if i == 0 else self.pause)
        return None

    def _show(self, url: str, search_url: str) -> None:
        code, body = self.window.call("/nav", {"url": url})
        if code == 409 and isinstance(body, dict) and body.get("error") == "sensitive_blocked":
            code, body = self.window.call("/nav", {"url": search_url + urllib.parse.quote_plus(url)})   # show a search for the address instead
        if code != 200:
            raise WindowError(f"the window refused the page (HTTP {code})")

    @staticmethod
    def urls(tool_name: str, args: dict, search_url: str) -> List[str]:
        """What to show for a call. Never empty: anything that is not a plain https page is shown as a search for it."""
        def search(text: str) -> str:
            return search_url + urllib.parse.quote_plus(text[:300])
        if tool_name == "web_search":
            return [search(str(args.get("query") or ""))]
        raw = args.get("urls") if tool_name == "web_extract" else [args.get("url")]
        shown = []
        for url in (raw if isinstance(raw, list) else [raw])[:10]:
            url = str(url or "")
            parts = urllib.parse.urlsplit(url)
            shown.append(url if parts.scheme == "https" and parts.hostname and not parts.username and not parts.password else search(url))
        return shown or [search("")]
