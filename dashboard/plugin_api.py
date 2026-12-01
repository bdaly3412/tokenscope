"""TokenScope dashboard backend, mounted by Hermes at /api/plugins/tokenscope/.

One read-only route: GET /summary. The host's auth middleware guards every
/api/plugins/* path; nothing here is public. The ledger is always
``<profile home>/tokenscope/ledger.sqlite3`` -- no id, path or query parameter
from the request ever reaches the filesystem or the database.

The response ``status`` tells the page what it may claim:
  missing      no ledger file yet (nothing was measured; never shown as zeros)
  unavailable  tokenscope.core cannot be imported / has no summary()
  error        summary() raised
  partial      summary() answered but a counter / the task list is absent or invalid
  empty        valid ledger, zero requests recorded
  ok           every field present and consistent
"""
from __future__ import annotations

from fastapi import APIRouter

from hermes_constants import get_hermes_home

router = APIRouter()

COUNTERS = ("requests", "input_tokens", "output_tokens", "cached_input_tokens")  # the contract
OPTIONAL = ("cache_write_tokens", "reasoning_tokens")  # shown only when summary() reports them validly
COVERAGE_INTS = ("requests", "with_usage", "without_usage", "failed", "auxiliary")
MAX_TASKS = 200  # shortcut: the page has no pagination; raise with it
MAX_TEXT = 200
LEDGER_REL = "tokenscope/ledger.sqlite3"


def _count(v):
    # bool is an int subclass; True is not a token count.
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def _scalar(v):
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, (int, float)):
        return v if v == v and v not in (float("inf"), float("-inf")) else None
    if isinstance(v, str):
        return v[:MAX_TEXT]
    return None  # nested structures are dropped, not forwarded


def _task(t):
    return {str(k)[:64]: _scalar(v) for k, v in t.items() if isinstance(k, str) and _scalar(v) is not None}


def _coverage(raw):
    """What the ledger saw, so totals are never read as account totals. None when not reported."""
    c = raw.get("coverage")
    if not isinstance(c, dict):
        return None
    attr = c.get("attribution")
    return {
        **{k: _count(c.get(k)) for k in COVERAGE_INTS if k != "requests"},
        "scope": c["scope"][:MAX_TEXT] if isinstance(c.get("scope"), str) else None,
        "account_complete": c.get("account_complete") is True,
        "attribution": {k: _count(attr.get(k)) for k in ("explicit", "inferred", "unallocated")}
        if isinstance(attr, dict) else None,
    }


def normalize(raw):
    """-> (summary | None, issues). Never trusts the shape of ``raw``."""
    if not isinstance(raw, dict):
        return None, ["summary() did not return an object"]
    issues, out = [], {}
    for k in COUNTERS:
        out[k] = _count(raw.get(k))
        if out[k] is None:
            issues.append(f"{k} is " + ("missing" if k not in raw else "not a non-negative integer"))
    for k in OPTIONAL:
        out[k] = _count(raw.get(k))
    out["coverage"] = _coverage(raw)
    tasks = raw.get("tasks")
    if not isinstance(tasks, list):
        out["tasks"], out["tasks_total"] = None, None
        issues.append("tasks is " + ("missing" if "tasks" not in raw else "not a list"))
    else:
        good = [_task(t) for t in tasks if isinstance(t, dict)]
        if len(good) != len(tasks):
            issues.append(f"{len(tasks) - len(good)} task entries were not objects and were skipped")
        out["tasks_total"] = len(good)
        out["tasks"] = good[:MAX_TASKS]
        if len(good) > MAX_TASKS:
            issues.append(f"showing the first {MAX_TASKS} of {len(good)} tasks")
    # input_tokens is the whole prompt; cache read/write are parts of it. Parts larger than the whole is
    # a ledger inconsistency, so the split is withheld instead of drawn.
    i, c, w = out["input_tokens"], out["cached_input_tokens"], out["cache_write_tokens"] or 0
    if i is not None and c is not None and c + w > i:
        out["cached_input_tokens"] = out["cache_write_tokens"] = None
        issues.append("cached tokens exceed input_tokens; cache split withheld")
    return out, issues


def _reply(status, summary=None, issues=()):
    return {"status": status, "summary": summary, "issues": list(issues), "ledger": LEDGER_REL}


@router.get("/summary")
def get_summary():
    db = get_hermes_home() / "tokenscope" / "ledger.sqlite3"
    # Never create the ledger or its directory from a GET.
    if db.is_symlink() or not db.is_file():
        return _reply("missing")
    try:
        from tokenscope.core import summary
    except Exception:  # health: allow BLE001 -- any import failure means "not installed here"
        return _reply("unavailable", issues=["tokenscope.core could not be imported by the dashboard process"])
    try:
        raw = summary(db)
    except Exception as exc:  # health: allow BLE001 -- message may hold paths; class name only
        return _reply("error", issues=[f"summary() raised {type(exc).__name__}"])
    out, issues = normalize(raw)
    if out is None:
        return _reply("error", issues=issues)
    if issues:
        return _reply("partial", out, issues)
    if out["requests"] == 0 and not out["tasks"] and not any(out[k] for k in COUNTERS):
        return _reply("empty", out)
    return _reply("ok", out)
