"""Profile boundary of the dashboard routes (dashboard/plugin_api.py), two profiles with distinct models and projects.

The tab says "this profile's" usage, so a request that names no profile, or carries the legacy ``all=1``, must read
only the host's active profile: its ledger, its state.db (model/project metadata) and its cached reports. Combining
profiles is a separate explicit choice (``scope=combined``) that only a host-set allow-list unlocks.
"""
from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
import time
import types

import pytest

from test_dashboard_support import DASHBOARD
from test_v2 import NOW, call
from tokenscope import compressexp, optimise, outcomes

ROUTES = ("overview", "tools", "waste", "models", "sessions", "trend", "anomalies", "context", "windows", "optimise", "recommendations")
A, B = "alpha", "beta"
SECRET = {A: ("alpha-model", "alpha-proj"), B: ("beta-model", "beta-proj")}  # (model, project folder), unique per profile


def _state(home, rows):
    with sqlite3.connect(home / "state.db") as c:
        c.execute("CREATE TABLE sessions (id, model, cwd, git_repo_root, parent_session_id)")
        c.execute("CREATE TABLE messages (session_id, role, content, tool_call_id, tool_calls, tool_name, timestamp,"
                  " active INTEGER DEFAULT 1, id INTEGER PRIMARY KEY AUTOINCREMENT)")
        c.executemany("INSERT INTO sessions VALUES (?,?,?,?,?)", rows)


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Hermes root (profile 'default') plus profiles alpha and beta. Ledger rows carry no model of their own, so the
    model shown for a session can only come from a state.db: that is the metadata that must not cross profiles."""
    root = tmp_path / "hermes"
    t = NOW - 600
    homes = {"default": root, A: root / "profiles" / A, B: root / "profiles" / B}
    for n, (name, home) in enumerate(homes.items()):
        home.mkdir(parents=True, exist_ok=True)
        for i in range(2 + n):  # default 2, alpha 3, beta 4 calls: every scope has a distinct call count
            call(home / "tokenscope" / "ledger.sqlite3", 10 * n + i, f"{name}-s{i}", t + i * 10, t + i * 10 + 1, 5_000 * (n + 1))
        model, proj = SECRET.get(name, (f"{name}-model", f"{name}-proj"))
        cwd = f"C:\\work\\{proj}"
        _state(home, [(f"{name}-s{i}", model, cwd, cwd, None) for i in range(2 + n)])
    # a session of alpha whose metadata lives only in beta's state.db (a delegation parent in the other profile)
    call(homes[A] / "tokenscope" / "ledger.sqlite3", 99, "crossed", t + 40, t + 41, 7_000)
    with sqlite3.connect(homes[B] / "state.db") as c:
        c.execute("INSERT INTO sessions VALUES ('crossed', 'beta-only-model', 'C:\\work\\beta-only-proj', 'C:\\work\\beta-only-proj', NULL)")

    state = types.SimpleNamespace(home=homes[A], homes=homes)
    hc = types.ModuleType("hermes_constants")
    hc.get_hermes_home = lambda: state.home  # the host's active profile; tests switch it like a profile switch
    monkeypatch.setitem(sys.modules, "hermes_constants", hc)
    monkeypatch.delenv("TOKENSCOPE_COMBINED_PROFILES", raising=False)
    spec = importlib.util.spec_from_file_location("ts_plugin_api_scope", DASHBOARD / "plugin_api.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.state = state
    yield mod
    mod.cache_clear()


def _all(api, **kw):
    return {r: getattr(api, "get_" + r)(**kw) for r in ROUTES}


def _text(reports):
    return json.dumps(reports)


FOREIGN_OF_ALPHA = ("beta-model", "beta-proj", "beta-only", "default-model", "default-proj")
FOREIGN_OF_BETA = ("alpha-model", "alpha-proj", "default-model", "default-proj")


def test_default_and_all_1_report_only_the_active_profile_on_every_route(world):
    api = world
    for kw in ({}, {"all_profiles": True}, {"profile": A, "all_profiles": True}):
        reports = _all(api, **kw)
        assert all(r["status"] == "ok" for r in reports.values()), {k: v for k, v in reports.items() if v["status"] != "ok"}
        assert all(r["scope"]["mode"] == "profile" and r["scope"]["profile"] == A for r in reports.values() if "scope" in r)
        text = _text(reports)
        assert not any(f in text for f in FOREIGN_OF_ALPHA), [f for f in FOREIGN_OF_ALPHA if f in text]
        assert reports["overview"]["week"]["calls"] == 4  # alpha's 3 + the crossed one, nothing of default (2) or beta (4)


def test_session_metadata_comes_only_from_the_active_profile(world):
    api = world
    sess = {s["profile"]: s for s in api.get_sessions()["sessions"]}
    assert set(sess) == {A}
    models = {m["model"] for m in api.get_models()["models"]}
    assert models == {"alpha-model", "unknown"}  # 'crossed' is alpha's call, beta's state.db row is out of bounds -> unknown
    projects = dict(api.get_overview()["week"]["by_project"])
    assert not any("beta" in k for k in projects) and any(k.startswith("unmatched") for k in projects)  # the crossed session is unmatched, not beta's


def test_named_other_profile_is_refused_unless_the_host_authorized_it(world, monkeypatch):
    api = world
    refused = {"status": "error", "issues": ["unknown profile"]}
    bad = ("../x", "*", "al\x00pha", "ALPHA", "")
    for env in (None, "", "*", B, f"{A},{B}", "ghost"):  # an allow-list never turns profile= into a way to reach another profile
        if env is None:
            monkeypatch.delenv(api.COMBINED_ENV, raising=False)
        else:
            monkeypatch.setenv(api.COMBINED_ENV, env)
        for kw in ({"profile": B}, {"profile": B, "all_profiles": True}, {"profile": "default"}, {"profile": "ghost", "all_profiles": True}):
            r = api.get_overview(**kw)
            assert r == refused and api.get_sessions(**kw) == refused  # byte-identical for a real and a made-up name
        for name in bad[:4]:
            assert api.get_overview(profile=name) == refused
        assert api.get_overview(profile=A)["scope"]["profile"] == A
        assert api.get_overview(profile="")["scope"]["profile"] == A


def test_combined_is_a_separate_explicit_choice_that_needs_host_authorization(world, monkeypatch):
    api = world
    for kw in ({"scope": "combined"}, {"scope": "combined", "all_profiles": True}):
        assert api.get_overview(**kw) == {"status": "error", "issues": ["combined scope is not authorized by the host"]}
    assert api.get_overview(all_profiles=True)["scope"]["mode"] == "profile"
    assert api.get_overview()["scope"]["combined_available"] is False
    monkeypatch.setenv(api.COMBINED_ENV, f"{B},ghost")
    r = api.get_overview(scope="combined")
    assert r["scope"] == {"mode": "combined", "profile": None, "profiles": [A, B], "combined_available": True}  # 'ghost' and 'default' are not in it
    assert r["week"]["calls"] == 3 + 1 + 4  # profile=A + scope=combined: the profile wins, see below
    assert api.get_overview(profile=A, scope="combined")["scope"]["mode"] == "profile"
    assert "beta-proj" in _text(api.get_overview(scope="combined")) and "default-proj" not in _text(_all(api, scope="combined"))
    assert api.get_overview()["scope"]["mode"] == "profile" and api.get_overview()["week"]["calls"] == 4  # default unchanged
    monkeypatch.setenv(api.COMBINED_ENV, "*")
    assert api.get_overview(scope="combined")["scope"]["profiles"] == [A, "beta", "default"]
    for env in ("", "ghost", A):  # unset-like, a stale name, only the active profile: no combined view, and none advertised
        monkeypatch.setenv(api.COMBINED_ENV, env)
        assert api.get_overview(scope="combined")["status"] == "error" and api.get_overview()["scope"]["combined_available"] is False


def test_switching_profiles_never_serves_the_previous_profiles_report(world):
    api = world
    first = _all(api)  # alpha: fills every route cache and scan memo
    assert api.cache_stats()["routes"]["entries"] >= len(ROUTES) - 1  # context is never cached
    api.state.home = api.state.homes[B]  # the host now serves beta
    second = _all(api)
    assert all(r["scope"]["profile"] == B for r in second.values() if "scope" in r)
    text = _text(second)
    assert not any(f in text for f in FOREIGN_OF_BETA), [f for f in FOREIGN_OF_BETA if f in text]
    assert "beta-model" in text and second["overview"]["week"]["calls"] == 4
    assert second["overview"]["week"]["calls"] != first["overview"]["week"]["calls"] or second["models"] != first["models"]
    assert all("beta" not in _text(r) for r in first.values())
    api.state.home = api.state.homes[A]  # and back: alpha's own report again, not beta's
    third = _all(api)
    assert third["models"] == first["models"] and "beta" not in _text(third)
    api.state.home = api.state.homes["default"]  # the root is the 'default' profile
    root = _all(api)
    assert all(r["scope"]["profile"] == "default" for r in root.values() if "scope" in r)
    assert not any(f in _text(root) for f in ("alpha-model", "beta-model", "alpha-proj", "beta-proj")) and root["overview"]["week"]["calls"] == 2


def test_cache_key_holds_the_profile_set(world):
    api = world
    api.get_overview()
    api.state.home = api.state.homes[B]
    before = api.cache_stats()["routes"]
    api.get_overview()
    after = api.cache_stats()["routes"]
    assert after["entries"] == before["entries"] + 1 and after["misses"] == before["misses"] + 1  # a miss, not a hit on alpha's entry


def test_optimise_omits_unowned_evidence_across_profile_switches_and_cache_hits(world, monkeypatch):
    # a slow runner can take longer than the freshness window, and a stale hit adds `data_age_s`: not what is tested here
    monkeypatch.setattr(world, "CACHE_TTL", 3600)
    root = world.state.homes["default"]
    name = "beta-private-compression"
    manifest = compressexp.exp_dir(root) / f"{name}.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(compressexp, "report", lambda *args, **kwargs: {
        "status": "complete", "baseline": "original", "margin": 0.1,
        "recommendations": {"test": {"arm": "shorter"}},
    })
    for i in range(2):
        outcomes.record_outcome(root, f"beta-task-{i}", True, labels={"owner": B},
                                start=NOW - 601 + i * 10, end=NOW - 598 + i * 10)

    # Confirm the shared fixtures produce a named finding and cost attribution in the local CLI engine.
    # `now` is read here: outcomes are stamped with the real time, and NOW dates from when the suite imported test_v2
    cli = optimise.build(root, [A], now=time.time())
    assert any(f["scope"].get("experiment") == name for f in cli["findings"])
    assert cli["coverage"]["outcomes"]["joined"] == 2

    def check(**kwargs):
        report = world.get_optimise(**kwargs)
        assert report["status"] == "ok", report
        assert report["coverage"]["outcomes_joined"] == 0 and report["coverage"]["outcomes_read"] is False
        quality, = (f for f in report["findings"] if f["rule"] == "R10")  # says so, and not that there are none
        assert "not read here" in quality["title"] and quality["impact"] is None and "0 " not in quality["reason"]
        assert name not in _text(report)
        assert all(f["rule"] != "R12" for f in report["findings"])
        return report

    alpha = check(all_profiles=True)
    world.state.home = world.state.homes[B]
    assert check()["scope"]["profile"] == B
    monkeypatch.setenv(world.COMBINED_ENV, A)
    assert check(scope="combined")["scope"]["mode"] == "combined"
    monkeypatch.delenv(world.COMBINED_ENV)
    world.state.home = world.state.homes[A]
    hits = world.cache_stats()["routes"]["hits"]
    assert check() == alpha
    assert world.cache_stats()["routes"]["hits"] == hits + 1

    # Omitted is not "none recorded"; and a snapshot that already read shared evidence cannot be reused to omit it.
    held_back = optimise.Snapshot(root, [A], now=NOW, include_shared_evidence=False)
    assert "no profile owner" in optimise.capabilities(held_back)["hermes"]["verified_outcomes"]
    with pytest.raises(ValueError, match="shared evidence"):
        optimise.build(root, [A], now=NOW, snap=optimise.Snapshot(root, [A], now=NOW), include_shared_evidence=False)
    assert optimise.build(root, [A], now=NOW, snap=held_back, include_shared_evidence=False)["coverage"]["outcomes"]["joined"] == 0


def test_outcomes_do_not_widen_the_profiles_of_a_report(world):
    """With tasks recorded the whole ledger is read once; the report's own rows stay those of the asked profile."""
    root = world.state.homes["default"]
    now = time.time()  # the outcome is stamped with the real time, and NOW dates from when the suite imported test_v2
    plain = optimise.Snapshot(root, [A], now=now)
    assert outcomes.record_outcome(root, "t1", True, session=f"{B}-s0") is not False
    tasked = optimise.Snapshot(root, [A], now=now)
    assert tasked.tasks and {r["profile"] for r in tasked.attempts} > {A}
    for name in ("all_rows", "rows", "unanswered"):
        assert getattr(tasked, name) == getattr(plain, name), name


