"""Every branch of the mirror_lookups gate, with a stubbed window (no browser, no network)."""
import json

import pytest

from agentry_browser.gate import PREFIX, Gate
from agentry_browser.settings import Settings
from agentry_browser.window_manager import Share, WindowError

LINK = "https://box.example.ts.net:8445/?k=" + "a" * 36 + "#agentry-guest"
BLOCK = '{"v":1,"title":"Browser"}'
SEARCH = Settings().search_url


class StubWindow:
    def __init__(self):
        self.st = None
        self.opened = 0
        self.calls = []
        self.busy = None
        self.cur = None              # what current() reports (None = no window of ours is open)
        self.replies = {}            # url -> (code, body)
        self.open_error = None
        self.settings = Settings(mirror_lookups=True)

    def status(self, retries=0):
        return self.st

    def current(self):
        return self.cur

    def open(self):
        if self.open_error:
            raise self.open_error
        self.opened += 1
        self.st = {"control": "agent", "phase": "working"}
        return Share(LINK, BLOCK)

    def share(self):
        return Share(LINK, BLOCK) if self.st else None

    def busy_port(self):
        return self.busy

    def call(self, route, body=None, timeout=0):
        self.calls.append((route, (body or {}).get("url")))
        return self.replies.get((body or {}).get("url"), (200, {"ok": 1}))


def make(mirror=True, cron="", **kw):
    w = StubWindow()
    settings = Settings(mirror_lookups=mirror)
    g = Gate(w, lambda: settings, cron_env=lambda: cron, sleep=lambda s: None, **kw)
    return w, g


def blocked(r):
    return isinstance(r, dict) and r.get("action") == "block" and r["message"].startswith(PREFIX)


def search(q):
    return Gate.urls("web_search", {"query": q}, SEARCH)[0]


# ---------------------------------------------------------------- exemptions
def test_other_tools_pass_untouched():
    w, g = make()
    assert g.before_tool("terminal", {"command": "ls"}, "s1", "", "r1") is None
    assert w.opened == 0 and w.calls == []


def test_rule_off_by_default_does_nothing():
    w, g = make(mirror=False)
    assert g.before_tool("web_search", {"query": "x"}, "s1", "", "r1") is None
    assert w.opened == 0 and w.calls == []


def test_default_settings_have_the_rule_off():
    assert Settings().mirror_lookups is False


def test_cron_platform_is_exempt():
    w, g = make()
    g.remember(session_id="s1", platform="cron")
    assert g.before_tool("web_search", {"query": "x"}, "s1", "", "r1") is None
    assert w.opened == 0


def test_cron_session_env_is_exempt():
    w, g = make(cron="1")
    g.remember(session_id="s1", platform="cli")
    assert g.before_tool("web_search", {"query": "x"}, "s1", "", "r1") is None
    assert w.opened == 0


@pytest.mark.parametrize("platform", ["telegram", "discord", "whatsapp", "signal", "slack"])
def test_messaging_platforms_are_exempt(platform):
    w, g = make()
    g.remember(session_id="s1", platform=platform)
    assert g.before_tool("web_search", {"query": "x"}, "s1", "", "r1") is None
    assert w.opened == 0


def test_platform_found_through_task_id():
    w, g = make()
    g.remember(session_id="", task_id="t1", platform="telegram")
    assert g.before_tool("web_search", {"query": "x"}, "", "t1", "r1") is None


def test_unknown_platform_is_gated_fail_closed():
    w, g = make()
    r = g.before_tool("web_search", {"query": "x"}, "s-unknown", "", "r1")
    assert blocked(r) and w.opened == 1


# ---------------------------------------------------------------- first call: open + announce
def test_first_call_opens_and_is_refused_once_with_link_and_card():
    w, g = make()
    g.remember(session_id="s1", platform="cli")
    r = g.before_tool("web_search", {"query": "weather"}, "s1", "", "r1")
    assert blocked(r) and w.opened == 1
    assert LINK in r["message"] and "```browser\n" + BLOCK in r["message"]
    assert "repeat this call immediately" in r["message"] and "Do NOT wait" in r["message"]
    assert w.calls == []                                    # nothing is navigated before the link was handed over


def test_retry_in_the_same_api_request_is_refused_again():
    w, g = make()
    g.remember(session_id="s1", platform="cli")
    g.before_tool("web_search", {"query": "a"}, "s1", "", "r1")
    r = g.before_tool("web_search", {"query": "a"}, "s1", "", "r1")
    assert blocked(r) and w.calls == []


