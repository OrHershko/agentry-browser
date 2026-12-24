"""agentry-browser: an in-chat live browser card for the Agentry iOS app.

Registers the `agentry_browser` tool (open / navigate / text / close / status / doctor) and three hooks for the opt-in rule
`agentry_browser.mirror_lookups: true` (every web lookup in a chat session is shown in the window first; see gate.py).
With the rule off (the default) the hooks return at once and change nothing.
Nothing is downloaded or started at import or registration: the browser starts only when the tool or the rule opens a window,
and only after the user ran the plugin's setup (doctor.py setup).
"""
from __future__ import annotations

from .doctor import run_checks
from .gate import Gate
from .settings import load
from .tool import DESCRIPTION, SCHEMA, TOOLSET, BrowserTool
from .window_manager import WindowManager


def register(ctx) -> None:
    window = WindowManager(load)
    gate = Gate(window, load)
    tool = BrowserTool(window, gate, lambda: run_checks())
    ctx.register_tool(name="agentry_browser", toolset=TOOLSET, schema=SCHEMA, handler=tool.handle, description=DESCRIPTION, emoji="🧭")
    ctx.register_hook("pre_llm_call", gate.remember)
    ctx.register_hook("pre_tool_call", gate.before_tool)
    ctx.register_hook("transform_llm_output", gate.ensure_link)
