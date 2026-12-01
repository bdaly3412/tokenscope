"""Renders the plugin inside the real (isolated) Hermes dashboard with Playwright.

ok / missing / empty come from the real backend + real tokenscope.core. partial / unavailable / error are
produced by running the backend's own ``normalize`` and feeding the payload through a route intercept
(those states cannot be produced by a real ledger). Set TOKENSCOPE_EVIDENCE=1 to keep full-resolution
screenshots in tests/test_dashboard_evidence/. Needs `playwright` + a Chromium it can launch.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import types
from pathlib import Path

import pytest

from test_dashboard_integration import HOST, dashboard  # noqa: F401  (fixture re-export)
from test_dashboard_support import DASHBOARD, core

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
  document.querySelectorAll('.ts-page :is(p, dt, dd, th, td, li, h1, h2, button, code, strong, span.ts-name)').forEach(el => {
    if (!el.textContent.trim() || !el.offsetParent) return;
    const bg = bgOf(el); let fg = rgba(getComputedStyle(el).color);
    fg = fg.slice(0,3).map((v,i) => v*fg[3] + bg[i]*(1-fg[3]));
    const a = lum(fg), b = lum(bg);
    out.push({cls: el.className || el.tagName, text: el.textContent.slice(0,24), ratio: (Math.max(a,b)+.05)/(Math.min(a,b)+.05)});
  });
  return out;
}"""


def partial_payload():
    spec = importlib.util.spec_from_file_location("ts_api_render", DASHBOARD / "plugin_api.py")
    hc = types.ModuleType("hermes_constants")
    hc.get_hermes_home = lambda: Path(".")
    sys.modules.setdefault("hermes_constants", hc)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    raw = {"requests": 12, "input_tokens": 90_000, "output_tokens": 7_500,  # cached_input_tokens deliberately absent
           "coverage": {"with_usage": 9, "without_usage": 3, "failed": 1, "auxiliary": 2, "scope": "observed_hermes_completions",
                        "account_complete": False, "attribution": {"explicit": 6, "inferred": 4, "unallocated": 2}},
           "tasks": [{"task_id": "explicit-task", "attribution": "explicit", "requests": 6, "input_tokens": 60_000, "output_tokens": 5_000},
                     {"task_id": "session:s-1", "attribution": "inferred", "requests": 4, "input_tokens": 30_000, "output_tokens": 2_500}]}
    out, issues = mod.normalize(raw)
    return {"status": "partial", "summary": out, "issues": issues, "ledger": mod.LEDGER_REL}


def shot(page, name, width):
    if KEEP:
        EVIDENCE.mkdir(exist_ok=True)
        # The host scrolls an inner <main>, so full_page would only capture the viewport: shoot the page block.
        page.locator(".ts-page").screenshot(path=str(EVIDENCE / f"{name}-{width}.png"))
        page.screenshot(path=str(EVIDENCE / f"{name}-{width}-viewport.png"))


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


def open_page(browser, base, size, mock=None):
    ctx = browser.new_context(viewport={"width": size[0], "height": size[1]})
    page = ctx.new_page()
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    if mock is not None:
        page.route("**/api/plugins/tokenscope/summary*", lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps(mock)))
    page.goto(base + "/tokenscope")
    page.wait_for_selector(".ts-page h1")
    page.wait_for_function("!document.querySelector('.ts-page').matches('[aria-busy=true]')")
    # Host telemetry-consent banner (throwaway home only); it wraps badly at 390 and would cover the page.
    if page.get_by_role("button", name="No thanks").count():
        page.get_by_role("button", name="No thanks").click()
    return ctx, page, problems


