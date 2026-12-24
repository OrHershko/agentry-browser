"""Tests for dashboard/plugin_api.py (the `GET /current` route). Loaded by filename, like Hermes does."""
import importlib.util
import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

_SPEC = importlib.util.spec_from_file_location("agentry_browser_dashboard_api", ROOT / "dashboard" / "plugin_api.py")
api = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = api
_SPEC.loader.exec_module(api)

NAME = "bc-" + "1" * 32
HOST = "desktop-test.example.ts.net"


def make_paths(tmp_path):
    p = api._settings.paths(tmp_path)
    p["root"].mkdir(parents=True, exist_ok=True)
    p["windows"].mkdir(exist_ok=True)
    p["cards"].mkdir(exist_ok=True)
    return p


def write_window(p, *, phase="working", block=True, state_url=None, stale=False, token="a" * 36):
    out = p["windows"] / "w-1"
    out.mkdir(exist_ok=True)
    folder = p["cards"] / NAME
    folder.mkdir(exist_ok=True)
    (folder / "state.json").write_text(json.dumps({"v": 1, "phase": phase, "frame": True}), encoding="utf-8")
    if stale:
        old = time.time() - 3600
        os.utime(folder / "state.json", (old, old))
    if block:
        url = state_url or "https://%s:8446/static/%s/state.json" % (HOST, NAME)
        (out / "block.json").write_text(json.dumps({
            "v": 1, "title": "Shop", "state": url,
            "frame": "https://%s:8446/static/%s/frame.jpg" % (HOST, NAME),
            "open": "https://%s:8445/#agentry-guest" % HOST,
        }), encoding="utf-8")
    p["current"].write_text(json.dumps({"token": token, "out": str(out)}), encoding="utf-8")
    return out, folder


def test_no_window_is_closed(tmp_path):
    p = make_paths(tmp_path)
    assert api._live_card(p) is None


def test_route_returns_closed_when_no_window(tmp_path, monkeypatch):
    p = make_paths(tmp_path)
    monkeypatch.setattr(api._settings, "paths", lambda home=None: p)
    assert api.current() == {"open": False}


def test_live_window_returns_the_card(tmp_path, monkeypatch):
    p = make_paths(tmp_path)
    write_window(p)
    card = api._live_card(p)
    assert card is not None and card["title"] == "Shop" and card["v"] == 1
    monkeypatch.setattr(api._settings, "paths", lambda home=None: p)
    assert api.current() == {"open": True, "card": card}


def test_closed_phase_is_not_live(tmp_path):
    p = make_paths(tmp_path)
    write_window(p, phase="closed")
    assert api._live_card(p) is None


def test_stale_state_json_is_not_live(tmp_path):
    p = make_paths(tmp_path)
    write_window(p, stale=True)
    assert api._live_card(p) is None


def test_missing_block_is_not_live(tmp_path):
    p = make_paths(tmp_path)
    write_window(p, block=False)
    assert api._live_card(p) is None


def test_missing_state_json_is_not_live(tmp_path):
    p = make_paths(tmp_path)
    write_window(p)
    (p["cards"] / NAME / "state.json").unlink()
    assert api._live_card(p) is None


def test_block_host_is_not_the_servers_concern(tmp_path):
    # The server only reports the window's liveness and returns the block it persisted; the host pin is the
    # app's own check (BrowserSpec.decode). A foreign host with a valid folder is still live here.
    p = make_paths(tmp_path)
    write_window(p, state_url="https://evil.example.ts.net:8446/static/%s/state.json" % NAME)
    assert api._live_card(p) is not None


def test_block_with_other_folder_shape_is_not_live(tmp_path):
    p = make_paths(tmp_path)
    write_window(p, state_url="https://%s:8446/static/other/state.json" % HOST)
    assert api._live_card(p) is None


def test_garbage_current_json_is_not_live(tmp_path):
    p = make_paths(tmp_path)
    p["current"].write_text("{not json", encoding="utf-8")
    assert api._live_card(p) is None


def test_current_without_token_or_out_is_not_live(tmp_path):
    p = make_paths(tmp_path)
    write_window(p)
    p["current"].write_text(json.dumps({"out": str(p["windows"] / "w-1")}), encoding="utf-8")  # no token
    assert api._live_card(p) is None
    p["current"].write_text(json.dumps({"token": "a" * 36}), encoding="utf-8")                  # no out
    assert api._live_card(p) is None
    p["current"].write_text(json.dumps({"token": 5, "out": str(p["windows"] / "w-1")}), encoding="utf-8")
    assert api._live_card(p) is None


def test_live_window_tolerates_extra_block_keys(tmp_path):
    p = make_paths(tmp_path)
    write_window(p)
    block = json.loads((p["windows"] / "w-1" / "block.json").read_text(encoding="utf-8"))
    block["extra"] = 123
    (p["windows"] / "w-1" / "block.json").write_text(json.dumps(block), encoding="utf-8")
    assert api._live_card(p)["extra"] == 123