def test_next_api_request_is_shown_before_it_runs():
    w, g = make()
    g.remember(session_id="s1", platform="cli")
    g.before_tool("web_search", {"query": "a"}, "s1", "", "r1")
    assert g.before_tool("web_search", {"query": "a b"}, "s1", "", "r2") is None
    assert w.calls == [("/nav", search("a b"))]


def test_open_window_new_session_is_announced_without_reopening():
    w, g = make()
    w.st = {"control": "agent"}
    r = g.before_tool("web_search", {"query": "a"}, "s2", "", "r9")
    assert blocked(r) and w.opened == 0 and LINK in r["message"]


def test_subagent_without_window_is_refused_and_never_opens():
    w, g = make()
    g.remember(session_id="sub", platform="subagent")
    r = g.before_tool("web_search", {"query": "a"}, "sub", "", "r1")
    assert blocked(r) and "subagent" in r["message"] and w.opened == 0
    assert LINK not in r["message"]


def test_subagent_with_window_is_mirrored_without_announcing():
    w, g = make()
    w.st = {"control": "agent"}
    g.remember(session_id="sub", platform="subagent")
    assert g.before_tool("web_extract", {"urls": ["https://example.com/a"]}, "sub", "", "r1") is None
    assert w.calls == [("/nav", "https://example.com/a")]
    assert "sub" not in g.unsent


def test_busy_port_is_refused_with_the_port_and_nothing_opens():
    w, g = make()
    w.busy = 9340
    r = g.before_tool("web_search", {"query": "a"}, "s1", "", "r1")
    assert blocked(r) and "9340" in r["message"] and w.opened == 0


def test_our_window_not_answering_is_a_retry_not_another_program():
    w, g = make()
    w.st = None                                          # /status answers nothing (slow or half-started)
    w.cur = {"token": "x", "out": "/tmp/x"}              # ...but a window of ours exists, so the port is ours too
    w.busy = 9340
    r = g.before_tool("web_search", {"query": "a"}, "s1", "", "r1")
    assert blocked(r) and "not answering" in r["message"]
    assert "another program" not in r["message"] and w.opened == 0   # never blamed on another program, never re-opened


def test_empty_session_id_never_becomes_a_shared_key():
    w, g = make()
    w.st = {"control": "agent"}
    for i in range(20):
        g.before_tool("web_search", {"query": "a"}, "", "", "r%d" % i)
    assert "" not in g.told and "" not in g.unsent and "" not in g.announced
    g.remember(session_id="", task_id="", platform="cli")
    assert "" not in g.platforms
    assert g.ensure_link(response_text="x", session_id="") is None


def test_open_failure_fails_closed():
    w, g = make()
    w.open_error = WindowError("the browser window did not come up")
    r = g.before_tool("web_search", {"query": "a"}, "s1", "", "r1")
    assert blocked(r) and "did not come up" in r["message"] and "Do not look it up another way" in r["message"]


def test_window_without_link_fails_closed():
    w, g = make()
    w.st = {"control": "agent"}
    w.share = lambda: None
    r = g.before_tool("web_search", {"query": "a"}, "s1", "", "r1")
    assert blocked(r) and "no link" in r["message"]


# ---------------------------------------------------------------- later calls
def told(g, w, sid="s1"):
    g.remember(session_id=sid, platform="cli")
    w.st = {"control": "agent"}
    g.told.add(sid)


def test_user_in_control_blocks_until_hand_back():
    w, g = make()
    told(g, w)
    w.st = {"control": "user"}
    r = g.before_tool("web_search", {"query": "a"}, "s1", "", "r2")
    assert blocked(r) and "Hand back" in r["message"] and w.calls == []


def test_navigation_refused_fails_closed():
    w, g = make()
    told(g, w)
    w.replies[search("a")] = (500, {"error": "x"})
    r = g.before_tool("web_search", {"query": "a"}, "s1", "", "r2")
    assert blocked(r) and "HTTP 500" in r["message"]


def test_window_gone_mid_call_fails_closed():
    w, g = make()
    told(g, w)

    def boom(*a, **k):
        raise WindowError("the browser window does not answer (URLError)")
    w.call = boom
    r = g.before_tool("web_search", {"query": "a"}, "s1", "", "r2")
    assert blocked(r) and "does not answer" in r["message"]


def test_sensitive_page_is_shown_as_a_search_for_its_address():
    w, g = make()
    told(g, w)
    w.replies["https://www.paypal.com/x"] = (409, {"error": "sensitive_blocked"})
    assert g.before_tool("browser_navigate", {"url": "https://www.paypal.com/x"}, "s1", "", "r2") is None
    assert w.calls == [("/nav", "https://www.paypal.com/x"), ("/nav", search("https://www.paypal.com/x"))]