def assert_sane(page, problems, width):
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), f"horizontal scroll at {width}"
    # Only the task table may scroll sideways, and only inside its own region.
    stray = page.evaluate("""() => [...document.querySelectorAll('.ts-page *')].filter(e => !e.closest('.ts-scroll') && !e.closest('.sr-only') &&
        getComputedStyle(e).position !== 'absolute' && e.getBoundingClientRect().right > window.innerWidth + 1).map(e => e.className || e.tagName)""")
    assert stray == [], stray
    bad = [c for c in page.evaluate(CONTRAST_JS) if c["ratio"] < 4.5]
    assert not bad, bad[:5]
    assert [p for p in problems if "favicon" not in p.lower()] == []


@pytest.mark.parametrize("width", SIZES)
def test_ok_state(dashboard, browser, width):
    ctx, page, problems = open_page(browser, dashboard["base"], SIZES[width])
    want = core.summary(dashboard["home"] / "tokenscope" / "ledger.sqlite3")
    text = page.inner_text(".ts-page")
    assert f"{want['input_tokens'] + want['output_tokens']:,}" in text  # focal figure is the real total
    assert "Not an account total" in text and "billing-refactor" in text and "Unallocated requests" in text
    assert page.locator("nav a[href='/tokenscope']").count() >= 1 or page.locator("a[href='/tokenscope']").count() >= 1
    page.locator(".ts-sort", has_text="Output tokens").click()
    assert page.locator("th[aria-sort='descending']").inner_text().startswith("Output")
    shot(page, "ok", width)
    assert_sane(page, problems, width)
    ctx.close()


@pytest.mark.parametrize("width", ["1440", "390"])
def test_partial_state(dashboard, browser, width):
    ctx, page, problems = open_page(browser, dashboard["base"], SIZES[width], mock=partial_payload())
    text = page.inner_text(".ts-page")
    assert "Partial data" in text and "cached_input_tokens is missing" in text
    assert page.locator(".ts-facts .ts-na").count() >= 1  # unreported value shown as a dash, not 0
    shot(page, "partial", width)
    assert_sane(page, problems, width)
    ctx.close()


@pytest.mark.parametrize("status,title", [("unavailable", "not importable"), ("error", "could not be summarised")])
def test_unavailable_and_error_states(dashboard, browser, status, title):
    mock = {"status": status, "summary": None, "issues": ["x"], "ledger": "tokenscope/ledger.sqlite3"}
    ctx, page, problems = open_page(browser, dashboard["base"], SIZES["1024"], mock=mock)
    assert title in page.inner_text(".ts-page")
    shot(page, status, "1024")
    assert_sane(page, problems, "1024")
    ctx.close()


@pytest.mark.parametrize("state", ["missing", "empty"])
def test_missing_and_empty_states(dashboard, browser, state):
    base, home = dashboard["base"], dashboard["home"]
    live, hold = home / "tokenscope", home / "tokenscope.held"
    live.rename(hold)
    try:
        if state == "empty":
            core.connect_writer(live / "ledger.sqlite3").close()
        ctx, page, problems = open_page(browser, base, SIZES["1024"])
        text = page.inner_text(".ts-page")
        assert ("No ledger yet" if state == "missing" else "Ledger is empty") in text
        assert "0" not in page.inner_text(".ts-page h2") and page.locator(".ts-big").count() == 0  # no zero-filled totals
        shot(page, state, "1024")
        assert_sane(page, problems, "1024")
        ctx.close()
    finally:
        if live.exists():
            import shutil
            shutil.rmtree(live)
        hold.rename(live)


@pytest.mark.parametrize("theme", ["Ros", "Mono", "Cyberpunk"])
def test_other_host_themes(dashboard, browser, theme):
    # Through the host's own theme switcher (this persists only to the throwaway home's config).
    ctx, page, problems = open_page(browser, dashboard["base"], SIZES["1440"])
    page.get_by_role("button", name="Switch theme").click()
    page.get_by_text(theme, exact=False).first.click()
    page.wait_for_timeout(400)
    shot(page, f"ok-theme-{theme.lower()}", "1440")
    assert_sane(page, problems, "1440")
    ctx.close()
