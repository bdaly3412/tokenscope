"""Each `--json` report must keep the shape its schema promises (issue #39).

The check reads the same JSON Schema the repository publishes and walks it, so it
needs no third-party validator and runs in CI like every other test.
"""

import json
import re
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

import pytest

from tokenscope import core

ROOT = Path(__file__).resolve().parents[1]
SCHEMAS = ROOT / "schemas"


def run_json(home, *args):
    result = subprocess.run(
        [sys.executable, "-m", "tokenscope", *args, "--json", "--home", str(home)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )
    return json.loads(result.stdout[result.stdout.index("{") :])


TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "boolean": bool,
    "null": type(None),
}


def is_type(value, name):
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    return isinstance(value, TYPES[name])


def errors(value, schema, root, path="$", declared=True):
    """The places where `value` breaks `schema`, each as "path: why". With `declared`, a field of an object that lists
    its properties and does not list this one is one of them."""
    if "$ref" in schema:
        node = root
        for part in schema["$ref"].lstrip("#/").split("/"):
            node = node[part]
        return errors(value, node, root, path, declared)

    out = []
    if "oneOf" in schema:
        matches = [option for option in schema["oneOf"] if not errors(value, option, root, path, False)]
        if len(matches) != 1:
            out.append(f"{path}: expected one matching schema, got {len(matches)}")
        else:
            out += errors(value, matches[0], root, path, declared)
    if "const" in schema and value != schema["const"]:
        out.append(f"{path}: unexpected constant")
    if "enum" in schema and value not in schema["enum"]:
        out.append(f"{path}: not an allowed value")
    if "pattern" in schema and isinstance(value, str) and not re.search(schema["pattern"], value):
        out.append(f"{path}: does not match pattern")
    kinds = schema.get("type")
    if kinds is not None:
        kinds = [kinds] if isinstance(kinds, str) else kinds
        if not any(is_type(value, k) for k in kinds):
            return [f"{path}: expected {' or '.join(kinds)}, got {type(value).__name__}"]

    if "minimum" in schema and isinstance(value, (int, float)) and value < schema["minimum"]:
        out.append(f"{path}: {value} is under {schema['minimum']}")

    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                out.append(f"{path}.{key}: missing")
        props = schema.get("properties", {})
        extra = schema.get("additionalProperties", True)
        for key, item in value.items():
            if key in props:
                out += errors(item, props[key], root, f"{path}.{key}", declared)
            elif extra is False:
                out.append(f"{path}.{key}: not in the schema")
            elif isinstance(extra, dict):
                out += errors(item, extra, root, f"{path}.{key}", declared)
            elif props and declared:
                # A field the report gives and the schema does not name: a reader of the schema cannot know it.
                out.append(f"{path}.{key}: not declared")

    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            out.append(f"{path}: {len(value)} items, at least {schema['minItems']} wanted")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            out.append(f"{path}: {len(value)} items, at most {schema['maxItems']} wanted")
        prefix = schema.get("prefixItems", [])
        for i, item_schema in enumerate(prefix[: len(value)]):
            out += errors(value[i], item_schema, root, f"{path}[{i}]", declared)
        item_schema = schema.get("items")
        if item_schema is not None:
            for i in range(len(prefix), len(value)):
                out += errors(value[i], item_schema, root, f"{path}[{i}]", declared)
    return out


def check(schema_path, report):
    schema = json.loads(Path(schema_path).read_text())
    return errors(report, schema, schema)


def test_today_report_matches_its_schema(tmp_path):
    report = run_json(tmp_path, "today")
    assert not check(SCHEMAS / "today.json", report), "\n".join(check(SCHEMAS / "today.json", report))


def write_demo(home):
    subprocess.run(
        [sys.executable, "-m", "tokenscope", "demo", "--out", str(home), "--seed", "7"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )


def test_today_report_on_demo_data_matches_its_schema(tmp_path):
    home = tmp_path / "home"
    write_demo(home)
    report = run_json(home, "today")
    # A populated report is the case the schema has to describe: the empty one
    # leaves every array empty.
    assert report["calls"] > 0
    problems = check(SCHEMAS / "today.json", report)
    assert not problems, "\n".join(problems)


def write_unknown_usage_call(home, started_at):
    """One successful call whose usage the provider never reported."""
    db = home / "tokenscope" / "ledger.sqlite3"
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db)
    conn.executescript(core.SCHEMA)
    conn.execute(
        "INSERT INTO requests (event_id, request_id, kind, outcome, session_id,"
        " provider, model, api_mode, started_at)"
        " VALUES ('e1', 'r1', 'main', 'success', 's1', 'anthropic', 'claude',"
        " 'messages', ?)",
        (started_at,),
    )
    conn.commit()
    conn.close()


