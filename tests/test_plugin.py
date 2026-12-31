"""Tool, settings, card server and manifest tests (no browser, no network)."""
import http.client
import json
import os
import re
import secrets
import sys
from pathlib import Path

import pytest

import agentry_browser
from agentry_browser import settings as S
from agentry_browser.card.card_server import CardServer
from agentry_browser.gate import Gate
from agentry_browser.tool import BrowserTool
from agentry_browser.window_manager import Share, WindowError

ROOT = Path(__file__).resolve().parent.parent
LINK = "https://box.example.ts.net:8445/?k=" + "b" * 36 + "#agentry-guest"


# ---------------------------------------------------------------- manifest == registration
def test_declared_tools_and_hooks_match_what_register_registers():
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")

    def listed(key):
        m = re.search(r"^%s:\n((?:  - .+\n)+)" % key, text, re.M)
        return [line.strip()[2:] for line in m.group(1).splitlines()] if m else []

    class Ctx:
        tools, hooks = [], []

        def register_tool(self, **kw):
            self.tools.append(kw["name"])

        def register_hook(self, name, fn):
            assert callable(fn)
            self.hooks.append(name)
    ctx = Ctx()
    agentry_browser.register(ctx)
    assert sorted(ctx.tools) == sorted(listed("provides_tools")) == ["agentry_browser"]
    assert sorted(ctx.hooks) == sorted(listed("provides_hooks"))
    assert re.search(r"^name: agentry-browser$", text, re.M)


# ---------------------------------------------------------------- settings
def test_settings_defaults_and_validation():
    d = S.parse(None)
    assert d.mirror_lookups is False and d.ports.publish_cards == 8446 and d.ports.publish_controller == 8445
    s = S.parse({"mirror_lookups": True, "idle_minutes": 5, "ports": {"cards": 9500, "browser": "x"},
                 "sensitive_hosts": ["Intranet.Example.com.", "https://bad/", "*.x.com", 3, "nodot"]})
    assert s.mirror_lookups is True and s.idle_minutes == 5 and s.ports.cards == 9500 and s.ports.browser == 9340
    assert s.sensitive_hosts == ("intranet.example.com",)
    assert S.parse({"mirror_lookups": "yes"}).mirror_lookups is False          # only a real true turns it on
    assert S.parse({"idle_minutes": 0}).idle_minutes == 15
    assert S.parse({"ports": {"browser": 9341}}).ports == S.Ports()             # a clash falls back to the defaults
    assert S.parse({"start_url": "http://example.com/"}).start_url == "https://duckduckgo.com/"
    assert S.parse({"tailscale": False}).tailscale is False


def test_data_lives_under_hermes_home(tmp_path):
    p = S.paths(tmp_path)
    assert all(str(v).startswith(str(tmp_path / "plugin-data" / "agentry-browser")) for v in p.values())


# ---------------------------------------------------------------- tool
class ToolWindow:
    def __init__(self):
        self.st = None
        self.settings = S.Settings()
        self.calls = []
        self.reply = (200, {"ok": 1, "url": "https://example.com/"})

    def status(self, retries=0):
        return self.st

    def current(self):
        return {"token": "x", "out": "/tmp/x"} if self.st else None

    def open(self):
        self.st = {"control": "agent", "phase": "working", "host": "duckduckgo.com"}
        return Share(LINK, '{"v":1}')

    def share(self):
        return Share(LINK, '{"v":1}')

    def close(self):
        was, self.st = bool(self.st), None
        return was

    def busy_port(self):
        return None

    def call(self, route, body=None, timeout=0):
        self.calls.append((route, body))
        if route == "/text":
            return 200, {"url": "https://example.com/", "title": "Example", "text": "Example Domain"}
        return self.reply


def tool():
    w = ToolWindow()
    g = Gate(w, lambda: S.Settings(mirror_lookups=True), cron_env=lambda: "", sleep=lambda s: None)
    return w, g, BrowserTool(w, g, lambda: [{"check": "x", "ok": True}])


def run(t, **args):
    return json.loads(t.handle(args, session_id="s1"))


def test_tool_open_returns_link_and_card_and_marks_the_session_told():
    w, g, t = tool()
    r = run(t, action="open")
    assert r["ok"] and r["link"] == LINK and "```browser" in r["card"] and LINK in r["card"]
    assert "s1" in g.told
    assert g.before_tool("web_search", {"query": "a"}, "s1", "", "r1") is None          # no second announcement