def test_the_daily_split_names_only_the_profiles_in_scope(world, monkeypatch):
    """/trend names a profile per day and those a day is missing for: neither may tell that another profile exists."""
    api = world
    monkeypatch.setattr(api, "CACHE_TTL", 3600)

    def names(report):
        assert report["status"] == "ok", report
        return {n for b in report["buckets"] for n in [*b.get("agents", ()), *b.get("unrecorded_profiles", ())]}

    monkeypatch.setenv(api.COMBINED_ENV, B)  # authorised, and still nothing of it until the page asks for it
    for kw in ({}, {"all_profiles": True}, {"profile": A}, {"scope": "profile"}):
        got = api.get_trend(**kw)
        assert names(got) == {A} and not any(n in _text(got) for n in (B, "default"))
        assert sum(b["calls"] or 0 for b in got["buckets"]) == 4  # alpha's own calls
        assert all(set(b["agents"]) <= {A} and "cache" in b for b in got["buckets"] if b["covered"])
    both = api.get_trend(scope="combined")
    assert names(both) == {A, B} and "default" not in _text(both)
    busy = [b for b in both["buckets"] if b["calls"]]
    assert all(sum(a["calls"] for a in b["agents"].values()) == b["calls"] for b in busy)
    api.state.home = api.state.homes[B]
    monkeypatch.delenv(api.COMBINED_ENV)
    assert names(api.get_trend()) == {B} and api.get_trend(scope="combined")["status"] == "error"


def test_the_daily_split_only_adds_to_the_trend_payload(world):
    from tokenscope import dashboard_data
    plain = dashboard_data.trend(world.state.homes["default"], [A], 14)
    got = world.get_trend()
    assert {k: v for k, v in got.items() if k not in ("status", "scope", "buckets")} == {k: v for k, v in plain.items() if k != "buckets"}
    assert [{k: v for k, v in b.items() if k not in ("agents", "cache")} for b in got["buckets"]] == plain["buckets"]
