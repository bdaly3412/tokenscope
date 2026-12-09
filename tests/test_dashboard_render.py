"""Renders the v2 tab inside the real (isolated) Hermes dashboard with Playwright.

The host, its auth, theme and the plugin assets are real. The v2 JSON routes are fed by a route intercept with invented
payloads in the shape of docs/dashboard-v2-api.md (the backend itself is covered by test_dashboard_v2.py), so every
state -- ok, empty, unavailable, error, unreachable, limit known/unknown -- can be produced on demand. One test hits
the real routes unmocked. Set TOKENSCOPE_EVIDENCE=1 to keep screenshots in tests/test_dashboard_evidence/ (fixture data only).
Needs `playwright` + a Chromium it can launch.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path

import pytest

from test_dashboard_integration import HOST, dashboard  # noqa: F401  (fixture re-export)

sync_api = pytest.importorskip("playwright.sync_api")
pytestmark = pytest.mark.skipif(HOST is None, reason="no Hermes checkout / interpreter with host dependencies")

EVIDENCE = Path(__file__).with_name("test_dashboard_evidence")
SIZES = {"1440": (1440, 900), "1024": (1024, 800), "768": (768, 900), "390": (390, 844)}
KEEP = os.environ.get("TOKENSCOPE_EVIDENCE") == "1"

CONTRAST_JS = """() => {
  const cv = document.createElement('canvas').getContext('2d', {willReadFrequently: true});
  const rgba = s => { cv.clearRect(0,0,1,1); cv.fillStyle = '#000'; cv.fillStyle = s; cv.fillRect(0,0,1,1); const d = cv.getImageData(0,0,1,1).data; return [d[0], d[1], d[2], d[3]/255]; };
  const lum = c => { const [r,g,b] = c.map(v => { v/=255; return v<=.03928 ? v/12.92 : ((v+.055)/1.055)**2.4; }); return .2126*r+.7152*g+.0722*b; };
  const bgOf = el => { for (let e = el; e; e = e.parentElement) { const c = rgba(getComputedStyle(e).backgroundColor); if (c[3] > .5) return c; } return [0,0,0,1]; };
  const out = [];
  document.querySelectorAll('.ts-page :is(p, dt, dd, th, td, h1, h2, h3, button, summary, .ts-tag, .ts-conf)').forEach(el => {
    if (!el.textContent.trim() || !el.offsetParent || el.closest('.ts-sr')) return;
    const bg = bgOf(el); let fg = rgba(getComputedStyle(el).color);
    fg = fg.slice(0,3).map((v,i) => v*fg[3] + bg[i]*(1-fg[3]));
    const a = lum(fg), b = lum(bg);
    out.push({cls: el.className || el.tagName, text: el.textContent.slice(0,24), ratio: (Math.max(a,b)+.05)/(Math.min(a,b)+.05)});
  });
  return out;
}"""

PERIOD = {"calls": 357, "weighted": 5_434_511, "prev_weighted": 2_439_363, "change_pct": 123,
          "by_model": [["model-a", 61], ["model-b", 23], ["model-c", 15]],
          "by_profile": [["default", 49], ["coder", 37], ["reviewer", 6]],
          "by_project": [["no project (home folder)", 4_275_242], ["project-x", 726_671], ["project-y", 112_953]]}
NO_LIMIT = {"limit": "unknown", "pct_of_limit": "unknown", "background_budget_pct": "unknown"}
OK = {
    "overview": {"status": "ok", "label": "proxy, not billing", "week_days": 7, "today": PERIOD,
                 "week": {**PERIOD, "calls": 4776, "weighted": 112_664_445, "prev_weighted": None, "change_pct": None}},
    "recommendations": {"status": "ok", "days": 7, "label": "proxy, not billing", "note": "rule-based from measured data; no savings are promised",
                        "recommendations": [
                            {"rank": 1, "title": "Most usage comes from chats opened in the home folder", "confidence": "measured",
                             "evidence": {"home_folder_share_pct": 87, "weighted_units": 98_038_016, "label": "proxy, not billing"},
                             "action": "Open chats inside the project folder so context and tools stay scoped to it."},
                            {"rank": 2, "title": "One tool dominates re-read context", "confidence": "estimate",
                             "evidence": {"tool": "terminal", "reread_tokens": 76_188_565, "share_pct": 59, "upper_bound": True},
                             "action": "Ask this tool for narrower results, or move its output out of the chat."},
                            {"rank": 3, "title": "Chats left idle had to rebuild their cache", "confidence": "measured",
                             "evidence": {"rebuilds": 20, "cache_write_tokens": 4_910_451, "worst_gap": ">1h"},
                             "action": "Hand off or batch the work so a session is not left idle past the cache lifetime."}]},
    "context": {"status": "handoff soon", "context_tokens": 127_000, "cap": 160_000, "pct": 79, "session": "f90963eb", "profile": "coder"},
    "tools": {"status": "ok", "days": 7, "note": "result tokens = chars/4 (estimate)", "terminal_note": "family = first command word only",
              "tool_results": 4396, "bounded_results": 50, "cce_calls": 2, "cce_calls_terminal": 2, "cce_calls_mcp": 0,
              "tools": [{"tool": "terminal", "calls": 2335, "result_tokens": 1_787_830, "reread_tokens": 76_188_565, "max_result_tokens": 13_204, "upper_bound_calls": 2309, "upper_bound": True},
                        {"tool": "read_file", "calls": 291, "result_tokens": 672_700, "reread_tokens": 3_100_000, "max_result_tokens": 9000, "upper_bound_calls": 0, "upper_bound": False}],
              "terminal_families": [{"family": "cat", "calls": 262, "result_tokens": 565_624, "reread_tokens": 26_702_217, "upper_bound_calls": 262, "upper_bound": True}]},
    "waste": {"status": "ok", "days": 7, "heuristic_note": "unreferenced results are a heuristic", "estimate_note": "tokens are chars/4 or ledger counts: estimates",
              "findings": [{"what": "idle gap cache rebuilds", "kind": "idle_gap_cache_rebuilds", "count": 20, "tokens": 4_910_451, "worst": ">1h", "heuristic": False,
                            "fix": "hand off / batch work so the session does not sit idle past the cache lifetime"},
                           {"what": "unreferenced large results", "kind": "unreferenced", "count": 3, "tokens": 90_000, "worst": "read_file", "heuristic": True,
                            "fix": "limit output before it enters context"}]},
    "windows": {"status": "ok", "label": "proxy, not billing", "interactive_reserve": 0.25, "note": "x",
                "routes": {"route-with-limit": {"5h": {"used": 3_000_000, "peak_in_data": 9_000_000, "limit": 10_000_000, "pct_of_limit": 30, "background_budget_pct": 45},
                                                "week": {"used": 60_000_000, "peak_in_data": 60_000_000, "limit": 100_000_000, "pct_of_limit": 60, "background_budget_pct": 15}},
                           "route-no-limit": {"5h": {"used": 73_677, "peak_in_data": 374_008, **NO_LIMIT},
                                              "week": {"used": 950_289, "peak_in_data": 950_289, **NO_LIMIT}}}},
}
ROUTES = list(OK)


def payloads(**over):
    out = copy.deepcopy(OK)
    out.update(over)
    return out


def shot(page, name, width):
    if KEEP:
        EVIDENCE.mkdir(exist_ok=True)
        page.locator(".ts-page").screenshot(path=str(EVIDENCE / f"v2-{name}-{width}.png"))


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


def _answer(payload):
    body = json.dumps(payload)
    return lambda route, _request=None: route.fulfill(status=200, content_type="application/json", body=body)


def open_page(browser, base, size, data=None, fail=()):
    """data: {route: payload} intercepts those routes (None = real backend). fail: routes answered with HTTP 500."""
    ctx = browser.new_context(viewport={"width": size[0], "height": size[1]})
    page = ctx.new_page()
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    for route in ROUTES:
        if route in fail:
            page.route(f"**/api/plugins/tokenscope/{route}*", lambda r: r.fulfill(status=500, body="{}"))
        elif data is not None:
            page.route(f"**/api/plugins/tokenscope/{route}*", _answer(data[route]))
    page.goto(base + "/tokenscope")
    page.wait_for_selector(".ts-page h1")
    page.wait_for_function("!document.querySelector('.ts-page').matches('[aria-busy=true]')")
    if page.get_by_role("button", name="No thanks").count():  # host telemetry banner (throwaway home only)
        page.get_by_role("button", name="No thanks").click()
    return ctx, page, problems


def assert_sane(page, problems, width, ignore=()):
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), f"horizontal scroll at {width}"
    stray = page.evaluate("""() => [...document.querySelectorAll('.ts-page *')].filter(e => !e.closest('.ts-scroll') &&
        getComputedStyle(e).position !== 'absolute' && e.getBoundingClientRect().right > window.innerWidth + 1).map(e => e.className || e.tagName)""")
    assert stray == [], stray
    bad = [c for c in page.evaluate(CONTRAST_JS) if c["ratio"] < 4.5]
    assert not bad, bad[:5]
    assert [p for p in problems if "favicon" not in p.lower() and not any(i in p for i in ignore)] == []


@pytest.mark.parametrize("width", SIZES)
def test_ok_state(dashboard, browser, width):
    ctx, page, problems = open_page(browser, dashboard["base"], SIZES[width], OK)
    text = page.inner_text(".ts-page")
    # answer first: recommendation #1 title, its evidence, badges
    assert page.locator(".ts-first-title").inner_text().endswith("opened in the home folder")
    assert "87%" in text and "Measured" in text and "Estimate" in text and "Do this:" in text
    assert page.locator(".ts-rest li").count() == 2  # ranks 2 and 3
    assert "≤" in page.locator(".ts-rest").inner_text()  # upper-bound re-read is marked
    # context meter: status word, profile, numbers, accessible meter
    assert "79%" in text and "Hand off soon" in text and "coder" in text and "127,000 of 160,000 tokens" in text
    assert page.locator("[role=meter][aria-label='Context used in the latest chat']").get_attribute("aria-valuenow") == "79"
    # usage (today), proxy label, change vs previous
    assert "357" in text and "5.4M" in text and "proxy, not billing" in text and "+123% vs yesterday" in text
    assert "no project (home folder)" in text
    # tools, terminal split, CCE stat; waste; windows
    assert "CCE calls: 2" in text and "Terminal, by command" in text and "Re-read" in text
    assert "Idle gap cache rebuilds" in text and "heuristic" in text and "Fix:" in text
    assert "Limit unknown." in text and "25% is reserved for interactive use" in text
    assert page.locator("[role=meter]").count() == 3  # context + the two windows that have a limit
    assert "$" not in text and "saving" not in text.lower().replace("no savings are promised", "")
    shot(page, "ok", width)
    assert_sane(page, problems, width)
    ctx.close()


def test_week_toggle(dashboard, browser):
    ctx, page, problems = open_page(browser, dashboard["base"], SIZES["1440"], OK)
    assert page.get_by_role("button", name="Today").get_attribute("aria-pressed") == "true"
    page.get_by_role("button", name="This week").click()
    assert page.get_by_role("button", name="This week").get_attribute("aria-pressed") == "true"
    text = page.inner_text(".ts-page")
    assert "4,776" in text and "112.7M" in text and "No earlier data to compare" in text
    page.get_by_role("button", name="Today").focus()
    page.keyboard.press("Tab")
    assert page.evaluate("document.activeElement.textContent") == "This week"  # native buttons: keyboard reachable
    assert_sane(page, problems, "1440")
    ctx.close()


@pytest.mark.parametrize("status,words", [("unavailable", "not installed where the dashboard runs"), ("error", "could not be computed")])
@pytest.mark.parametrize("width", ["1440", "390"])
def test_unavailable_and_error_states(dashboard, browser, width, status, words):
    data = {r: {"status": status, "issues": ["x raised ValueError"]} for r in ROUTES}
    ctx, page, problems = open_page(browser, dashboard["base"], SIZES[width], data)
    text = page.inner_text(".ts-page")
    assert text.count(words) >= 6 and "What to do first" in text
    assert page.locator("[role=meter]").count() == 0  # no invented figures
    shot(page, status, width)
    assert_sane(page, problems, width)
    ctx.close()


def test_unreachable_api(dashboard, browser):
    ctx, page, problems = open_page(browser, dashboard["base"], SIZES["390"], OK, fail=ROUTES)
    assert page.inner_text(".ts-page").count("Could not reach the dashboard") == 6
    assert_sane(page, problems, "390", ignore=("500",))  # the failed requests are the point of the test
    ctx.close()


@pytest.mark.parametrize("width", ["1440", "390"])
def test_empty_state(dashboard, browser, width):
    empty = payloads(
        overview={**OK["overview"], "today": {**PERIOD, "calls": 0}, "week": {**PERIOD, "calls": 0}},
        recommendations={**OK["recommendations"], "recommendations": []},
        context={"status": "unknown", "context_tokens": None, "cap": 160_000, "pct": None, "session": None, "profile": None},
        tools={**OK["tools"], "tool_results": 0, "tools": [], "terminal_families": []},
        waste={**OK["waste"], "findings": []}, windows={**OK["windows"], "routes": {}})
    ctx, page, problems = open_page(browser, dashboard["base"], SIZES[width], empty)
    text = page.inner_text(".ts-page")
    for s in ("No change is suggested", "Not measured yet", "No model calls recorded today yet", "No tool results recorded",
              "No waste patterns found", "No routes with recorded usage"):
        assert s in text, s
    assert "Unknown" in text and page.locator("[role=meter]").get_attribute("aria-valuenow") is None  # unknown is not 0%
    shot(page, "empty", width)
    assert_sane(page, problems, width)
    ctx.close()


def test_limit_known_shows_percent_and_reserve(dashboard, browser):
    ctx, page, problems = open_page(browser, dashboard["base"], SIZES["1024"], OK)
    text = page.inner_text(".ts-page")
    assert "3M of 10M (30%)" in text and "60M of 100M (60%)" in text and "background work may use up to 45%" in text
    assert page.locator("[role=meter][aria-label='Last 5 hours used']").first.get_attribute("aria-valuenow") == "30"
    ctx.close()


@pytest.mark.parametrize("status,label,pct,tokens", [("handoff now", "Hand off now", 95, 152_000), ("ok", "OK", 20, 32_000)])
def test_context_statuses(dashboard, browser, status, label, pct, tokens):
    data = payloads(context={**OK["context"], "status": status, "pct": pct, "context_tokens": tokens})
    ctx, page, problems = open_page(browser, dashboard["base"], SIZES["1440"], data)
    assert label in page.locator(".ts-ctx-sec").inner_text()
    assert_sane(page, problems, "1440")
    ctx.close()


def test_real_routes_unmocked(dashboard, browser):
    """The isolated host's throwaway home has no v2 data; whatever the real backend answers must render without errors."""
    ctx, page, problems = open_page(browser, dashboard["base"], SIZES["1440"])
    text = page.inner_text(".ts-page")
    assert "Could not reach the dashboard" not in text and "What to do first" in text
    assert_sane(page, problems, "1440")
    ctx.close()


@pytest.mark.parametrize("theme", ["Ros", "Mono", "Cyberpunk"])
def test_other_host_themes(dashboard, browser, theme):
    ctx, page, problems = open_page(browser, dashboard["base"], SIZES["1440"], OK)
    page.get_by_role("button", name="Switch theme").click()
    page.get_by_text(theme, exact=False).first.click()
    page.wait_for_timeout(400)
    shot(page, f"theme-{theme.lower()}", "1440")
    assert_sane(page, problems, "1440")
    ctx.close()