def test_tool_open_with_query_navigates_to_a_search():
    w, g, t = tool()
    r = run(t, action="open", query="hermes agent")
    assert r["page"]["ok"] and w.calls[-1] == ("/nav", {"url": S.Settings().search_url + "hermes+agent"})


def test_tool_navigate_text_close_status():
    w, g, t = tool()
    assert "error" in run(t, action="navigate", url="https://example.com/")                # no window yet
    run(t, action="open")
    assert run(t, action="navigate", url="https://example.com/")["ok"]
    assert "error" in run(t, action="navigate", url="http://example.com/")
    w.reply = (200, {"ok": 0, "error": "not loaded", "url": "https://duckduckgo.com/"})
    nl = run(t, action="navigate", url="https://unresolvable.example/")
    assert nl["ok"] is False and "did not load" in nl["error"]
    w.reply = (200, {"ok": 1, "url": "https://example.com/"})
    assert "error" in run(t, action="navigate")
    txt = run(t, action="text")
    assert txt["untrusted_page_text"] == "Example Domain" and txt["title"] == "Example"
    assert run(t, action="status")["open"] is True
    assert run(t, action="close")["closed"] is True and run(t, action="status") == {"open": False}


def test_tool_navigate_sensitive_and_user_in_control_messages():
    w, g, t = tool()
    run(t, action="open")
    w.reply = (409, {"error": "sensitive_blocked"})
    assert "not available in this window" in run(t, action="navigate", url="https://github.com/")["error"]
    w.reply = (409, {"error": "user in control"})
    assert "Hand back" in run(t, action="navigate", url="https://example.com/")["error"]


def test_tool_ask_hands_the_step_to_the_user():
    w, _, t = tool()
    assert "No browser window" in run(t, action="ask")["error"]
    run(t, action="open")
    w.reply = (200, {"ok": 1})
    out = run(t, action="ask")
    assert out["ok"] is True and out["phase"] == "needs_you"
    assert w.calls[-1] == ("/ask", {})
    w.reply = (409, {"error": "user in control"})
    assert "already controlling" in run(t, action="ask")["error"]
    w.reply = (503, {"error": "starting"})
    assert "503" in run(t, action="ask")["error"]


def test_tool_bad_action_and_window_errors():
    w, g, t = tool()
    assert "action must be" in run(t, action="rm")["error"]
    assert "action must be" in json.loads(t.handle(None))["error"]

    def fail():
        raise WindowError("The browser runtime is not installed. Run the plugin's setup")
    w.open = fail
    assert "setup" in run(t, action="open")["error"]
    assert run(t, action="doctor")["checks"][0]["ok"] is True


# ---------------------------------------------------------------- card server
@pytest.fixture()
def cards(tmp_path):
    port = 0
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    srv = CardServer(str(tmp_path), port, ("box.example.ts.net:8446",))
    srv.start()
    yield tmp_path, port
    srv.stop()