def test_profile_report_on_demo_data_matches_its_schema(tmp_path):
    home = tmp_path / "home"
    write_demo(home)
    report = run_json(home, "profile")
    assert report["mode"] == "aggregate" and report["calls"] > 0
    assert report["consumers"]["tools"] and report["outcomes"]["available"]
    problems = check(SCHEMAS / "profile.json", report)
    assert not problems, "\n".join(problems)


def test_profile_report_on_an_empty_ledger_matches_its_schema(tmp_path):
    # A missing ledger is a CLI error. Create the tables without inserting calls.
    db = tmp_path / "tokenscope" / "ledger.sqlite3"
    db.parent.mkdir()
    with closing(sqlite3.connect(db)) as conn:
        conn.executescript(core.SCHEMA)
    report = run_json(tmp_path, "profile")
    assert report["usage"]["empty_window"] and report["weighted"] == 0
    assert not report["outcomes"]["available"]
    problems = check(SCHEMAS / "profile.json", report)
    assert not problems, "\n".join(problems)


def test_profile_allows_unknown_usage(tmp_path):
    write_unknown_usage_call(tmp_path, time.time() - 60)
    report = run_json(tmp_path, "profile")
    assert report["usage"]["unknown_usage_calls"] == 1
    assert report["weighted"] is None and report["usage"]["input_tokens"] is None
    problems = check(SCHEMAS / "profile.json", report)
    assert not problems, "\n".join(problems)


def test_today_allows_an_unknown_total_when_every_call_has_no_usage(tmp_path):
    """`summary.build` returns `weighted: None` when no call reported usage."""
    home = tmp_path / "home"
    write_unknown_usage_call(home, time.time() - 60)
    report = run_json(home, "today")
    assert report["calls"] == 1 and report["unknown_usage_calls"] == 1
    assert report["weighted"] is None
    problems = check(SCHEMAS / "today.json", report)
    assert not problems, "\n".join(problems)


def test_today_allows_a_fractional_route_limit(tmp_path):
    """`limits.json` accepts any positive number, and the report passes it on."""
    home = tmp_path / "home"
    write_demo(home)
    route = sorted(run_json(home, "today")["windows"])[0]
    (home / "tokenscope").mkdir(parents=True, exist_ok=True)
    (home / "tokenscope" / "limits.json").write_text(
        json.dumps({"routes": {route: {"5h": 1000.5}}}), encoding="utf-8"
    )
    report = run_json(home, "today")
    assert report["windows"][route]["5h"]["limit"] == 1000.5
    problems = check(SCHEMAS / "today.json", report)
    assert not problems, "\n".join(problems)


def test_waste_report_matches_its_schema(tmp_path):
    report = run_json(tmp_path, "waste")
    problems = check(SCHEMAS / "waste.json", report)
    assert not problems, "\n".join(problems)


def test_waste_report_on_demo_data_matches_its_schema(tmp_path):
    home = tmp_path / "home"
    write_demo(home)
    report = run_json(home, "waste")
    assert report["findings"], "demo data should produce at least one waste finding"
    problems = check(SCHEMAS / "waste.json", report)
    assert not problems, "\n".join(problems)


def test_week_empty_ledger_matches_its_schema(tmp_path):
    report = run_json(tmp_path, "week")
    assert report["days"] == 7 and report["calendar"] is False
    assert report["calls"] == 0 and report["weighted"] == 0
    problems = check(SCHEMAS / "week.json", report)
    assert not problems, "\n".join(problems)


def test_week_demo_matches_its_schema(tmp_path):
    home = tmp_path / "home"
    write_demo(home)
    report = run_json(home, "week")
    assert report["calls"] > 0 and report["by_model"] and report["windows"]
    problems = check(SCHEMAS / "week.json", report)
    assert not problems, "\n".join(problems)


