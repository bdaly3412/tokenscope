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

  // One field's honesty: complete (0 is a real zero), partial (a lower bound: some requests reported
  // nothing), unknown (nobody reported it), or unverified (the API sent no coverage to judge by).
  const UNVERIFIED = { kind: "unverified", v: null };
  function fieldState(v, cov, requests) {
    if (cov == null || requests == null || cov > requests) return UNVERIFIED;
    if (cov === 0 || v == null) return { kind: "unknown", v: null, cov, requests };
    return { kind: cov < requests ? "partial" : "complete", v, cov, requests };
  }
  const stateOf = (row, k, requests) => fieldState(row[k], row.field_coverage ? row.field_coverage[k] : null, requests);
  const lower = (st) => st.kind === "partial";
  const exact = (st) => st.kind === "complete";
  const known = (st) => st.kind === "complete" || st.kind === "partial";
  const reach = (st) => (st.cov == null ? "" : num(st.cov) + " of " + num(st.requests) + " requests reported");
  // Text for a figure; "at least" is spoken, the symbol is for the eye.
  function Figure({ st }) {
    if (!known(st)) return h("span", { className: "ts-na", title: st.kind === "unknown" ? "No request reported this" : "Coverage not reported" },
      "\u2014", h("span", { className: "ts-sr" }, st.kind === "unknown" ? " not reported" : " coverage unknown"));
    return lower(st) ? h("span", { title: reach(st) }, h("span", { "aria-hidden": "true" }, "\u2265\u2009"), h("span", { className: "ts-sr" }, "at least "), num(st.v),
      h("span", { className: "ts-sr" }, " (" + reach(st) + ")")) : h("span", null, num(st.v));
  }

  function Composition({ s }) {
    const R = s.requests;
    const inp = stateOf(s, "input_tokens", R), out = stateOf(s, "output_tokens", R), cached = stateOf(s, "cached_input_tokens", R), wrote = stateOf(s, "cache_write_tokens", R);
    const bothKnown = known(inp) && known(out);
    const total = bothKnown ? inp.v + out.v : null;
    const totalPartial = bothKnown && (lower(inp) || lower(out));
    // The split is drawn only when every part covers every request; a share of a subset is a different claim.
    const splitOk = exact(inp) && exact(out) && exact(cached) && cached.v + (exact(wrote) ? wrote.v : 0) <= inp.v;
    const w = exact(wrote) ? wrote.v : 0;
    const segs = splitOk && total > 0 ? [
      { k: "fresh", label: exact(wrote) ? "Input, uncached" : "Input, not cache-read (cache write not fully reported)", v: inp.v - cached.v - w },
      { k: "cached", label: "Input, cache read", v: cached.v },
      ...(w ? [{ k: "write", label: "Input, cache write", v: w }] : []),
      { k: "out", label: "Output", v: out.v },
    ] : [];
    const why = !bothKnown ? "Needs both input and output counts; " + [inp, out].map((x, i) => known(x) ? null : (i ? "output" : "input") + (x.kind === "unknown" ? " was not reported by any request" : " has no coverage")).filter(Boolean).join(" and ") + "."
      : totalPartial ? "Lower bound: input reported by " + num(inp.cov) + ", output by " + num(out.cov) + " of " + num(R) + " requests. Composition is withheld."
      : !splitOk ? "Composition withheld: " + (!exact(cached) ? (cached.kind === "unknown" ? "cache-read tokens were not reported." : "cache-read tokens cover " + reach(cached) + ".") : "the cache split does not fit input.") : null;
    return h("div", { className: "ts-comp" },
      h("div", { className: "ts-focal" },
        h("p", { className: "ts-eyebrow" }, totalPartial ? "Input + output tokens (at least)" : "Input + output tokens"),
        h("p", { className: "ts-big" }, bothKnown ? (totalPartial ? h("span", { "aria-hidden": "true" }, "\u2265\u2009") : null) : null, bothKnown ? num(total) : "\u2014",
          totalPartial ? h("span", { className: "ts-sr" }, "at least ") : null),
        why ? h("p", { className: "ts-sub", "data-coverage": "withheld" }, why) : null),
      segs.length ? h("div", { className: "ts-bar", role: "img",
        "aria-label": segs.map((g) => g.label + " " + num(g.v) + " (" + pctText(pct(g.v, total)) + ")").join(", ") },
        segs.map((g) => g.v > 0 ? h("span", { key: g.k, className: "ts-seg ts-seg-" + g.k, style: { flexGrow: g.v } }) : null)) : null,
      segs.length ? h("dl", { className: "ts-legend" }, segs.map((g) =>
        h("div", { key: g.k, className: "ts-leg" },
          h("dt", null, h("i", { className: "ts-key ts-seg-" + g.k, "aria-hidden": "true" }), g.label),
          h("dd", null, num(g.v), h("span", null, " \u00b7 " + pctText(pct(g.v, total))))))) : null);
  }

  function Facts({ s }) {
    const R = s.requests;
    const inp = stateOf(s, "input_tokens", R), out = stateOf(s, "output_tokens", R), cached = stateOf(s, "cached_input_tokens", R), reas = stateOf(s, "reasoning_tokens", R);
    // Ratios need complete coverage of every request they divide or compare; otherwise they are withheld.
    const per = (st) => (exact(st) && R > 0 ? { kind: "complete", v: Math.round(st.v / R) } : st.kind === "partial" || st.kind === "unknown" ? { kind: "unknown", v: null, why: reach(st) } : st);
    const share = exact(cached) && exact(inp) && inp.v > 0 ? pct(cached.v, inp.v) : null;
    const note = (st) => (st.kind === "partial" ? "withheld: " + reach(st) : st.kind === "unknown" ? "not reported" : null);
    const rows = [
      { k: "Requests", node: num(R) },
      { k: "Input per request", node: h(Figure, { st: per(inp) }), note: note(inp) },
      { k: "Output per request", node: h(Figure, { st: per(out) }), note: note(out) },
      { k: "Cache-read share of input", node: share == null ? h(Figure, { st: UNVERIFIED }) : pctText(share), note: share == null ? (exact(cached) && exact(inp) ? null : "withheld: needs complete input and cache-read coverage") : null },
      ...(s.reasoning_tokens != null || (reas.kind !== "unverified" && s.field_coverage && s.field_coverage.reasoning_tokens) ? [{ k: "Reasoning tokens", node: h(Figure, { st: reas }), note: lower(reas) ? reach(reas) : null }] : []),
    ];
    return h("dl", { className: "ts-facts" }, rows.map((r) =>
      h("div", { key: r.k }, h("dt", null, r.k), h("dd", null, r.node), r.note ? h("p", { className: "ts-note" }, r.note) : null)));
  }

  function Coverage({ c, requests }) {
    const a = c.attribution;
    const bits = [];
    if (c.with_usage != null && requests != null) bits.push(num(c.with_usage) + " of " + num(requests) + " requests reported token usage");
    if (c.failed) bits.push(num(c.failed) + " failed");
    if (c.auxiliary) bits.push(num(c.auxiliary) + " auxiliary");
    return h("aside", { className: "ts-coverage", "aria-label": "Coverage" },
      h("p", null, h("strong", null, c.account_complete ? "Account-complete." : "Not an account total. "),
        typeof c.scope === "string" && c.scope.indexOf("observed_hermes") === 0 ? "Counts only Hermes request events this ledger observed. " : "",
        "Plan, quota and cost are not recorded here."),
      bits.length ? h("p", null, bits.join(" \u00b7 ")) : null,
      a ? h("p", null, "Task attribution by requests: ", ["explicit", "inferred", "unallocated"].map((k) => k + " " + num(a[k])).join(" \u00b7 ")) : null);
  }

  function columnsFor(tasks) {
    const keys = new Set();
    tasks.forEach((t) => Object.keys(t).forEach((k) => k !== "field_coverage" && keys.add(k)));
    // A token column exists if any row reported it or has coverage for it, so all-unknown columns still show a dash.
    tasks.forEach((t) => t.field_coverage && Object.keys(t.field_coverage).forEach((k) => t.field_coverage[k] != null && keys.add(k)));
    const label = LABEL_KEYS.find((k) => keys.has(k)) ||
      [...keys].find((k) => tasks.some((t) => typeof t[k] === "string")) || null;
    const numeric = [...keys].filter((k) => k !== label && tasks.every((t) => t[k] == null || typeof t[k] === "number"));
    numeric.sort((a, b) => {
      const ia = PREFERRED.indexOf(a), ib = PREFERRED.indexOf(b);
      return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib) || a.localeCompare(b);
    });
    return { label, numeric: numeric.slice(0, 6), attribution: keys.has("attribution") && label !== "attribution" };
  }

  // Token columns carry per-task coverage; request counts and any other number are plain.
  const isToken = (k) => k.endsWith("_tokens");
  const cellState = (t, k) => (isToken(k) ? stateOf(t, k, t.requests) : { kind: "complete", v: t[k] == null ? null : t[k] });
  function cell(t, k) {
    const st = cellState(t, k);
    return h("td", { key: k, className: "ts-n" + (known(st) && st.v != null ? "" : " ts-na") + (lower(st) ? " ts-lower" : "") },
      st.v == null && st.kind === "complete" ? "\u2014" : h(Figure, { st }));
  }

  const sortVal = (t, k) => { const st = cellState(t, k); return known(st) ? st.v : -Infinity; };

  function Tasks({ tasks, total }) {
    const cols = useMemo(() => columnsFor(tasks), [tasks]);
    const [sort, setSort] = useState({ key: null, dir: "desc" });
    const key = sort.key && cols.numeric.includes(sort.key) ? sort.key : (cols.numeric.includes("input_tokens") ? "input_tokens" : cols.numeric[0]);
    const rows = useMemo(() => {
      if (!key) return tasks;
      const sgn = sort.dir === "desc" ? -1 : 1;
      return [...tasks].sort((a, b) => sgn * (sortVal(a, key) - sortVal(b, key)) || 0);
    }, [tasks, key, sort.dir]);
    const max = key ? Math.max(1, ...tasks.map((t) => Math.max(0, sortVal(t, key)))) : 1;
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
                h("span", { style: { width: (Math.max(0, sortVal(t, key)) / max) * 100 + "%" } })) : null),
            cols.attribution ? h("td", { className: "ts-attr" + (t.attribution == null ? " ts-na" : "") }, t.attribution == null ? "\u2014" : String(t.attribution)) : null,
            cols.numeric.map((k) => cell(t, k))))))),
      h("p", { className: "ts-foot" }, "\u2014 no request in the row reported the field (not zero). \u2265 some requests reported nothing, so the figure is a lower bound."));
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
