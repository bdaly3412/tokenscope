(function () {
  "use strict";
  // TokenScope v2 tab. Plain IIFE against the host SDK: no build step, no bundled React.
  // Reads the JSON routes in docs/dashboard-v2-api.md. Every number is a proxy or an estimate and says so.
  const SDK = window.__HERMES_PLUGIN_SDK__;
  if (!SDK || !window.__HERMES_PLUGINS__) return;

  const React = SDK.React;
  const { useState, useEffect, useCallback } = SDK.hooks;
  const { Button } = SDK.components;
  const h = React.createElement;
  const API = "/api/plugins/tokenscope/";
  const DASH = "\u2014";

  const nf = new Intl.NumberFormat();
  const full = (n) => (typeof n === "number" ? nf.format(n) : DASH);
  const compact = (n) => {  // 98,600,000 -> "98.6M" (own formatter: Intl compact is locale-dependent, and K/M/B must read the same everywhere)
    if (typeof n !== "number") return DASH;
    const a = Math.abs(n), u = a >= 1e9 ? [1e9, "B"] : a >= 1e6 ? [1e6, "M"] : a >= 1e3 ? [1e3, "K"] : null;
    return u ? (Math.round((n / u[0]) * 10) / 10) + u[1] : nf.format(n);
  };
  const isNum = (v) => typeof v === "number" && isFinite(v);
  const cls = (...a) => a.filter(Boolean).join(" ");
  const cap1 = (s) => String(s).replace(/^./, (c) => c.toUpperCase());

  // ---- data ----------------------------------------------------------------------------------------------
  // phase: loading | failed (network/HTTP) | done. A payload's own `status` (error/unavailable) is handled by Async.
  function useApi(path, nonce) {
    const [s, setS] = useState({ phase: "loading", data: null, error: null });
    useEffect(() => {
      let live = true;
      setS((p) => ({ ...p, phase: "loading" }));
      // The host appends its selected profile to every call unless one is given; an empty ?profile= means "all profiles".
      SDK.fetchJSON(API + path + (path.includes("?") ? "&" : "?") + "profile=")
        .then((data) => live && setS({ phase: "done", data, error: null }))
        .catch((e) => live && setS((p) => ({ phase: "failed", data: p.data, error: String((e && e.message) || e) })));
      return () => { live = false; };
    }, [path, nonce]);
    return s;
  }

  function Note({ kind, children }) {
    return h("p", { className: "ts-note", "data-kind": kind, role: kind === "error" ? "alert" : "status" }, children);
  }

  // One place for loading / failed / unavailable / error. `children(data)` renders only for a usable payload.
  function Async({ res, children, label }) {
    const { phase, data, error } = res;
    if (phase === "failed" && !data) return h(Note, { kind: "error" }, "Could not reach the dashboard (" + error + ").");
    if (!data) return h("p", { className: "ts-loading", role: "status" }, "Loading " + label + "\u2026");
    if (data.status === "unavailable") return h(Note, { kind: "unavailable" }, "TokenScope is not installed where the dashboard runs, so this can\u2019t be read.");
    if (data.status === "error") return h(Note, { kind: "error" }, "This section could not be computed" + (data.issues && data.issues[0] ? " (" + data.issues[0] + ")" : "") + ".");
    return children(data);
  }

  function Section({ id, title, aside, children, className }) {
    return h("section", { className: cls("ts-sec", className), "aria-labelledby": "ts-" + id },
      h("header", { className: "ts-sec-head" }, h("h2", { id: "ts-" + id, className: "ts-h2" }, title), aside ? h("span", { className: "ts-aside" }, aside) : null),
      children);
  }

  // ---- What to do first ------------------------------------------------------------------------------------
  // Evidence is a loose dict: known keys get plain-English labels, unknown scalars are humanised, never dropped silently.
  const EVID = {
    home_folder_share_pct: (v) => [v + "%", "of usage is in home-folder chats"],
    weighted_units: (v) => [compact(v), "weighted units (proxy)"],
    tool: (v) => [v, "tool"],
    reread_tokens: (v) => [compact(v), "tokens re-read"],
    share_pct: (v) => [v + "%", "of all re-reads"],
    rebuilds: (v) => [full(v), "cache rebuilds"],
    cache_write_tokens: (v) => [compact(v), "tokens rewritten to cache"],
    worst_gap: (v) => [v, "longest idle gap"],
    files: (v) => [full(v), "files read repeatedly"],
    repeat_read_tokens: (v) => [compact(v), "tokens in repeat reads"],
    worst: (v) => [v, "most repeated"],
    results: (v) => [full(v), "oversized results"],
    result_tokens: (v) => [compact(v), "tokens (estimate)"],
    worst_tool: (v) => [v, "largest from"],
    context_tokens: (v) => [full(v), "tokens in the latest chat"],
    cap: (v) => [full(v), "context cap"],
    pct: (v) => [v + "%", "of the cap"],
    status: (v) => [v, "status"],
    profile: (v) => [v, "profile"],
  };
  const SKIP_EVID = new Set(["label", "threshold", "upper_bound"]);
  function evidenceItems(ev) {
    return Object.keys(ev || {}).filter((k) => !SKIP_EVID.has(k) && ev[k] != null && typeof ev[k] !== "object" && typeof ev[k] !== "boolean")
      .map((k) => (EVID[k] ? EVID[k](ev[k]) : [String(ev[k]), k.replace(/_/g, " ")]));
  }
  function Confidence({ kind }) {
    const measured = kind === "measured";
    return h("span", { className: "ts-conf", "data-kind": measured ? "measured" : "estimate",
      title: measured ? "Counted directly from the ledger" : "Derived from result sizes (chars/4) or an upper bound" }, measured ? "Measured" : "Estimate");
  }
  function Evidence({ ev }) {
    const upper = ev && ev.upper_bound;
    return h("dl", { className: "ts-ev" }, evidenceItems(ev).map(([v, l], i) =>
      h("div", { key: i }, h("dd", null, upper && /re-read/.test(l) ? h(React.Fragment, null, h("span", { "aria-hidden": "true" }, "\u2264\u2009"), h("span", { className: "ts-sr" }, "up to "), v) : v), h("dt", null, l))));
  }
  function Recommendations({ res }) {
    return h(Async, { res, label: "recommendations" }, (d) => {
      const rs = d.recommendations || [];
      if (!rs.length) return h(Note, { kind: "ok" }, "Nothing stands out in the last " + d.days + " days. No change is suggested.");
      const [first, ...rest] = rs;
      return h(React.Fragment, null,
        h("div", { className: "ts-first" },
          h("div", { className: "ts-first-top" }, h("span", { className: "ts-rank", "aria-hidden": "true" }, "1"), h(Confidence, { kind: first.confidence })),
          h("h3", { className: "ts-first-title" }, h("span", { className: "ts-sr" }, "Recommendation 1: "), first.title),
          h(Evidence, { ev: first.evidence }),
          h("p", { className: "ts-action" }, h("strong", null, "Do this: "), first.action)),
        rest.length ? h("ol", { className: "ts-rest", start: 2 }, rest.map((r) =>
          h("li", { key: r.rank },
            h("span", { className: "ts-rank ts-rank-s", "aria-hidden": "true" }, r.rank),
            h("div", null,
              h("div", { className: "ts-rest-top" }, h("h3", { className: "ts-rest-title" }, h("span", { className: "ts-sr" }, "Recommendation " + r.rank + ": "), r.title), h(Confidence, { kind: r.confidence })),
              h(Evidence, { ev: r.evidence }),
              h("p", { className: "ts-action" }, r.action))))) : null,
        d.note ? h("p", { className: "ts-fine" }, cap1(d.note) + ". Last " + d.days + " days.") : null);
    });
  }

  // ---- Context meter ---------------------------------------------------------------------------------------
  const CTX = { ok: "OK", "handoff soon": "Hand off soon", "handoff now": "Hand off now", unknown: "Unknown" };
  const CTX_HELP = {
    ok: "Plenty of room in this chat.",
    "handoff soon": "Wrap up and write a handoff note soon.",
    "handoff now": "Start a fresh chat now; this one is nearly full.",
    unknown: "No recent chat with a measured context size.",
  };
  function ContextMeter({ res }) {
    return h(Async, { res, label: "context" }, (d) => {
      const known = isNum(d.pct) && isNum(d.context_tokens);
      const st = known ? d.status : "unknown";
      const w = known ? Math.max(0, Math.min(100, d.pct)) : 0;
      return h("div", { className: "ts-ctx", "data-status": String(st).replace(" ", "-") },
        h("p", { className: "ts-ctx-pct" }, known ? h(React.Fragment, null, d.pct, h("span", { className: "ts-unit" }, "%")) : DASH),
        h("p", { className: "ts-ctx-status" }, CTX[st] || st),
        h("div", { className: "ts-meter", role: "meter", "aria-label": "Context used in the latest chat", "aria-valuemin": 0, "aria-valuemax": 100,
          "aria-valuenow": known ? w : undefined, "aria-valuetext": known ? d.pct + "% of the " + full(d.cap) + " token cap. " + (CTX[st] || st) : "unknown" },
          h("span", { className: "ts-meter-fill", style: { width: w + "%" } }),
          h("span", { className: "ts-tick", style: { left: "75%" }, "aria-hidden": "true" }),
          h("span", { className: "ts-tick", style: { left: "93.75%" }, "aria-hidden": "true" })),
        h("p", { className: "ts-ctx-nums" }, known ? full(d.context_tokens) + " of " + full(d.cap) + " tokens" : "Not measured yet"),
        h("p", { className: "ts-fine" }, (CTX_HELP[st] || "") + " ", d.profile ? "Profile: " : null, d.profile ? h("strong", null, d.profile) : null, d.profile ? "." : null,
          known ? " Hand off from 75% (120K); at once from 94% (150K)." : null));
    });
  }

  // ---- Usage (today / week) --------------------------------------------------------------------------------
  function Bars({ title, rows, fmt }) {
    return h("div", { className: "ts-bars" }, h("h3", { className: "ts-h3" }, title),
      rows.length ? h("ul", null, rows.map(([name, p], i) => h("li", { key: i },
        h("span", { className: "ts-bar-name", title: name }, name),
        h("span", { className: "ts-bar-val" }, fmt(p)),
        h("span", { className: "ts-bar", "aria-hidden": "true" }, h("span", { style: { width: Math.max(2, Math.min(100, p)) + "%" } }))))) : h("p", { className: "ts-fine" }, "Nothing recorded."));
  }
  function Usage({ res, period }) {
    return h(Async, { res, label: "usage" }, (d) => {
      const p = d[period];
      if (!p || !p.calls) return h(Note, { kind: "empty" }, period === "today" ? "No model calls recorded today yet." : "No model calls recorded in the last " + d.week_days + " days.");
      const prevWord = period === "today" ? "yesterday" : "the previous " + d.week_days + " days";
      const change = isNum(p.change_pct) ? (p.change_pct > 0 ? "+" : p.change_pct < 0 ? "\u2212" : "") + Math.abs(p.change_pct) + "% vs " + prevWord : "No earlier data to compare";
      const share = (v) => (p.weighted ? (100 * v) / p.weighted : 0);
      const pctText = (v) => (v >= 1 ? Math.round(v) : "<1") + "%";
      return h(React.Fragment, null,
        h("dl", { className: "ts-stats" },
          h("div", null, h("dd", null, full(p.calls)), h("dt", null, "model calls")),
          h("div", null, h("dd", null, compact(p.weighted)), h("dt", null, "weighted units ", h("span", { className: "ts-tag" }, "proxy, not billing"))),
          h("div", null, h("dd", { className: "ts-change" }, change), h("dt", null, "change in weighted units"))),
        h("div", { className: "ts-bars-grid" },
          h(Bars, { title: "By model", rows: (p.by_model || []).map(([n, v]) => [n, v]), fmt: pctText }),
          h(Bars, { title: "By profile", rows: (p.by_profile || []).map(([n, v]) => [n, v]), fmt: pctText }),
          h(Bars, { title: "By project", rows: (p.by_project || []).map(([n, v]) => [n, share(v)]), fmt: pctText })));
    });
  }

  // ---- Tools -----------------------------------------------------------------------------------------------
  function ToolTable({ rows, nameKey, label }) {
    const top = rows.slice(0, 6);
    const max = Math.max(1, ...top.map((r) => r.reread_tokens || 0));
    if (!top.length) return h("p", { className: "ts-fine" }, "Nothing recorded.");
    return h("div", { className: "ts-scroll", tabIndex: 0, role: "region", "aria-label": label + " table" },
      h("table", { className: "ts-table" },
        h("thead", null, h("tr", null, h("th", { scope: "col" }, nameKey === "tool" ? "Tool" : "Command"), h("th", { scope: "col", className: "ts-num" }, "Calls"),
          h("th", { scope: "col", className: "ts-num" }, "Results ", h("span", { className: "ts-tag" }, "est.")), h("th", { scope: "col", className: "ts-num" }, "Re-read ", h("span", { className: "ts-tag" }, "estimate")))),
        h("tbody", null, top.map((r, i) => h("tr", { key: i },
          h("th", { scope: "row" }, h("span", { className: "ts-name", title: r[nameKey] }, r[nameKey])),
          h("td", { className: "ts-num" }, full(r.calls)),
          h("td", { className: "ts-num" }, compact(r.result_tokens)),
          h("td", { className: "ts-num" }, h("span", { className: "ts-bar ts-bar-inline", "aria-hidden": "true" }, h("span", { style: { width: Math.max(2, (100 * (r.reread_tokens || 0)) / max) + "%" } })),
            r.upper_bound ? h(React.Fragment, null, h("span", { "aria-hidden": "true" }, "\u2264\u2009"), h("span", { className: "ts-sr" }, "up to ")) : null, compact(r.reread_tokens)))))));
  }
  function Tools({ res }) {
    return h(Async, { res, label: "tools" }, (d) => {
      if (!d.tool_results) return h(Note, { kind: "empty" }, "No tool results recorded in the last " + d.days + " days.");
      return h(React.Fragment, null,
        h("div", { className: "ts-toolhead" },
          h("p", { className: "ts-cce" }, "CCE calls: ", h("strong", null, full(d.cce_calls)), h("span", { className: "ts-fine" }, " terminal " + full(d.cce_calls_terminal) + " \u00b7 MCP " + full(d.cce_calls_mcp))),
          h("p", { className: "ts-fine" }, "Re-read = result size \u00d7 later turns, so a big result costs again every turn. ", h("strong", null, "\u2264"), " marks an upper bound: no context compression was seen to cap it.")),
        h("div", { className: "ts-two" },
          h("div", null, h("h3", { className: "ts-h3" }, "Top tools by re-read"), h(ToolTable, { rows: d.tools || [], nameKey: "tool", label: "Tools" })),
          h("div", null, h("h3", { className: "ts-h3" }, "Terminal, by command"), h(ToolTable, { rows: d.terminal_families || [], nameKey: "family", label: "Terminal commands" }))),
        h("details", { className: "ts-how" }, h("summary", null, "How these are estimated"), h("p", null, d.note), h("p", null, d.terminal_note)));
    });
  }

  // ---- Waste -----------------------------------------------------------------------------------------------
  function Waste({ res }) {
    return h(Async, { res, label: "waste findings" }, (d) => {
      const fs = d.findings || [];
      if (!fs.length) return h(Note, { kind: "ok" }, "No waste patterns found in the last " + d.days + " days.");
      return h(React.Fragment, null,
        h("ul", { className: "ts-waste" }, fs.map((f, i) => h("li", { key: i },
          h("div", { className: "ts-waste-top" }, h("h3", { className: "ts-waste-what" }, cap1(f.what)),
            h("span", { className: "ts-waste-tok" }, "\u2248\u2009" + compact(f.tokens) + " tokens"), f.heuristic ? h("span", { className: "ts-tag" }, "heuristic") : null),
          h("p", { className: "ts-fine" }, full(f.count) + (f.count === 1 ? " case" : " cases") + (f.worst ? ", worst: " + f.worst : "")),
          h("p", { className: "ts-action" }, h("strong", null, "Fix: "), cap1(f.fix) + (/[.!]$/.test(f.fix) ? "" : "."))))),
        h("details", { className: "ts-how" }, h("summary", null, "How these are estimated"), h("p", null, d.estimate_note), h("p", null, d.heuristic_note)));
    });
  }

  // ---- Subscription windows --------------------------------------------------------------------------------
  const WIN = { "5h": "Last 5 hours", week: "Last 7 days" };
  function Win({ k, w, reserve }) {
    const lim = isNum(w.limit);
    const pc = isNum(w.pct_of_limit) ? w.pct_of_limit : null;
    return h("div", { className: "ts-win" },
      h("div", { className: "ts-win-top" }, h("span", { className: "ts-win-name" }, WIN[k] || k),
        h("span", { className: "ts-win-used" }, compact(w.used), lim ? " of " + compact(w.limit) : "", pc != null ? " (" + Math.round(pc) + "%)" : "")),
      lim && pc != null ? h("div", { className: "ts-meter ts-meter-s", role: "meter", "aria-label": (WIN[k] || k) + " used", "aria-valuemin": 0, "aria-valuemax": 100, "aria-valuenow": Math.min(100, pc), "aria-valuetext": Math.round(pc) + "% of the limit" },
        h("span", { className: "ts-meter-fill", style: { width: Math.min(100, pc) + "%" } }),
        h("span", { className: "ts-tick", style: { left: (100 * (1 - reserve)) + "%" }, "aria-hidden": "true" })) : null,
      lim ? h("p", { className: "ts-fine" }, Math.round(reserve * 100) + "% is reserved for interactive use" + (isNum(w.background_budget_pct) ? "; background work may use up to " + Math.round(w.background_budget_pct) + "%" : "") + ".")
        : h("p", { className: "ts-fine" }, h("strong", null, "Limit unknown."), " Highest seen: " + compact(w.peak_in_data) + "."));
  }
  function Windows({ res }) {
    return h(Async, { res, label: "subscription windows" }, (d) => {
      const names = Object.keys(d.routes || {});
      if (!names.length) return h(Note, { kind: "empty" }, "No routes with recorded usage.");
      return h(React.Fragment, null,
        h("ul", { className: "ts-routes" }, names.map((n) => h("li", { key: n }, h("h3", { className: "ts-h3 ts-route" }, h("span", { className: "ts-name", title: n }, n)),
          Object.keys(d.routes[n]).map((k) => h(Win, { key: k, k, w: d.routes[n][k], reserve: d.interactive_reserve || 0.25 }))))),
        h("p", { className: "ts-fine" }, "Weighted units, " + (d.label || "proxy, not billing") + ". Used = what this machine recorded in the window. Where a limit is unknown no percentage is shown; add the route\u2019s limit to limits.json."));
    });
  }

  // ---- Page ------------------------------------------------------------------------------------------------
  function Toggle({ value, onChange }) {
    const opts = [["today", "Today"], ["week", "This week"]];
    return h("div", { className: "ts-toggle", role: "group", "aria-label": "Time range for usage" }, opts.map(([k, l]) =>
      h("button", { key: k, type: "button", className: "ts-seg", "aria-pressed": value === k, onClick: () => onChange(k) }, l)));
  }

  function TokenScopePage() {
    const [period, setPeriod] = useState("today");
    const [nonce, setNonce] = useState(0);
    const rec = useApi("recommendations?days=7", nonce), ctx = useApi("context", nonce), ov = useApi("overview?days=7", nonce);
    const tools = useApi("tools?days=7", nonce), waste = useApi("waste?days=7", nonce), win = useApi("windows", nonce);
    const busy = [rec, ctx, ov, tools, waste, win].some((r) => r.phase === "loading");
    const refresh = useCallback(() => setNonce((n) => n + 1), []);
    const unavailable = [rec, ov].every((r) => r.data && r.data.status === "unavailable");

    return h("div", { className: "ts-page", "aria-busy": busy },
      h("header", { className: "ts-head" },
        h("div", null, h("h1", { className: "ts-h1" }, "What\u2019s using your Hermes allowance"),
          h("p", { className: "ts-sub" }, "All profiles on this machine. " + "Figures are weighted units or estimates, never a bill.")),
        h("div", { className: "ts-actions" }, h(Button, { onClick: refresh, disabled: busy, "aria-label": "Refresh all sections" }, busy ? "Refreshing\u2026" : "Refresh"))),
      unavailable ? h(Note, { kind: "unavailable" }, "TokenScope is not importable by the dashboard process, so nothing below can be read. See docs/dashboard.md (install).") : null,
      h("div", { className: "ts-top" },
        h(Section, { id: "first", title: "What to do first", className: "ts-first-sec" }, h(Recommendations, { res: rec })),
        h(Section, { id: "ctx", title: "Context in your latest chat", className: "ts-ctx-sec" }, h(ContextMeter, { res: ctx }))),
      h(Section, { id: "usage", title: "Usage", aside: h(Toggle, { value: period, onChange: setPeriod }) }, h(Usage, { res: ov, period })),
      h(Section, { id: "tools", title: "Tools that get re-read", aside: "Last 7 days" }, h(Tools, { res: tools })),
      h("div", { className: "ts-bottom" },
        h(Section, { id: "waste", title: "Waste found", aside: "Last 7 days" }, h(Waste, { res: waste })),
        h(Section, { id: "win", title: "Subscription windows" }, h(Windows, { res: win }))));
  }

  window.__HERMES_PLUGINS__.register("tokenscope", TokenScopePage);
})();