def test_week_unknown_usage_is_not_zero(tmp_path):
    home = tmp_path / "home"
    # A call outside today's rolling window still belongs to this week.
    write_unknown_usage_call(home, time.time() - 3 * 86400)
    report = run_json(home, "week")
    assert report["calls"] == report["unknown_usage_calls"] == 1
    assert report["weighted"] is None and report["change_pct"] is None
    problems = check(SCHEMAS / "week.json", report)
    assert not problems, "\n".join(problems)


def test_composition_on_demo_data_matches_its_schema(tmp_path):
    home = tmp_path / "home"
    write_demo(home)
    report = run_json(home, "composition")
    (source,) = report["sources"]
    assert source["components"]["parts"] and source["cache_breaks"]["breaks"] and source["growth"]["top"]
    assert source["never_used"] is None and source["support"]["never_used"]["reason"]
    problems = check(SCHEMAS / "composition.json", report)
    assert not problems, "\n".join(problems)


def test_composition_without_calls_or_usage_matches_its_schema(tmp_path):
    empty, unknown = tmp_path / "empty", tmp_path / "unknown"
    core.connect_writer(empty / "tokenscope" / "ledger.sqlite3").close()
    write_unknown_usage_call(unknown, time.time() - 60)
    assert run_json(empty, "composition")["sources"] == []
    report = run_json(unknown, "composition")
    assert report["sources"][0]["measured"]["input_tokens"] is None
    for doc in (run_json(empty, "composition"), report):
        problems = check(SCHEMAS / "composition.json", doc)
        assert not problems, "\n".join(problems)


def test_tools_report_empty_ledger_matches_its_schema(tmp_path):
    report = run_json(tmp_path, "tools")
    assert report["tool_results"] == 0 and report["tools"] == []
    problems = check(SCHEMAS / "tools.json", report)
    assert not problems, "\n".join(problems)


def test_tools_report_on_demo_data_matches_its_schema(tmp_path):
    home = tmp_path / "home"
    write_demo(home)
    report = run_json(home, "tools")
    assert report["tool_results"] > 0 and report["tools"] and report["terminal_families"]
    problems = check(SCHEMAS / "tools.json", report)
    assert not problems, "\n".join(problems)


def test_round_trips_are_opt_in_and_match_the_schema(tmp_path):
    home = tmp_path / "home"
    write_demo(home)
    assert "round_trips" not in run_json(home, "tools")
    report = run_json(home, "tools", "--round-trips")
    trips = report["round_trips"]
    assert trips["exposure"]["tokens"] <= trips["exposure"]["input_tokens"]
    assert not [k for k in trips if k.startswith("_")]
    problems = check(SCHEMAS / "tools.json", report)
    assert not problems, "\n".join(problems)


def test_models_report_empty_ledger_matches_its_schema(tmp_path):
    report = run_json(tmp_path, "models")
    assert report["calls"] == 0 and report["weighted"] is None and report["models"] == []
    problems = check(SCHEMAS / "models.json", report)
    assert not problems, "\n".join(problems)


def test_models_report_on_demo_data_matches_its_schema(tmp_path):
    home = tmp_path / "home"
    write_demo(home)
    report = run_json(home, "models")
    assert report["calls"] > 0 and report["models"]
    problems = check(SCHEMAS / "models.json", report)
    assert not problems, "\n".join(problems)


def test_models_allows_unknown_usage(tmp_path):
    home = tmp_path / "home"
    write_unknown_usage_call(home, time.time() - 60)
    report = run_json(home, "models")
    assert report["calls"] == 1 and report["weighted"] is None
    assert report["models"][0]["input_tokens"] is None
    problems = check(SCHEMAS / "models.json", report)
    assert not problems, "\n".join(problems)


def test_sessions_report_empty_ledger_matches_its_schema(tmp_path):
    report = run_json(tmp_path, "sessions")
    assert report["total_sessions"] == 0 and report["sessions"] == []
    problems = check(SCHEMAS / "sessions.json", report)
    assert not problems, "\n".join(problems)


def test_sessions_report_on_demo_data_matches_its_schema(tmp_path):
    home = tmp_path / "home"
    write_demo(home)
    report = run_json(home, "sessions")
    assert report["total_sessions"] > 0 and report["sessions"]
    problems = check(SCHEMAS / "sessions.json", report)
    assert not problems, "\n".join(problems)


