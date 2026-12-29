import sys

import settings


def test_load_without_pyyaml(tmp_path, monkeypatch):
    (tmp_path / "config.yaml").write_text(
        "model:\n  ports: {browser: 1}\n"
        "agentry_browser:\n"
        "  mirror_lookups: true   # comment\n"
        "  idle_minutes: 30\n"
        "  sensitive_hosts:\n  - intranet.example.com\n"
        "  chat_platforms: [cli, 'tui']\n"
        "  start_url: \"https://example.com/#a\"\n"
        "  ports:\n    browser: 19340\n    publish_cards: 18446\n"
        "plugins:\n  enabled:\n  - agentry-browser\n",
        encoding="utf-8",
    )
    monkeypatch.setitem(sys.modules, "yaml", None)      # makes `import yaml` raise ImportError
    s = settings.load(tmp_path)
    assert (s.mirror_lookups, s.idle_minutes) == (True, 30)
    assert s.sensitive_hosts == ("intranet.example.com",)
    assert s.chat_platforms == ("cli", "tui")
    assert s.start_url == "https://example.com/#a"
    assert (s.ports.browser, s.ports.publish_cards, s.ports.cards) == (19340, 18446, 9342)
