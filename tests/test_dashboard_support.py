"""Shared helpers for the dashboard tests (no tests here).

Ledgers are built with the real ``tokenscope.core`` writer from invented, sanitized hook payloads:
synthetic ids, no prompts, no real paths. Contract-violating summaries are injected as fakes.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DASHBOARD = REPO / "dashboard"
AGENT = Path(os.environ.get("HERMES_AGENT_DIR", Path.home() / "AppData/Local/hermes/hermes-agent"))
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from tokenscope import core  # noqa: E402


def _usage(fresh, out, read=0, write=0, reasoning=0):
    return {"input_tokens": fresh, "output_tokens": out, "cache_read_tokens": read,
            "cache_write_tokens": write, "reasoning_tokens": reasoning, "prompt_tokens": fresh + read + write}


# (task or None, session, requests, usage|None) -- invented.
FIXTURE = [
    ("billing-refactor", "s-a1", 6, _usage(48_000, 3_900, 212_000, 9_500, 1_100)),
    ("billing-refactor", "s-a2", 3, _usage(21_000, 2_100, 88_000, 4_000, 600)),
    ("flaky-test-triage", "s-b1", 4, _usage(30_500, 2_800, 70_500, 0, 0)),
    (None, "s-c1", 2, _usage(9_200, 1_700, 0, 0, 0)),     # inferred: session only
    (None, None, 1, _usage(1_800, 240, 0, 0, 0)),          # unallocated
    (None, "s-d1", 2, None),                                # observed, no usage reported
]


# Every request reports usage: the composition bar may be drawn.
FIXTURE_COMPLETE = [r for r in FIXTURE if r[3] is not None]

# Zero vs unknown vs partial, per task (optional 5th item is the hook; a failed attempt carries no usage).
FIXTURE_EDGE = [
    ("all-zero", "s-z", 2, _usage(0, 0, 0, 0, 0)),                      # complete: a real zero
    ("never-reported", "s-u", 2, None),                                 # unknown
    ("with-failed-attempt", "s-p", 3, _usage(1_000, 100, 500, 0, 0)),
    ("with-failed-attempt", "s-p", 1, None, "api_request_error"),       # partial: 3 of 4 reported
]


def make_ledger(home: Path, fixture=FIXTURE) -> Path:
    db = home / "tokenscope" / "ledger.sqlite3"
    core.connect_writer(db).close()  # a ledger file exists even with no rows
    n = 0
    for task, session, count, usage, *hook in fixture:
        for _ in range(count):
            n += 1
            payload = {"api_request_id": f"req-{n}", "started_at": 1_700_000_000 + n, "ended_at": 1_700_000_001 + n,
                       "provider": "fixture-provider", "model": "fixture-model"}
            if session:
                payload.update(session_id=session, turn_id=f"turn-{session}")
            if task:
                payload["task_id"] = f"h-{task}"
            if usage:
                payload["usage"] = usage
            core.record(db, hook[0] if hook else "post_api_request", payload)
        if task:
            core.bind_task(db, f"h-{task}", task)
    return db


def snapshot(home: Path):
    """(relative path, size, mtime_ns) for everything under home/tokenscope -- detects any write."""
    base = home / "tokenscope"
    if not base.exists():
        return None
    return sorted((str(p.relative_to(base)), p.stat().st_size, p.stat().st_mtime_ns) for p in base.rglob("*"))
