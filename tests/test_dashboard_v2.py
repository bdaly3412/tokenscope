"""v2 dashboard routes: handlers called directly against a synthetic Hermes home."""
from __future__ import annotations

import importlib.util
import json
import sys
import types

import pytest

from test_dashboard_support import DASHBOARD
from test_v2 import NOW, call, make_home


@pytest.fixture
def api(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    hc = types.ModuleType("hermes_constants")
    hc.get_hermes_home = lambda: home
    monkeypatch.setitem(sys.modules, "hermes_constants", hc)
    spec = importlib.util.spec_from_file_location("ts_plugin_api_v2", DASHBOARD / "plugin_api.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.home = home
    return mod


def test_overview(api):
    r = api.get_overview()
    assert r["status"] == "ok" and r["label"] == "proxy, not billing"
    assert r["today"]["calls"] == 4 and r["week"]["calls"] == 4
    assert {"weighted", "change_pct", "by_model", "by_profile", "by_project"} <= set(r["today"])
    assert api.get_overview(profile="coder")["today"]["calls"] == 2


def test_tools(api):
    r = api.get_tools()
    names = {t["tool"]: t for t in r["tools"]}
    assert names["read_file"]["calls"] == 2 and names["mcp:cce"]["upper_bound"] is True
    assert r["cce_calls"] == 1 and r["terminal_families"] == []


def test_waste(api):
    r = api.get_waste()
    kinds = {f["kind"]: f for f in r["findings"]}
    assert kinds["repeated_file_reads"]["what"] == "repeated file reads"
    assert all({"what", "tokens", "fix"} <= set(f) for f in r["findings"])


def test_context_and_profile_filter(api):
    assert api.get_context()["status"] == "ok" and api.get_context()["profile"] == "coder"  # newest call: 100 tokens
    assert api.get_context(profile="default")["context_tokens"] == 50_000
    bad = api.get_context(profile="../x")
    assert bad["status"] == "error" and "coder" in bad["profiles"]


def test_windows_unknown_without_limits(api):
    r = api.get_windows()
    w = r["routes"]["p"]["5h"]
    assert r["status"] == "ok" and w["limit"] == "unknown" and w["pct_of_limit"] == "unknown" and w["used"] > 0


def test_recommendations(api):
    call(api.home / "tokenscope" / "ledger.sqlite3", 9, "hub", NOW - 100, NOW - 99, 130_000)  # newest main call
    r = api.get_recommendations()
    recs = r["recommendations"]
    assert 1 <= len(recs) <= 5 and [x["rank"] for x in recs] == list(range(1, len(recs) + 1))
    assert all({"title", "evidence", "action", "confidence"} <= set(x) for x in recs)
    assert {x["confidence"] for x in recs} <= {"measured", "estimate"}
    assert any(x["title"].startswith("The latest chat") for x in recs)  # newest call is 130K >= 120K
    text = json.dumps(recs).lower()
    assert "secret reply" not in text and "saving" not in text and "$" not in text


def test_cache_and_days_clamp(api, monkeypatch):
    first = api.get_waste()
    assert api.get_waste() is first  # served from cache inside the TTL
    monkeypatch.setattr(api, "CACHE_TTL", 0)
    assert api.get_waste() is not first
    assert api.get_waste(days=10_000)["days"] == 90 and api.get_waste(days=-5)["days"] == 1


def test_summary_route_still_routed(api):
    assert api.get_summary()["status"] in {"ok", "partial", "empty"}  # the root ledger exists in the synthetic home
    assert {r.path for r in api.router.routes} >= {"/summary", "/overview", "/tools", "/waste", "/context", "/windows",
                                                    "/recommendations"}