def get(port, path, method="GET", host=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.request(method, path, headers={"Host": host or "127.0.0.1:%d" % port})
    r = c.getresponse()
    body = r.read()
    c.close()
    return r.status, dict(r.getheaders()), body


def test_card_server_serves_exactly_the_two_files(cards):
    root, port = cards
    name = "bc-" + secrets.token_hex(16)
    (root / name).mkdir()
    (root / name / "state.json").write_bytes(b'{"v":1}')
    (root / name / "frame.jpg").write_bytes(b"\xff\xd8\xff" + b"0" * 200 + b"\xff\xd9")
    (root / name / "other.txt").write_bytes(b"secret")
    code, h, body = get(port, "/static/%s/state.json" % name)
    assert code == 200 and body == b'{"v":1}' and h["Content-Type"] == "application/json" and h["Cache-Control"] == "no-store"
    assert h["X-Content-Type-Options"] == "nosniff"
    code, h, _ = get(port, "/static/%s/frame.jpg" % name, host="box.example.ts.net:8446")
    assert code == 200 and h["Content-Type"] == "image/jpeg"
    assert get(port, "/static/%s/state.json" % name, method="HEAD")[2] == b""
    for bad in ("/static/%s/other.txt" % name, "/static/%s/" % name, "/static/", "/", "/static/%s/state.json?x=1" % name,
                "/static/%s/../%s/state.json" % (name, name), "/static/%s/STATE.JSON" % name, "/static/%s/state.json" % name.upper(),
                "/static/bc-%s/state.json" % ("0" * 31), "/static//state.json", "/static/%s/state.json/" % name):
        assert get(port, bad)[0] == 404, bad
    assert get(port, "/static/%s/state.json" % name, host="evil.example.com")[0] == 421
    assert get(port, "/static/%s/state.json" % name, method="POST")[0] == 405
    assert get(port, "/static/bc-%s/state.json" % ("1" * 32))[0] == 404                      # missing folder


@pytest.mark.skipif(not hasattr(os, "symlink") or sys.platform == "win32", reason="symlinks")
def test_card_server_never_follows_links(cards, tmp_path_factory):
    root, port = cards
    outside = tmp_path_factory.mktemp("outside")
    (outside / "state.json").write_bytes(b"outside")
    linked = "bc-" + "c" * 32
    os.symlink(outside, root / linked)
    assert get(port, "/static/%s/state.json" % linked)[0] == 404
    real = "bc-" + "d" * 32
    (root / real).mkdir()
    os.symlink(outside / "state.json", root / real / "state.json")
    assert get(port, "/static/%s/state.json" % real)[0] == 404


def test_card_server_port_taken_raises(cards, tmp_path):
    _root, port = cards
    with pytest.raises(OSError):
        CardServer(str(tmp_path), port).start()


# ---------------------------------------------------------------- window manager: closed is published even after a hard kill
def test_publish_closed_fallback_marks_the_card_closed(tmp_path):
    from agentry_browser.window_manager import WindowManager
    wm = WindowManager(lambda: S.Settings(tailscale=False), home=tmp_path)
    p = wm.paths
    name = "bc-" + "e" * 32
    (p["cards"] / name).mkdir(parents=True)
    (p["cards"] / name / "state.json").write_text('{"v":1,"phase":"working"}', encoding="utf-8")
    (p["cards"] / name / "frame.jpg").write_bytes(b"\xff\xd8\xff\xd9")
    out = p["windows"] / "w-1"
    out.mkdir(parents=True)
    (out / "block.json").write_text(json.dumps({"state": "https://h.example.ts.net:8446/static/%s/state.json" % name}), encoding="utf-8")
    p["current"].write_text(json.dumps({"token": "a" * 36, "out": str(out)}), encoding="utf-8")
    wm._publish_closed()
    st = json.loads((p["cards"] / name / "state.json").read_text(encoding="utf-8"))
    assert st["phase"] == "closed" and st["frame"] is False
    assert not (p["cards"] / name / "frame.jpg").exists()


def test_runtime_error_names_the_setup_command(tmp_path):
    from agentry_browser.window_manager import WindowManager
    wm = WindowManager(lambda: S.Settings(tailscale=False, node_bin=sys.executable), home=tmp_path)
    assert "doctor.py setup" in wm.runtime_error()


def test_status_retries_a_slow_window_before_giving_up(tmp_path):
    from agentry_browser.window_manager import WindowManager
    wm = WindowManager(lambda: S.Settings(tailscale=False), home=tmp_path)
    attempts = []

    def call(route, body=None, timeout=0):
        attempts.append(route)
        if len(attempts) < 3:
            raise WindowError("the browser window does not answer (timeout)")
        return 200, {"control": "agent", "phase": "working"}
    wm.call = call
    assert wm.status(retries=3) == {"control": "agent", "phase": "working"}
    assert len(attempts) == 3


def test_status_does_not_retry_by_default(tmp_path):
    from agentry_browser.window_manager import WindowManager
    wm = WindowManager(lambda: S.Settings(tailscale=False), home=tmp_path)
    attempts = []

    def call(route, body=None, timeout=0):
        attempts.append(route)
        raise WindowError("no browser window is open")
    wm.call = call
    assert wm.status(retries=0) is None
    assert len(attempts) == 1


def test_sweep_windows_prunes_only_old_windows(tmp_path):
    from agentry_browser.window_manager import WindowManager
    wm = WindowManager(lambda: S.Settings(tailscale=False), home=tmp_path)
    root = wm.paths["windows"]
    root.mkdir(parents=True)
    old = root / "w-old"
    new = root / "w-new"
    keep = root / "other"          # not a w- name: never swept
    for d in (old, new, keep):
        d.mkdir()
        (d / "agent.token").write_text("x", encoding="utf-8")
    os.utime(old, (0, 0))          # far in the past
    os.utime(keep, (0, 0))         # old too, but not a window folder
    wm._sweep_windows()
    assert not old.exists()
    assert new.exists() and keep.exists()
