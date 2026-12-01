(function () {
  "use strict";
  // TokenScope dashboard page. Plain IIFE against the host SDK: no build step, no bundled React.
  const SDK = window.__HERMES_PLUGIN_SDK__;
  if (!SDK || !window.__HERMES_PLUGINS__) return;

  const React = SDK.React;
  const { useState, useEffect, useCallback, useMemo } = SDK.hooks;
  const { Button, Badge } = SDK.components;
  const h = React.createElement;
  const nf = new Intl.NumberFormat();
  const num = (n) => (typeof n === "number" ? nf.format(n) : "\u2014");
  const pct = (a, b) => (b > 0 ? (a / b) * 100 : null);
  const pctText = (p) => (p == null ? "\u2014" : (p >= 10 ? p.toFixed(0) : p.toFixed(1)) + "%");

  const LABEL_KEYS = ["task_id", "task", "name", "id", "label", "title"];
  const PREFERRED = ["requests", "input_tokens", "output_tokens", "cached_input_tokens", "cache_write_tokens", "reasoning_tokens"];
  const human = (k) => k.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());

  // What each non-ok status may claim. Nothing here shows zeros for data that was never measured.
  const NOTICE = {
    missing: ["No ledger yet", "TokenScope has not recorded anything for this profile. Nothing is shown rather than zeros."],
    unavailable: ["TokenScope is not importable", "The dashboard process could not load tokenscope.core, so the ledger cannot be read."],
    error: ["The ledger could not be summarised", "summary() failed. The ledger file exists but its contents were not read."],
    empty: ["Ledger is empty", "The ledger exists and is valid, but no requests have been recorded yet."],
  };

  function Notice({ status, issues, ledger }) {
    const [title, body] = NOTICE[status];
    return h("section", { className: "ts-notice", "data-status": status, role: status === "error" ? "alert" : "status" },
      h("h2", { className: "ts-notice-title" }, title),
      h("p", null, body),
      issues.length ? h("ul", { className: "ts-issues" }, issues.map((i, n) => h("li", { key: n }, i))) : null,
      h("p", { className: "ts-path" }, "Expected at ", h("code", null, "<profile>/" + ledger)));
  }

  function Composition({ s }) {
    const { input_tokens: inp, output_tokens: out, cached_input_tokens: cached, cache_write_tokens: wrote } = s;
    const known = inp != null && out != null;
    const total = known ? inp + out : null;
    const cachedKnown = cached != null && inp != null;
    const w = cachedKnown && wrote != null ? wrote : 0;
    const segs = known && total > 0 ? [
      { k: "fresh", label: cachedKnown ? "Input, uncached" : "Input (cache split not reported)", v: cachedKnown ? inp - cached - w : inp },
      ...(cachedKnown ? [{ k: "cached", label: "Input, cache read", v: cached }] : []),
      ...(w ? [{ k: "write", label: "Input, cache write", v: w }] : []),
      { k: "out", label: "Output", v: out },
    ] : [];
    return h("div", { className: "ts-comp" },
      h("div", { className: "ts-focal" },
        h("p", { className: "ts-eyebrow" }, "Input + output tokens"),
        h("p", { className: "ts-big" }, num(total)),
        total == null ? h("p", { className: "ts-sub" }, "Needs both input and output counts; one is not reported.") : null),
      segs.length ? h("div", { className: "ts-bar", role: "img",
        "aria-label": segs.map((g) => g.label + " " + num(g.v) + " (" + pctText(pct(g.v, total)) + ")").join(", ") },
        segs.map((g) => g.v > 0 ? h("span", { key: g.k, className: "ts-seg ts-seg-" + g.k, style: { flexGrow: g.v } }) : null)) : null,
      segs.length ? h("dl", { className: "ts-legend" }, segs.map((g) =>
        h("div", { key: g.k, className: "ts-leg" },
          h("dt", null, h("i", { className: "ts-key ts-seg-" + g.k, "aria-hidden": "true" }), g.label),
          h("dd", null, num(g.v), h("span", null, " \u00b7 " + pctText(pct(g.v, total))), g.note ? h("em", null, g.note) : null)))) : null);
  }

  function Facts({ s }) {
    const r = s.requests;
    const per = (v) => (r > 0 && v != null ? Math.round(v / r) : null);
    const cacheShare = s.cached_input_tokens != null && s.input_tokens > 0 ? pct(s.cached_input_tokens, s.input_tokens) : null;
    const rows = [
      ["Requests", num(r)],
      ["Input per request", num(per(s.input_tokens))],
      ["Output per request", num(per(s.output_tokens))],
      ["Cache-read share of input", pctText(cacheShare)],
      ...(s.reasoning_tokens != null ? [["Reasoning tokens", num(s.reasoning_tokens)]] : []),
    ];
    return h("dl", { className: "ts-facts" }, rows.map(([k, v]) =>
      h("div", { key: k }, h("dt", null, k), h("dd", { className: v === "\u2014" ? "ts-na" : null }, v))));
  }

  function Coverage({ c, requests }) {
    const a = c.attribution;
    const bits = [];
    if (c.with_usage != null && requests != null) bits.push(num(c.with_usage) + " of " + num(requests) + " requests reported token usage");
    if (c.failed) bits.push(num(c.failed) + " failed");
    if (c.auxiliary) bits.push(num(c.auxiliary) + " auxiliary");
    return h("aside", { className: "ts-coverage", "aria-label": "Coverage" },
      h("p", null, h("strong", null, c.account_complete ? "Account-complete." : "Not an account total. "),
        c.scope === "observed_hermes_completions" ? "Counts only Hermes completions this ledger observed. " : "",
        "Plan, quota and cost are not recorded here."),
      bits.length ? h("p", null, bits.join(" \u00b7 ")) : null,
      a ? h("p", null, "Task attribution by requests: ", ["explicit", "inferred", "unallocated"].map((k) => k + " " + num(a[k])).join(" \u00b7 ")) : null);
  }

  function columnsFor(tasks) {
    const keys = new Set();
    tasks.forEach((t) => Object.keys(t).forEach((k) => keys.add(k)));
    const label = LABEL_KEYS.find((k) => keys.has(k)) ||
      [...keys].find((k) => tasks.some((t) => typeof t[k] === "string")) || null;
    const numeric = [...keys].filter((k) => k !== label && tasks.every((t) => t[k] == null || typeof t[k] === "number"));
    numeric.sort((a, b) => {
      const ia = PREFERRED.indexOf(a), ib = PREFERRED.indexOf(b);
      return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib) || a.localeCompare(b);
    });
    return { label, numeric: numeric.slice(0, 6), attribution: keys.has("attribution") && label !== "attribution" };
  }

  function Tasks({ tasks, total }) {
    const cols = useMemo(() => columnsFor(tasks), [tasks]);
    const [sort, setSort] = useState({ key: null, dir: "desc" });
    const key = sort.key && cols.numeric.includes(sort.key) ? sort.key : (cols.numeric.includes("input_tokens") ? "input_tokens" : cols.numeric[0]);
    const rows = useMemo(() => {
      if (!key) return tasks;
      const sgn = sort.dir === "desc" ? -1 : 1;
      return [...tasks].sort((a, b) => sgn * ((a[key] ?? -Infinity) - (b[key] ?? -Infinity)) || 0);
    }, [tasks, key, sort.dir]);
    const max = key ? Math.max(1, ...tasks.map((t) => t[key] || 0)) : 1;
    const toggle = (k) => setSort({ key: k, dir: k === key && sort.dir === "desc" ? "asc" : "desc" });
    const caption = total + (total === 1 ? " task" : " tasks") + (key ? ", sorted by " + human(key).toLowerCase() + (sort.dir === "desc" ? " (high to low)" : " (low to high)") : "");
    return h("section", { className: "ts-tasks", "aria-labelledby": "ts-tasks-h" },
      h("h2", { id: "ts-tasks-h", className: "ts-h2" }, "By task"),
      h("div", { className: "ts-scroll", tabIndex: 0, role: "region", "aria-label": "Tasks table, scrolls horizontally" },
        h("table", { className: "ts-table" },
          h("caption", { className: "ts-sr" }, caption),
          h("thead", null, h("tr", null,
            h("th", { scope: "col", className: "ts-label-col" }, cols.label ? human(cols.label) : "Task"),
            cols.attribution ? h("th", { scope: "col" }, "Attribution") : null,
            cols.numeric.map((k) => h("th", { key: k, scope: "col", className: "ts-n", "aria-sort": k === key ? (sort.dir === "desc" ? "descending" : "ascending") : "none" },
              h("button", { type: "button", className: "ts-sort", onClick: () => toggle(k) }, human(k),
                h("span", { "aria-hidden": "true", className: "ts-arrow" }, k === key ? (sort.dir === "desc" ? " \u2193" : " \u2191") : ""))))) ),
          h("tbody", null, rows.map((t, i) => h("tr", { key: i },
            h("th", { scope: "row", className: "ts-label-col" },
              h("span", { className: "ts-name", title: cols.label && t[cols.label] != null ? String(t[cols.label]) : "" },
                cols.label && t[cols.label] != null ? String(t[cols.label]) : (t.attribution === "unallocated" ? "Unallocated requests" : "Task " + (i + 1))),
              key ? h("span", { className: "ts-meter", "aria-hidden": "true" },
                h("span", { style: { width: ((t[key] || 0) / max) * 100 + "%" } })) : null),
            cols.attribution ? h("td", { className: "ts-attr" + (t.attribution == null ? " ts-na" : "") }, t.attribution == null ? "\u2014" : String(t.attribution)) : null,
            cols.numeric.map((k) => h("td", { key: k, className: "ts-n" + (t[k] == null ? " ts-na" : "") }, num(t[k])))))))));
  }

  function TokenScopePage() {
    const [state, setState] = useState({ phase: "loading", data: null, error: null });
    const load = useCallback(() => {
      setState((s) => ({ ...s, phase: "loading", error: null }));
      SDK.fetchJSON("/api/plugins/tokenscope/summary")
        .then((data) => setState({ phase: "done", data, error: null }))
        .catch((e) => setState((s) => ({ phase: "failed", data: s.data, error: String(e && e.message || e) })));
    }, []);
    useEffect(load, [load]);

    const { phase, data, error } = state;
    const s = data && data.summary;
    const status = data && data.status;
    const body = (() => {
      if (phase === "failed") return h("section", { className: "ts-notice", "data-status": "error", role: "alert" },
        h("h2", { className: "ts-notice-title" }, "Could not reach the dashboard API"), h("p", null, error));
      if (!data) return h("p", { className: "ts-loading", role: "status" }, "Reading ledger\u2026");
      if (!s || status === "empty") return h(Notice, { status, issues: data.issues, ledger: data.ledger });
      return h(React.Fragment, null,
        status === "partial" ? h("section", { className: "ts-notice ts-notice-inline", "data-status": "partial", role: "status" },
          h("h2", { className: "ts-notice-title" }, "Partial data"),
          h("p", null, "Fields marked \u2014 were not reported. Totals that depend on them are not shown."),
          h("ul", { className: "ts-issues" }, data.issues.map((i, n) => h("li", { key: n }, i)))) : null,
        h("section", { className: "ts-hero", "aria-label": "Totals" }, h(Composition, { s }), h(Facts, { s }),
          s.coverage ? h(Coverage, { c: s.coverage, requests: s.requests }) : null),
        s.tasks && s.tasks.length ? h(Tasks, { tasks: s.tasks, total: s.tasks_total }) :
          s.tasks ? h("p", { className: "ts-sub" }, "No per-task breakdown recorded.") : null);
    })();

    return h("div", { className: "ts-page", "aria-busy": phase === "loading" },
      h("header", { className: "ts-head" },
        h("div", null, h("h1", { className: "ts-h1" }, "TokenScope"),
          h("p", { className: "ts-sub" }, "Token usage recorded for this profile")),
        h("div", { className: "ts-actions" },
          status && status !== "ok" ? h(Badge, { className: "ts-status", "data-status": status }, status) : null,
          h(Button, { onClick: load, disabled: phase === "loading", "aria-label": "Refresh token summary" }, phase === "loading" ? "Reading\u2026" : "Refresh"))),
      body);
  }

  window.__HERMES_PLUGINS__.register("tokenscope", TokenScopePage);
})();