def test_outcomes_report_on_demo_data_matches_its_schema(tmp_path):
    home = tmp_path / "home"
    write_demo(home)
    report = run_json(home, "outcomes")
    assert report["tasks"] > 0 and report["joined"] > 0
    problems = check(SCHEMAS / "outcomes.json", report)
    assert not problems, "\n".join(problems)


def test_reports_on_result_files_match_their_schemas(tmp_path):
    home = tmp_path / "home"
    write_demo(home)
    store = home / "tokenscope" / "outcomes.jsonl"
    results = tmp_path / "results.jsonl"
    results.write_bytes(store.read_bytes())
    store.unlink()  # so nothing can come from the store
    for name, *args in (("outcomes",), ("outcomes", "--baseline", str(results), "--group-by", "model"), ("profile",)):
        report = run_json(home, name, "--results", str(results), *args)
        problems = check(SCHEMAS / f"{name}.json", report)
        assert not problems, f"{name} {args}: " + "\n".join(problems)


def test_check_report_pass_and_breach_match_its_schema(tmp_path):
    home = tmp_path / "home"
    write_demo(home)
    ok_report = run_json(home, "check", "--max-day", "999999999")
    assert ok_report["exit_code"] == 0 and ok_report["counts"]["ok"] == 1
    assert not check(SCHEMAS / "check.json", ok_report)

    fail_report = run_json(home, "check", "--max-day", "1")
    assert fail_report["exit_code"] == 1 and fail_report["counts"]["breach"] == 1
    assert not check(SCHEMAS / "check.json", fail_report)


def test_health_report_on_demo_data_matches_its_schema(tmp_path):
    home = tmp_path / "home"
    write_demo(home)
    report = run_json(home, "health")
    assert report["ledgers"] and report["capabilities"]
    problems = check(SCHEMAS / "health.json", report)
    assert not problems, "\n".join(problems)


def test_session_report_on_demo_data_matches_its_schema(tmp_path):
    home = tmp_path / "home"
    write_demo(home)
    listed = run_json(home, "sessions")["sessions"]
    for session in listed[:3]:
        report = run_json(home, "session", session["session"])
        assert report["session"]["calls"] == session["calls"] > 0 and report["compared_with"] is None
        assert report["session"]["growth"]["jumps"]
        problems = check(SCHEMAS / "session.json", report)
        assert not problems, "\n".join(problems)
    report = run_json(home, "session", "latest", "--compare", listed[0]["session"])
    assert report["compared_with"]["session"] == listed[0]["session"]
    problems = check(SCHEMAS / "session.json", report)
    assert not problems, "\n".join(problems)


def test_session_allows_unknown_usage(tmp_path):
    write_unknown_usage_call(tmp_path, time.time())
    report = run_json(tmp_path, "session", "latest")
    problems = check(SCHEMAS / "session.json", report)
    assert not problems, "\n".join(problems)
    session = report["session"]
    assert session["weighted"] is None and session["weighted_unknown_rows"] == session["calls"] == 1
    assert {c["tokens"] for c in session["counters"].values()} == {None}


@pytest.mark.docs
def test_the_dashboard_api_page_names_every_field_a_route_returns(tmp_path):
    from tokenscope import dashboard_data, demo

    demo.generate(tmp_path, days=1, end=time.time(), anchor="--anchor now")
    page = (ROOT / "docs" / "dashboard-v2-api.md").read_text(encoding="utf-8")
    routes = dict(trust=dashboard_data.data_trust, overview=dashboard_data.overview, tools=dashboard_data.tools,
                  waste=dashboard_data.waste, context=dashboard_data.context, windows=dashboard_data.windows,
                  models=dashboard_data.models, sessions=dashboard_data.sessions, trend=dashboard_data.trend,
                  anomalies=dashboard_data.anomalies_report, optimise=dashboard_data.optimise,
                  recommendations=dashboard_data.recommendations, health=dashboard_data.data_health)
    common = page.split("| Route | Shape |")[0]  # status and scope are said once, for all routes
    for route, build in routes.items():
        row = next(line for line in page.splitlines() if line.startswith((f"| `/{route}`", f"| `/{route}?days`")))
        missing = [key for key in build(tmp_path) if not re.search(rf"\b{key}\b", row + common)]
        assert not missing, f"/{route}: {missing}"