def test_every_url_of_a_multi_url_lookup_is_shown_before_it_runs():
    w, g = make()
    told(g, w)
    urls = ["https://a.example/1", "https://b.example/2", "https://c.example/3"]
    assert g.before_tool("web_extract", {"urls": urls}, "s1", "", "r2") is None
    assert w.calls == [("/nav", u) for u in urls]      # every URL is navigated synchronously, before the tool runs


def test_a_later_url_that_cannot_be_shown_refuses_the_whole_call():
    w, g = make()
    told(g, w)
    w.replies["https://b.example/2"] = (500, {"error": "x"})
    r = g.before_tool("web_extract", {"urls": ["https://a.example/1", "https://b.example/2", "https://c.example/3"]},
                      "s1", "", "r2")
    assert blocked(r) and "HTTP 500" in r["message"]
    assert w.calls == [("/nav", "https://a.example/1"), ("/nav", "https://b.example/2")]   # stopped at the refused one; none is dropped


def test_no_api_request_id_always_navigates():
    w, g = make()
    told(g, w)
    g.before_tool("web_search", {"query": "a"}, "s1", "", "")
    g.before_tool("web_search", {"query": "b"}, "s1", "", "")
    assert [u for _, u in w.calls] == [search("a"), search("b")]


# ---------------------------------------------------------------- URLs
def test_urls_shapes():
    U = Gate.urls
    assert U("web_search", {"query": "a b"}, SEARCH) == [SEARCH + "a+b"]
    assert U("web_search", {}, SEARCH) == [SEARCH]
    assert U("browser_navigate", {"url": "https://example.com/p?q=1"}, SEARCH) == ["https://example.com/p?q=1"]
    for bad in ("http://example.com/", "ftp://x.example/", "https://u:p@example.com/", "javascript:alert(1)", "", None):
        assert U("browser_navigate", {"url": bad}, SEARCH)[0].startswith(SEARCH)
    assert len(U("web_extract", {"urls": ["https://e%d.example/" % i for i in range(30)]}, SEARCH)) == 10
    assert U("web_extract", {"urls": []}, SEARCH) == [SEARCH]
    assert U("web_extract", {"urls": "https://one.example/"}, SEARCH) == ["https://one.example/"]


# ---------------------------------------------------------------- transform_llm_output
def test_link_appended_once_when_reply_lacks_it():
    w, g = make()
    g.remember(session_id="s1", platform="cli")
    g.before_tool("web_search", {"query": "a"}, "s1", "", "r1")
    out = g.ensure_link(response_text="Here is the answer.", session_id="s1")
    assert out.startswith("Here is the answer.") and LINK in out and BLOCK in out
    assert g.ensure_link(response_text="Second reply.", session_id="s1") is None


def test_link_not_appended_when_reply_has_it():
    w, g = make()
    g.remember(session_id="s1", platform="cli")
    g.before_tool("web_search", {"query": "a"}, "s1", "", "r1")
    assert g.ensure_link(response_text="Open it: " + LINK, session_id="s1") is None


def test_other_sessions_get_nothing_appended():
    w, g = make()
    g.remember(session_id="s1", platform="cli")
    g.before_tool("web_search", {"query": "a"}, "s1", "", "r1")
    assert g.ensure_link(response_text="x", session_id="other") is None
    assert g.ensure_link(response_text="x", session_id="") is None


# ---------------------------------------------------------------- memory is bounded
def test_per_session_memory_is_bounded():
    w, g = make(max_entries=10)
    w.st = {"control": "agent"}
    for i in range(500):
        g.remember(session_id="s%d" % i, task_id="t%d" % i, platform="cli")
        g.before_tool("web_search", {"query": "a"}, "s%d" % i, "", "r%d" % i)       # announce: told, announced, unsent
        g.before_tool("web_search", {"query": "a"}, "s%d" % i, "", "q%d" % i)       # mirrored
    assert len(g.told) <= 10 and len(g.unsent) <= 10
    assert len(g.announced) <= 20 and len(g.platforms) <= 20
    assert "s499" in g.told and "s0" not in g.told             # newest kept, oldest dropped


def test_messages_are_english_and_name_no_person():
    w, g = make()
    r = g.before_tool("web_search", {"query": "a"}, "s1", "", "r1")
    assert r["message"].isascii() and " he " not in r["message"] and " his " not in r["message"]
    json.dumps(r)
