// TokenScope standalone dashboard. No dependencies, no external requests; every value reaches the DOM through
// textContent or setAttribute (no HTML strings are ever parsed). Unknown (null) is rendered as "not reported", never as 0.
// What each part shows, and how a mark says how certain it is: DESIGN.md.
const NS = 'http://www.w3.org/2000/svg';
const q = new URLSearchParams(location.search);
// The token is read from the URL once, kept in sessionStorage (so a reload in this tab works) and removed from the
// address bar, so it never lands in the browser's (possibly synced) history.
const TOKEN = (() => {
  let t = q.get('token') || '';
  try { if (t) sessionStorage.setItem('tokenscope-token', t); else t = sessionStorage.getItem('tokenscope-token') || ''; } catch { /* storage blocked: the URL token only */ }
  if (q.has('token')) { q.delete('token'); history.replaceState(null, '', location.pathname + (q.toString() ? '?' + q : '')); }
  return t;
})();
const DAY_CHOICES = [1, 7, 14, 30, 90];
const clampDays = (v, dflt = 7) => { const n = Math.trunc(Number(v)); return v !== null && v !== '' && Number.isFinite(n) ? Math.min(90, Math.max(1, n)) : dflt; };
const state = { source: q.get('source') || '', days: clampDays(q.get('days')), sources: [], ctl: null };
const labels = new Map(), slots = new Map();  // names and colours by ledger id

// ---- tiny DOM + formatting helpers ----
function el(tag, cls, ...kids) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  for (const k of kids.flat(9)) if (k != null && k !== false) n.append(k);
  return n;
}
function svg(tag, attrs = {}, text) {
  const n = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
  if (text != null) n.textContent = text;
  return n;
}
const set = (n, props) => Object.assign(n, props);
const button = (cls, text, click) => { const b = set(el('button', cls, text), { type: 'button' }); b.addEventListener('click', click); return b; };
const compact = (n) => {
  if (n == null) return null;
  const a = Math.abs(n), f = (d, u) => (a / d >= 100 ? (n / d).toFixed(0) : (n / d).toFixed(1).replace(/\.0$/, '')) + u;
  return a >= 999.5e6 ? f(1e9, 'B') : a >= 999.5e3 ? f(1e6, 'M') : a >= 1e4 ? Math.round(n / 1e3) + 'K' : a >= 1e3 ? f(1e3, 'K') : String(Math.round(n));
};
const exact = (n) => (n == null ? 'not reported' : new Intl.NumberFormat('en-GB').format(n));
function num(n, { pct = false, full = false } = {}) {
  const s = el('span', 'num');
  if (n == null) { s.textContent = '\u2013'; s.title = 'not reported'; s.setAttribute('aria-label', 'not reported'); return s; }
  s.textContent = pct ? Math.round(n * 100) + '%' : full ? exact(n) : compact(n);
  s.title = pct ? (n * 100).toFixed(1) + '%' : exact(n);
  return s;
}
const orMore = (n, partial) => { const s = num(n); if (partial && n != null) { s.textContent = '\u2265 ' + s.textContent; s.setAttribute('aria-label', 'at least ' + compact(n)); } return s; };  // where there is no room for the words
const atLeast = (n, partial) => partial && n != null ? el('span', '', el('small', '', 'at least '), num(n)) : num(n);
// An image in a tool result has no recorded size: with one, 0 is unknown and any other size is the least it can be.
const least = (n, images) => (images && !n ? 'unknown' : atLeast(n, images));
const imagesNote = (rows, name) => { const held = rows.filter((r) => r.image_results).map((r) => `${r[name]} (${exact(r.image_results)})`); return held.length ? `Results that held images, whose size is not recorded: ${held.join(', ')}.` : null; };
const signed = (v) => { const r = Math.round(v); return (r > 0 ? '+' : r < 0 ? '\u2212' : '') + exact(Math.abs(r)) + '%'; };
const plural = (n, word) => `${exact(n)} ${word}${n === 1 ? '' : 's'}`;
const range = (days) => (days === 1 ? 'the last 24 hours' : `the last ${days} days`);
const titled = (s) => String(s).replace(/_/g, ' ');
const sum = (list) => list.reduce((a, b) => a + b, 0);
const date = (day, opts) => new Intl.DateTimeFormat('en-GB', { timeZone: 'UTC', ...opts }).format(new Date(day + 'T00:00:00Z'));
const dayLong = (day) => date(day, { weekday: 'short', day: 'numeric', month: 'short' });
const dayShort = (day) => date(day, { day: 'numeric', month: 'short' });
const when = (iso) => (iso ? `${dayShort(iso.slice(0, 10))}, ${iso.slice(11, 16)} UTC` : 'unknown time');
const ago = (s) => (s == null ? null : s < 90 ? 'just now' : s < 5400 ? `${Math.round(s / 60)} min ago` : s < 172800 ? `${Math.round(s / 3600)} h ago` : `${Math.round(s / 86400)} days ago`);

const label = (id) => labels.get(id) || id;
// Where every ledger is a Hermes profile, "Hermes" says nothing; where agents mix, it does.
const short = (id) => label(id).replace(/^Agent \u00b7 /, '').replace(/^Hermes \u00b7 /, (m) => (state.sources.every((s) => s.kind === 'hermes-profile') ? '' : m));
const slot = (id) => slots.get(id) || 'cx';
const dot = (id) => el('i', 'dot ' + slot(id));
const sq = (cls) => el('i', 'sq ' + cls);
const names = (ids) => (ids.length < 3 ? ids.map(short).join(' and ') : `${ids.slice(0, -1).map(short).join(', ')} and ${short(ids[ids.length - 1])}`);
const few = (ids) => (ids.length > 3 ? `${ids.length} agents` : names(ids));  // for a headline; the full list stands elsewhere
const project = (s) => (/^unmatched/.test(s.project) ? 'no project recorded' : s.project);

// ---- API ----
// A total of calls that did not all report their usage is what they did report, at least: the lower end of `weighted_bounds`.
// `weighted` alone leaves those calls out. Only the calls that reported nothing at all stay unknown.
function leastUsed(d) {
  if (!d || typeof d !== 'object') return d;
  if (Array.isArray(d.weighted_bounds) && d.weighted_bounds[0] > (d.weighted || 0) && (d.weighted_unknown_rows || d.unknown_usage_calls)) d.weighted = d.weighted_bounds[0];
  for (const k of Object.keys(d)) if (d[k] && typeof d[k] === 'object') leastUsed(d[k]);
  return d;
}
async function api(route, extra = {}, signal) {
  const p = new URLSearchParams(extra);
  if (state.source) p.set('source', state.source);
  const res = await fetch(`/api/${route}?${p}`, { headers: { 'X-TokenScope-Token': TOKEN }, signal, cache: 'no-store' });
  let body = null;
  try { body = await res.json(); } catch { /* keep null */ }
  if (res.status === 403) return { status: 'error', issues: ['this page\'s token was rejected: reopen the URL that tokenscope dashboard printed'] };
  return leastUsed(body) || { status: 'error', issues: ['no response'] };
}

// ---- section scaffolding ----
const byId = (id) => document.getElementById(id);
const SECTIONS = {
  ctx: byId('sec-ctx'), head: byId('sec-head'), data: byId('sec-data'), trend: byId('sec-trend'), look: byId('sec-look'),
  context: byId('sec-context'), sessions: byId('sec-sessions'), change: byId('sec-change'), usage: byId('sec-usage'),
};
// First load only: still blocks in the shape of the section. Later loads keep the old content, dimmed, until the new is in.
const BLOCKS = { ctx: [22, 38, 38, 39], head: [60, 73], data: [28], trend: [28, 230, 130, 150], look: [28, 80, 80, 80], context: [28, 56, 180], sessions: [28, 360], change: [28, 200], usage: [28, 120] };
function skeleton(name) {
  SECTIONS[name].replaceChildren(...BLOCKS[name].map((h, i) => {
    const b = el('div', 'skel solo');
    b.style.height = h + 'px';
    if (!i) b.style.maxWidth = '420px';
    return b;
  }));
}
function settle(sec, ...nodes) {
  const held = sec.contains(document.activeElement);
  sec.replaceChildren(...nodes.flat(9).filter(Boolean));
  sec.removeAttribute('aria-busy');
  drawNew();
  // a control that is gone (Retry) leaves the keyboard in its section, not at the top of the page
  if (held && !sec.contains(document.activeElement)) { sec.setAttribute('tabindex', '-1'); sec.focus({ preventScroll: true }); }
}
function stateBox(title, text, cmds = []) {
  return el('div', 'state solo', el('h2', '', title), el('p', '', text), cmds.length ? el('div', 'cmds', cmds.map((c) => el('code', 'cmd', c))) : null);
}
const GET_DATA = ['tokenscope ingest claude-code', 'tokenscope ingest codex', 'tokenscope ingest opencode'];
function problem(data, what, retry) {
  if (data.status === 'missing') return stateBox('No ledger for this scope', 'Nothing has been recorded here yet. Import usage first:', GET_DATA);
  const box = stateBox(`${what} could not be loaded`, (data.issues || ['unknown error']).join('; ') + '.');
  box.append(button('btn', 'Retry', retry));
  return box;
}
// A native <details> disclosure: keyboard-operable (Enter/Space on the summary) and announced as expanded/collapsed.
function disclose(summaryText, ...kids) {
  return el('details', '', el('summary', '', summaryText), el('div', 'more-body', ...kids));
}
// `heads`: text, or [text, class]. The first `left` columns hold names, the others numbers.
function table(caption, heads, rows, left = 1) {
  const th = heads.map((h, i) => {
    const [text, cls] = [].concat(h);
    return set(el('th', [i < left ? 'l' : '', cls || ''].join(' ').trim(), text), { scope: 'col' });
  });
  return el('div', 'tw', el('table', '', el('caption', 'sr', caption), el('thead', '', el('tr', '', th)), el('tbody', '', rows)));
}
const cells = (values, left = 1) => el('tr', '', values.map((v, i) => el('td', i < left ? 'l' : '', v)));

// One section: await its routes (shared per refresh through `get`), paint when they are in. The first route is the
// section's own data and must be ok; the others only enrich it (null when they failed).
function section(name, routes, render, what, get, ctl) {
  const sec = SECTIONS[name];
  return Promise.all(routes.map((r) => get(...r))).then((res) => {
    if (ctl.signal.aborted) return;
    const [main, ...rest] = res;
    try {
      if (!main || main.status !== 'ok') settle(sec, problem(main || { status: 'error', issues: ['no response'] }, what, () => refreshAll(true)));
      else render(main, ...rest.map((r) => (r && r.status === 'ok' ? r : null)));
    } catch (e) {
      console.error(e);
      settle(sec, problem({ status: 'error', issues: ['unexpected data shape'] }, what, () => refreshAll(true)));
    }
    sec.removeAttribute('aria-busy');
  });
}
// How old the figures are: when they came in, how long the server had held them by then, and when the agents' own files were
// last read. It is quiet when that went well. An agent that could not be brought up to date is named instead of the age.
const age = { at: null, held: 0, updates: [] };
const FINE = ['updated', 'current', 'stored', 'off', 'missing'];  // the states of docs/dashboard-v2-api.md that are no surprise
function drawAge() {
  if (age.at == null) return byId('age').replaceChildren();
  const since = (iso) => (iso ? (Date.now() - Date.parse(iso)) / 1000 : null), shown = age.updates.filter((u) => !state.source || u.agent === state.source);
  const late = shown.filter((u) => !FINE.includes(u.state)), reading = late.length && late.every((u) => u.state === 'running');
  // the newest of the agents in scope speaks for the page: one that is recorded as it happens is as new as the answer
  const live = state.sources.some((s) => (!state.source || s.id === state.source) && !shown.some((u) => u.agent === s.id));
  const read = live ? [] : shown.map((u) => since(u.updated_at)).filter((s) => s != null);
  byId('updates').className = 'upd' + (late.length && !reading ? ' late' : '');
  byId('age').replaceChildren(...(reading ? ['Still reading new files'] : late.length ? [alertIcon(), late.length === 1 ? `${late[0].label} not up to date` : `${late.length} agents not up to date`]
    : [`Updated ${ago(Math.max((Date.now() - age.at) / 1000 + age.held, read.length ? Math.min(...read) : 0))}`]));
  byId('updates-list').replaceChildren(el('p', 'pl', shown.length ? 'Last brought up to date with the agent\u2019s own files' : 'These calls are recorded as they happen. There are no agent files to read.'),
    shown.length ? el('ul', '', shown.map((u) => el('li', '', dot(u.agent), el('b', '', u.label), el('span', '', ago(since(u.updated_at)) || 'time unknown'), u.note ? el('p', '', commands(sentence(u.note))) : null))) : '');
}
const sentence = (s) => s[0].toUpperCase() + s.slice(1) + (s.endsWith('.') ? '' : '.');
function wireUpdates() {
  const box = byId('updates'), close = (focus) => { box.open = false; if (focus) byId('age').focus(); };
  box.addEventListener('keydown', (e) => { if (e.key === 'Escape' && box.open) { e.preventDefault(); close(true); } });
  document.addEventListener('click', (e) => { if (box.open && !box.contains(e.target)) close(false); });
}
// The first block in view outside `sec` stays where it is while `paint` changes the page above it.
function steady(sec, paint) {
  const place = (n) => n.getBoundingClientRect().top;
  const anchor = Array.from(document.querySelectorAll('main section, .finds > li, .lane')).find((n) => !n.contains(sec) && !sec.contains(n) && place(n) >= 0 && place(n) < window.innerHeight);
  const top = anchor && place(anchor);
  paint();
  if (anchor) window.scrollBy(0, place(anchor) - top);
}

// ---- charts ----
// `paint(width)` returns what the slot holds; it runs again when the width changes. A removed slot is no longer watched.
// A new slot is drawn as soon as it is on the page (drawNew), and a resized one in the next frame: drawing inside the
// observer changes the size it is reporting, which the browser logs as an error.
const paints = new WeakMap(), fresh = new Set();
const watcher = new ResizeObserver((entries) => {
  for (const { target } of entries) if (!target.isConnected) watcher.unobserve(target);
  requestAnimationFrame(() => { for (const { target } of entries) if (target.isConnected) redraw(target, target.clientWidth); });
});
function redraw(host, w) {
  const p = paints.get(host);
  if (!w || p.width === w) return;
  p.width = w;
  const drawn = [p.paint(w)].flat();
  // the box lets a printed chart shrink to the paper (app.css)
  for (const n of drawn) if (n.tagName === 'svg') n.setAttribute('viewBox', `0 0 ${w} ${n.getAttribute('height')}`);
  host.replaceChildren(...drawn);
}
function drawNew() {
  const now = [...fresh].filter((host) => host.isConnected).map((host) => [host, host.clientWidth]);  // all are measured before any is drawn
  for (const [host, w] of now) { fresh.delete(host); redraw(host, w); }
}
// `name`: what the picture shows, for a reader who cannot see it. One name for the whole: its shapes are not read out one by one.
function chart(cls, paint, name) {
  const host = el('div', cls);
  if (name) { host.setAttribute('role', 'img'); host.setAttribute('aria-label', name); }
  paints.set(host, { paint, width: 0 });
  fresh.add(host);
  watcher.observe(host);
  return host;
}
const TOP = 18, GUTTER = 44;  // room above the marks, and for the axis labels on the left
// The top of an axis. Its half is labelled too, so there is no 2.5: half of 2.5M would read 1.3M.
function nice(v) {
  const p = 10 ** Math.floor(Math.log10(v));
  return [1, 2, 3, 4, 5, 6, 8, 10].map((m) => m * p).find((m) => m >= v * 0.9999);
}
function rule(s, w, y, text, cls = 'grid') {
  s.append(svg('line', { x1: GUTTER, x2: w, y1: y, y2: y, class: cls }));
  if (text) s.append(svg('text', { x: GUTTER - 8, y: y + 4, 'text-anchor': 'end' }, text));
}
// A bar with a rounded data end and a square foot on the baseline.
function barPath(x, y, w, h, r, up = true) {
  r = Math.min(r, w / 2, h);
  return up ? `M${x},${y + h}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h}Z`
    : `M${x},${y}V${y + h - r}Q${x},${y + h} ${x + r},${y + h}H${x + w - r}Q${x + w},${y + h} ${x + w},${y + h - r}V${y}Z`;
}
function chevron(d) {
  const s = svg('svg', { width: 8, height: 12, 'aria-hidden': 'true' });
  s.append(svg('path', { d, class: 'ico' }));
  return s;
}

// ---- lead: total usage ----
// Usage against the period before, or why there is no such figure: {pct, head, why}.
function changeFigure(week, trend, days, name, agents) {
  const uncovered = (week && week.uncovered_profiles) || [];
  if (week && week.change_pct != null) return { pct: week.change_pct, why: `usage, against the ${days === 1 ? '24 hours' : days + ' days'} before` };
  if (trend && trend.change_pct != null) return { pct: trend.change_pct, why: 'usage, last 7 days against the 7 before' };
  const before = days === 1 ? 'the 24 hours before' : `the ${days} days before`;
  // where every agent is meant, or there is only one, its name adds nothing
  const who = !uncovered.length || uncovered.length >= agents ? '' : uncovered.length > 3 ? ` for ${uncovered.length} of the agents` : ` for ${uncovered.map(name).join(', ')}`;
  if (uncovered.length || !week || !week.prev_covered) return { pct: null, head: 'Too early', why: `to compare: ${before} are not all recorded${who}` };
  if (!week.prev_weighted) return { pct: null, head: 'Not compared', why: 'no known usage in the period before' };
  return { pct: null, head: 'Not compared', why: 'some calls in the two periods did not report usage' };
}
function renderHead(models, overview, trend) {
  const t = models.totals, input = t.input_tokens, output = t.output_tokens, read = t.cached_input_tokens;
  const who = state.source ? `, ${short(state.source)}` : '';
  if (!t.calls) {
    const last = state.sources.filter((s) => !state.source || s.id === state.source).map((s) => s.last_call).filter(Boolean).sort().pop();
    return settle(SECTIONS.head, el('h1', 'words', el('span', '', 'No calls'), el('small', '', ` in ${range(state.days)}${who}`)),
      el('p', 'sub', last ? `The last recorded call was on ${when(last)}. Choose a longer range to see it.` : 'Nothing has been recorded here yet.'));
  }
  const lost = !!models.unreadable_ledgers, missing = Math.max(input.unknown_rows, output.unknown_rows);
  const lacking = Math.max(missing, models.weighted_unknown_rows || 0);  // the cache counts belong to a full report too
  const total = input.value == null && output.value == null ? null : (input.value || 0) + (output.value || 0);
  const split = !read.unknown_rows && !input.unknown_rows && read.value != null && input.value >= read.value;
  const fact = (value, text) => el('div', '', el('dt', '', text), el('dd', '', value));
  const change = changeFigure(overview && overview.week, trend, state.days, short, state.source ? 1 : state.sources.length);
  const silent = (overview && overview.week.silent_profiles) || [];
  const starts = new Map();  // the days of the range that are not stored, one date for the ledgers that share it
  for (const [name, day] of Object.entries((overview && overview.stored_from) || {})) starts.set(day, [...(starts.get(day) || []), name]);
  const part = [...starts].sort().map(([day, who]) => dayShort(day) + (starts.size > 1 || who.length < (state.source ? 1 : state.sources.length) ? ` (${few(who)})` : ''));
  settle(SECTIONS.head,
    el('h1', total == null ? 'words' : '', total != null && (missing || lost) ? el('small', '', 'at least ') : null,
      el('span', '', total == null ? 'Tokens not reported' : num(total)), el('small', '', ` ${total == null ? '' : 'tokens '}in ${range(state.days)}${who}`)),
    el('dl', 'facts',
      fact(change.pct == null ? change.head : signed(change.pct), change.why + (silent.length ? `; no calls from ${few(silent)} now` : '')),
      fact(num(split ? t.cache_read_share : null, { pct: true }), split ? 'of input was read from cache' : 'read from cache: not every call reported it'),
      split ? fact(num(input.value - read.value), 'input tokens were not read from cache') : fact(atLeast(output.value, output.unknown_rows), 'output tokens'),
      fact(num(t.calls, { full: true }), (lacking ? `calls, ${lacking === t.calls ? 'none' : exact(t.calls - lacking)} with a full usage report` : 'calls, all with a usage report')
        + (models.failed_calls ? `; ${exact(models.failed_calls)} failed` : ''))),
    part.length ? el('p', 'sub part', `All calls are stored only from ${part.join(', ')}, not for all of ${range(state.days)}.`) : null);
}

// ---- lead: can the figures be trusted? ----
// The check is the server's (tokenscope/health.py). This lays it out: one line, with its reasons behind it.
// It is quiet when there are no known gaps, and marked when there are.
const commands = (text) => text.split('`').map((part, i) => (i % 2 ? el('code', 'cmd', part) : part));
const alertIcon = () => { const s = svg('svg', { width: 15, height: 14, 'aria-hidden': 'true' }); s.append(svg('path', { d: 'M7.5 1L14 13H1zM7.5 5.5v3.5M7.5 11v.1', class: 'ico' })); return s; };
function renderData(t, get) {
  const found = t.data_trust, n = found.reasons.length, was = SECTIONS.data.querySelector('details')?.open;
  if (found.state === 'no_data') return settle(SECTIONS.data);  // the lead already says there are no calls
  const checked = disclose('Everything that was checked'), body = checked.lastChild, warn = t.warn;
  const box = disclose('', n ? el('ul', '', found.reasons.map((r) => el('li', '', r + '.'))) : el('p', '', 'This is about what was recorded. It is not proof that nothing is missing.'),
    (t.todo || []).map((x) => el('p', '', commands(x))), checked);
  box.className = 'trust' + (warn ? ' warn ' + found.state : '');
  box.firstChild.replaceChildren(...[warn && alertIcon(), el('b', '', t.headline), n ? `, ${plural(n, 'reason')}` : ''].filter(Boolean));
  // all that `tokenscope health` shows is a slower answer, so it is asked for when somebody looks
  checked.addEventListener('toggle', async () => {
    if (!checked.open || body.childElementCount) return;
    body.replaceChildren(el('p', '', 'Reading what was checked\u2026'));
    const h = await get('health', { days: t.days });
    if (!h) return;
    body.replaceChildren(...h.status === 'ok' ? h.sections.flatMap(([title, lines]) => [el('h4', '', title), el('ul', '', lines.map((x) => el('li', '', commands(x))))])
      : [el('p', '', commands('The details could not be loaded. Run `tokenscope health`.'))]);
  });
  box.open = was || found.state === 'unreadable';
  settle(SECTIONS.data, box);
}

// ---- lead: context now ----
function meters(ctx, chats) {
  return chats.map((c) => {
    const mt = el('div', 'mt ' + slot(c.profile)), idle = c.status === 'idle', at = (v) => Math.min(100, (100 * v) / c.cap) + '%';
    for (const [k, v] of Object.entries({ role: 'meter', 'aria-valuemin': 0, 'aria-valuemax': c.cap, 'aria-valuenow': Math.min(c.context_tokens, c.cap), 'aria-label': `${label(c.profile)} context`,
      'aria-valuetext': `${exact(c.context_tokens)} of ${exact(c.cap)} tokens${c.cap_source === 'default' ? ' (default size)' : ''}, ${c.status}, measured ${ago(c.age_s) || 'at an unknown time'}` })) mt.setAttribute(k, v);
    const fill = el('b', idle ? 'old' : '');
    fill.style.width = at(c.context_tokens);
    mt.append(fill);
    for (const t of [c.handoff_soon ?? ctx.handoff_soon, c.handoff_now ?? ctx.handoff_now]) { const u = el('u'); u.style.left = at(t); mt.append(u); }
    return el('li', '', dot(c.profile), el('span', 'name', short(c.profile)),
      el('span', 'r num', `${compact(c.context_tokens)} of ${compact(c.cap)}, ${idle ? 'old reading, ' : ''}${ago(c.age_s) || 'time unknown'}`), mt);
  });
}
// Every chat past a mark counts, not only the fullest one.
function handoffTitle(chats, name) {
  const now = chats.filter((c) => c.status === 'handoff now'), soon = chats.filter((c) => c.status === 'handoff soon');
  const who = (list) => (list.length < 3 ? list.map((c) => name(c.profile)).join(' and ') : `${list.length} chats`), many = (list) => list.length > 1;
  if (!now.length) return `${who(soon)} ${many(soon) ? 'are' : 'is'} close to a hand-off`;
  return `${who(now)} ${many(now) ? 'need' : 'needs'} a hand-off now${soon.length ? `, and ${soon.length} more ${many(soon) ? 'are' : 'is'} close` : ''}`;
}
// What the section shows: it changes when a reading does, or when its age reads differently.
const ctxKey = (ctx) => JSON.stringify(ctx, (k, v) => (k === 'age_s' ? ago(v) : v));
let ctxShown = null;
function renderCtx(ctx) {
  const chats = ctx.chats || [], a = ctx.attention, live = chats.filter((c) => c.status !== 'idle');
  ctxShown = ctxKey(ctx);
  byId('lead').classList.toggle('hot', !!a);
  const why = new Map();  // one sentence for each reason, however many agents share it
  for (const u of ctx.unread || []) why.set(u.reason, [...(why.get(u.reason) || []), u.profile]);
  const unread = [...why].map(([reason, ids]) => el('p', 'hint', `${chats.length ? 'No context reading for ' : ''}${names(ids)}: ${reason}.`));
  if (!chats.length) return settle(SECTIONS.ctx, el('h2', '', 'No context reading'), unread.length ? unread : el('p', 'hint', 'No main chat call has been recorded yet.'));
  let head = el('h2', '', live.length ? 'No chat is close to a hand-off' : 'No recent context reading');
  if (a) {
    head = el('h2', 'hot-head', alertIcon(), el('span', '', handoffTitle(chats, short)));
  }
  const order = a ? [a, ...chats.filter((c) => c.profile !== a.profile)] : chats, more = order.slice(4);
  const limits = new Set(chats.map((c) => `${compact(c.handoff_soon ?? ctx.handoff_soon)} and ${compact(c.handoff_now ?? ctx.handoff_now)} of ${compact(c.cap)}`));
  settle(SECTIONS.ctx, head, a ? el('p', 'do', 'Start a fresh chat with a short hand-off note before the context fills up.') : null,
    el('ul', '', meters(ctx, order.slice(0, 4))), unread,
    disclose(more.length ? `${plural(more.length, 'more chat')}, and how this is read` : 'How this is read', more.length ? el('ul', '', meters(ctx, more)) : null,
      el('p', 'hint', `The latest main chat of each agent, as of its last recorded call. The two marks on a bar are hand off soon and hand off now: ${[...limits].join('; ')}. `
        + (chats.some((c) => c.cap_source === 'default') ? 'Where the context size of the model is not known, the default size is used. ' : '')
        + `A dashed bar is an old reading, from more than ${Math.round(ctx.stale_s / 3600)} h ago. It never raises a warning.`)));
}

// An open page asks for the context status again while it is visible. Only this section is repainted, and only when what
// it shows has changed; an opened disclosure, keyboard focus and the reader's place on the page are kept.
const POLL_MS = 10000;
async function pollContext() {
  const sec = SECTIONS.ctx, ctl = state.ctl;
  if (document.hidden || sec.hasAttribute('aria-busy')) return;
  const res = await api('context', {}, ctl.signal).catch(() => null);
  if (ctl.signal.aborted || !res || res.status !== 'ok' || ctxKey(res) === ctxShown) return;
  const sel = window.getSelection();
  if (sel && !sel.isCollapsed && sec.contains(sel.anchorNode)) return;  // being copied: repaint on a later poll
  const open = sec.querySelector('details')?.open, focused = sec.contains(document.activeElement);
  steady(sec, () => {
    renderCtx(res);
    const details = sec.querySelector('details');
    if (details && open) details.open = true;
    if (focused) sec.querySelector('summary')?.focus({ preventScroll: true });
  });
}

// ---- timeline ----
// Usage, cache and sessions over the same UTC days, so one chosen day reads all of them. Sessions and the baseline come in
// after the days: undefined while they load, null when they failed.
const tl = { d: null, ctx: null, sizes: undefined, unusual: undefined, day: null, lanes: [] };
const notYet = (b) => b.unrecorded_profiles || [];
const partly = (b) => !!(b.weighted_unknown_rows || notYet(b).length);  // what was recorded is a lower bound
const LISTED = 8, SHOWN = 6;

function upper(s) {
  return s[0].toUpperCase() + s.slice(1);
}
// A heading from a clause: a name at its start keeps its case.
function titleOf(clause) {
  return clause.startsWith('the ') ? upper(clause) : clause;
}
// Who used most, as a clause. `items`: [[id, units]]. Within a tenth of the top nobody leads: the first of a list is not ahead.
function leadClause(items, name, known, word) {
  const sized = items.filter(([, w]) => w > 0).sort((a, b) => b[1] - a[1]), all = sized.reduce((t, [, w]) => t + w, 0), of = known ? 'known usage' : 'usage';
  if (items.length < 2 || !sized.length) return '';
  const near = sized.filter(([, w]) => w >= 0.9 * sized[0][1]), share = Math.round((100 * near.reduce((t, [, w]) => t + w, 0)) / near.length / all);
  if (near.length === 1) return `${name(near[0][0])} accounts for ${share === 100 ? 'nearly all' : share + '%'} of the ${of}`;
  const who = near.length === 2 ? near.map(([id]) => name(id)).join(' and ') : `${near.length} ${word}`;
  return near.length === items.length ? `the ${of} is split about evenly between ${who}` : `${who} lead with about ${share}% of the ${of} each`;
}
// The sentence above the lanes, made only from what the days can carry. `agents`: [[id, units]].
function timelineTitle(buckets, agents, name, long, lost) {
  const known = buckets.filter((b) => b.covered && b.calls && b.weighted), today = buckets[buckets.length - 1];
  if (!buckets.some((b) => b.calls)) return 'No calls on these days';
  if (!known.length) return 'Calls were recorded, but not their usage';
  const unsure = lost || buckets.some((b) => b.weighted_unknown_rows || (b.unrecorded_profiles || []).length);
  const most = Math.max(...known.map((b) => b.weighted)), top = known.filter((b) => b.weighted >= 0.98 * most);
  const lead = leadClause(agents, name, unsure, 'agents'), usage = lead ? '' : ' known usage', on = (b) => (b === today ? 'today' : 'on ' + long(b.day));
  const days = known.length === 1 ? `all ${unsure ? 'known usage' : 'usage'} was ${on(top[0])}`
    : top.length > 2 && top.length === known.length ? `the ${known.length} days with calls were about level`
      : top.length > 2 ? `the ${top.length} heaviest days were about level`
        : top.length === 2 ? (unsure ? `the most${usage} was ${on(top[0])} and ${on(top[1])}` : `${long(top[0].day)} and ${top[1] === today ? 'today' : long(top[1].day)} were the heaviest days`)
          : unsure ? `the most${usage} was ${on(top[0])}` : top[0] === today ? 'today is the heaviest day' : `${long(top[0].day)} was the heaviest day`;
  const text = lead ? `${lead}, and ${days}` : days;
  return lead ? titleOf(text) : upper(text);
}
const dayOf = (i) => (i === tl.d.buckets.length - 1 ? 'today' : dayShort(tl.d.buckets[i].day));

function lane(title, sub, legend, height, paint, last) {
  const where = last ? 'The sessions that began on the chosen day are listed in the day panel.' : 'The table under the lanes has the values.';
  const it = { index: null };
  const plot = chart('plot', (w) => {
    const bs = tl.d.buckets, bw = (w - GUTTER) / bs.length, axis = last || w < 520;
    const s = svg('svg', { width: w, height: height + (axis ? 26 : 0), 'aria-hidden': 'true' });
    const band = svg('rect', { y: 0, width: bw, height, rx: Math.min(8, bw / 3), class: 'band' }), labels = svg('g', { class: 'axis' });
    s.append(band);
    const top = paint(s, w, bw, height) || [];  // marks that must stay above the click targets
    bs.forEach((b, i) => {
      const hit = svg('rect', { x: GUTTER + i * bw, y: 0, width: bw, height, class: 'hit' });
      hit.append(svg('title', {}, dayLine(b)));
      hit.addEventListener('click', () => pick(i));
      s.append(hit);
    });
    s.append(...top, labels);
    it.select = (chosen) => {
      band.setAttribute('x', GUTTER + chosen * bw);
      if (!axis) return;
      const every = Math.ceil(bs.length / Math.max(3, Math.floor((w - GUTTER) / 56)));
      labels.replaceChildren(...bs.flatMap((b, i) => {
        if (i !== chosen && ((bs.length - 1 - i) % every || Math.abs(i - chosen) * bw < 52)) return [];
        return [svg('text', { x: Math.min(w - 16, GUTTER + (i + 0.5) * bw), y: height + 18, 'text-anchor': 'middle', class: i === chosen ? 'on' : '' }, dayOf(i))];
      }));
    };
    it.select(tl.day);
    return s;
  }, `${title}, by UTC day. ${where}`);
  tl.lanes.push(it);
  return el('div', 'lane', el('div', 'lt', el('h3', '', title), el('p', '', sub), legend), plot);
}
// A day the record does not reach is an open bracket on the baseline, never a bar.
const gap = (s, x, bw, y) => s.append(svg('path', { d: `M${x + bw * 0.22},${y - 6}v6h${bw * 0.56}v-6`, class: 'gap' }));
const dayLine = (b) => `${dayLong(b.day)}: ${!b.covered ? 'not recorded' : !b.calls ? 'no calls' : `${b.weighted == null ? 'usage not reported' : `${partly(b) ? 'at least ' : ''}${compact(b.weighted)} weighted units`}, ${plural(b.calls, 'call')}`}`;

function usageLane(agents) {
  const bs = tl.d.buckets, all = sum(agents.map(([, w]) => w || 0)), order = new Map([...slots.keys()].map((id, i) => [id, i]));
  const unsure = new Set(bs.flatMap((b) => Object.entries(b.agents || {}).filter(([, a]) => a.weighted_unknown_rows).map(([id]) => id)));
  const rows = [...agents].sort((a, b) => (order.get(a[0]) ?? 99) - (order.get(b[0]) ?? 99)).map(([id, w]) => {
    const line = [dot(id), el('span', 'name', short(id)), orMore(w, unsure.has(id)), el('span', 'p num', w && all ? (w / all < 0.005 ? '<1' : Math.round((100 * w) / all)) + '%' : '')];
    if (state.source) return el('li', '', el('div', 'it', line));
    const b = button('', '', () => applyPick(id));
    b.append(...line);
    b.title = `Show only ${label(id)}`;
    return el('li', '', b);
  });
  const legend = [el('ul', 'lg', rows.slice(0, SHOWN)), rows.length > SHOWN ? disclose(plural(rows.length - SHOWN, 'more agent'), el('ul', 'lg', rows.slice(SHOWN))) : null,
    state.source ? button('lnk', 'Show all agents', () => applyPick('')) : null];
  // the plot grows with a long legend, so that the lane has no hole
  const height = Math.min(320, Math.max(208, 70 + sum(agents.slice(0, SHOWN).map(([id]) => 8 + 20 * Math.ceil(short(id).length / 24)))));
  return lane('Usage by agent', agents.length > 1 ? 'Weighted units, and the share of each' : 'Weighted units', legend, height, (s, w, bw, h) => {
    const max = nice(Math.max(1, ...bs.map((b) => b.weighted || 0))), y = (v) => h - ((h - TOP) * v) / max, bar = Math.max(2, Math.min(28, bw * 0.6));
    if (all) { rule(s, w, y(max), compact(max)); rule(s, w, y(max / 2), compact(max / 2)); }
    rule(s, w, h, null, 'base');
    bs.forEach((b, i) => {
      const x = GUTTER + (i + 0.5) * bw - bar / 2;
      if (!b.covered) return gap(s, GUTTER + i * bw, bw, h);
      if (b.calls && b.weighted == null) return s.append(svg('rect', { x, y: h - 34, width: bar, height: 34, class: 'unk' }));
      const parts = new Map();  // agents that share the last colour are one part
      for (const [id, a] of Object.entries(b.agents || {}).sort((p, r) => (order.get(p[0]) ?? 99) - (order.get(r[0]) ?? 99))) if (a.weighted) parts.set(slot(id), (parts.get(slot(id)) || 0) + a.weighted);
      let v = 0, k = 0;
      for (const [cls, units] of parts) {
        const foot = y(v), head = y(v + units);
        s.append(svg('path', { d: barPath(x, head, bar, Math.max(1, foot - head - (k ? 2 : 0)), ++k === parts.size ? 5 : 0), class: 'f ' + cls }));
        v += units;
      }
      if (b.calls && partly(b)) s.append(svg('path', { d: `M${x},${y(v) - 4}v-9h${bar}v9`, class: 'unk' }));
    });
  });
}
function cacheLane() {
  const bs = tl.d.buckets, read = bs.map((b) => b.cache?.read_units || 0), again = bs.map((b) => b.cache?.rebuilt_units || 0);
  const calls = sum(bs.map((b) => b.calls || 0)), unknown = sum(bs.map((b) => b.cache?.unknown_calls || 0));
  // A provider such as Codex reports what it read and never what it wrote: rebuilds are then unknown, not 0.
  const unsaid = sum(bs.map((b) => b.cache?.rebuild_unknown_calls || 0)), dark = calls && unsaid === calls;
  const row = (cls, text, value) => el('li', '', el('div', 'it', sq(cls), el('span', '', text), value));
  const text = calls && unknown === calls ? 'No call here reported what it read from the cache.'
    : `Units read from the cache, above the line. ${dark ? 'Rebuilds are unknown: no call here reported what it wrote.' : 'Below it, calls that wrote 30K tokens or more to it, most often after a pause.'}${unknown ? ` ${plural(unknown, 'call')} did not report it.` : ''}${
      !dark && unsaid > unknown ? ` ${plural(unsaid - unknown, 'call')} did not report what they wrote, so rebuilds may be missing.` : ''}`;
  return lane('Cache', text, unknown === calls ? null : el('ul', 'lg', row('cr', 'read', num(sum(read))), row('ch', 'rebuilt', dark ? 'not reported' : atLeast(sum(again), unsaid))), 124, (s, w, bw, h) => {
    const up = nice(Math.max(...read) || Math.max(...again) / 4 || 1), down = Math.max(...again, up * 0.2) * 1.12;
    const zero = TOP + ((h - TOP) * up) / (up + down), k = (zero - TOP) / up, bar = Math.max(2, Math.min(28, bw * 0.6));
    if (sum(read)) rule(s, w, TOP, compact(up));
    rule(s, w, zero, null, 'base');
    bs.forEach((b, i) => {
      const x = GUTTER + (i + 0.5) * bw - bar / 2;
      if (!b.covered) return gap(s, GUTTER + i * bw, bw, zero);
      if (b.calls && b.cache?.unknown_calls === b.calls) return s.append(svg('rect', { x, y: zero - 12, width: bar, height: 12, class: 'unk' }));
      if (read[i]) s.append(svg('path', { d: barPath(x, zero - read[i] * k, bar, Math.max(1, read[i] * k), 4), class: 'f cr' }));
      if (b.calls && b.cache?.rebuilds === null) s.append(svg('rect', { x, y: zero + 4, width: bar, height: 8, class: 'unk' }));
      if (again[i]) s.append(svg('path', { d: barPath(x, zero + 1, bar, Math.max(2, again[i] * k), 4, false), class: 'f ch' }));
    });
  });
}
// The hand-off mark and the context size where every chat in scope shares them; null where they differ.
function sharedLimit(ctx) {
  const all = new Set((ctx?.chats || []).map((c) => `${c.handoff_soon ?? ctx.handoff_soon}/${c.cap}`));
  if (!ctx || all.size > 1) return null;
  const [soon, cap] = all.size ? [...all][0].split('/').map(Number) : [ctx.handoff_soon, ctx.cap];
  return { soon, cap };
}
function sessionLane() {
  const bs = tl.d.buckets, title = 'Largest prompt per session', sizes = tl.sizes && tl.sizes.sizes, limit = sharedLimit(tl.ctx);
  const from = Date.parse(bs[0].day + 'T00:00:00Z'), to = from + bs.length * 864e5;
  const drawn = sizes ? sizes.sessions.filter((s) => Date.parse(s.first_call) >= from) : [];
  const early = sizes ? sizes.sessions.length - drawn.length : 0;
  let text = tl.sizes === undefined ? 'Reading the sessions\u2026' : tl.sizes === null ? 'The sessions could not be loaded.' : !drawn.length ? 'No session reported the size of its prompts.' : '';
  if (drawn.length) {
    const over = limit ? drawn.filter((s) => s.peak_prompt_tokens >= limit.soon).length : 0;
    text = (limit ? `${over ? exact(over) : 'None'} of ${plural(drawn.length + sizes.left_out, 'session')} passed the hand-off mark, the dashed line at ${compact(limit.soon)}.`
      : `${plural(drawn.length + sizes.left_out, 'session')}. The context size differs by agent, so there is no one hand-off mark.`)
      + (sizes.left_out ? ` The ${exact(drawn.length)} largest are drawn.` : '') + (early ? ` ${exact(early)} more began before the first day.` : '') + (sizes.size_unknown ? ` ${exact(sizes.size_unknown)} more did not report a size.` : '');
  }
  return lane(title, text, null, 150, (s, w, bw, h) => {
    const peak = Math.max(1, ...drawn.map((q) => q.peak_prompt_tokens)), cap = limit ? limit.cap : 0, max = peak > cap ? nice(peak) : cap, y = (v) => h - ((h - TOP) * v) / max;
    rule(s, w, h, null, 'base');
    if (drawn.length && limit) rule(s, w, y(limit.soon), compact(limit.soon), 'lim');
    if (drawn.length && !(limit && limit.soon / max > 0.8)) rule(s, w, y(max), compact(max));
    bs.forEach((b, i) => { if (!b.covered) gap(s, GUTTER + i * bw, bw, h); });
    const crowd = drawn.length / (w - GUTTER), r = crowd > 0.5 ? 3 : crowd > 0.2 ? 4 : 5.5;  // sessions for each pixel of width
    return drawn.map((q) => {
      const t = Date.parse(q.first_call), c = svg('circle', { cx: GUTTER + ((w - GUTTER) * (t - from)) / (to - from), cy: y(q.peak_prompt_tokens), r, 'stroke-width': r > 5 ? 2 : 1, class: 'pt f ' + slot(q.profile) });
      c.append(svg('title', {}, `${q.session}, ${short(q.profile)}: ${exact(q.peak_prompt_tokens)} tokens`));
      c.addEventListener('click', () => pick(Math.floor((t - from) / 864e5)));
      return c;
    });
  }, true);
}

// Previous day, a menu of days, next day. Two of them exist (beside the lanes, and above them on small screens).
function dayPicker() {
  const bs = tl.d.buckets;
  const select = el('select', '', bs.map((b, i) => set(el('option', '', `${dayLong(b.day)}${i === bs.length - 1 ? ', today' : ''}`), { value: i })));
  select.setAttribute('aria-label', 'Day');
  select.addEventListener('input', () => pick(select.selectedIndex));
  const step = (d, name, by) => { const b = button('btn step', '', () => pick(tl.day + by)); b.append(chevron(d)); b.setAttribute('aria-label', name); return b; };
  const back = step('M6 1L2 6l4 5', 'Previous day', -1), next = step('M2 1l4 5-4 5', 'Next day', 1);
  return { node: el('div', 'ih', back, select, next), sync() { select.selectedIndex = tl.day; back.setAttribute('aria-disabled', tl.day === 0); next.setAttribute('aria-disabled', tl.day === bs.length - 1); } };  // disabled would drop the keyboard's place
}
function pick(i) {
  if (i < 0 || i >= tl.d.buckets.length) return;
  tl.day = i;
  for (const l of tl.lanes) l.select?.(i);
  readDay();
  tl.say.textContent = dayLine(tl.d.buckets[i]);
}
function usualLine(day) {
  if (tl.unusual === undefined) return 'Reading your baseline\u2026';
  const found = tl.unusual && (tl.unusual.days || []).find((x) => x.day === day), all = found ? Object.entries(found.metrics) : [];
  const why = all.length ? all[0][1].reason : tl.unusual?.excluded?.partial_start_day === day ? 'only part of it is recorded' : null;
  const off = all.filter(([, m]) => m.flagged);
  // A flat or zero baseline gives no score, and the value was judged all the same.
  const [open, known] = [true, false].map((want) => all.filter(([, m]) => (m.score == null && !m.flagged && !/baseline$/.test(m.reason || '')) === want));
  const rest = open.length ? ` Not judged: ${open.map(([k, m]) => titled(k) + (m.reason ? ` (${m.reason})` : '')).join(', ')}.` : '';
  if (off.length) return off.map(([k, m]) => `Unusually ${m.direction || 'different'} ${titled(k)}: ${fmt(k, m.value)}, usually ${fmt(k, m.baseline_median) ?? 'unknown'}.`).join(' ') + rest;
  if ((found && found.judged) || all.some(([, m]) => m.score != null)) return `${rest && known.length ? upper(known.map(([k]) => titled(k)).join(' and ')) + ' within' : 'Within'} the usual range.${rest}`;
  if (tl.unusual && !found && day === tl.d.buckets[tl.d.buckets.length - 1].day) return 'Today is judged when it has ended.';
  return tl.unusual ? `Could not be judged${why ? ': ' + why : ''}.` : 'The baseline could not be loaded.';
}
function readDay() {
  const bs = tl.d.buckets, b = bs[tl.day], c = b.cache || {}, last = tl.day === bs.length - 1;
  for (const p of tl.pickers) p.sync();
  tl.brief.replaceChildren(b.covered ? el('span', '', atLeast(b.weighted, partly(b)), ' units', el('span', 'o', ', ' + plural(b.calls, 'call'))) : 'not recorded');
  const kv = (...rows) => el('dl', 'kv', rows);
  const line = (mark, text, value, cls) => el('div', '', mark, el('dt', cls || 'name', text), el('dd', 'num', value));
  if (!b.covered) return tl.panel.replaceChildren(el('div', '', el('p', 'big', 'Not recorded'), el('p', '', (notYet(b).length ? `The record of ${names(notYet(b))} starts later. ` : 'The record starts later. ') + 'This day is unknown, not zero.')));
  const full = bs.filter((x) => x.covered && x.calls && x.weighted != null), rank = full.filter((x) => x.weighted > b.weighted).length + 1;
  const about = [plural(b.calls, 'call') + (b.failed_calls ? `, ${exact(b.failed_calls)} failed` : '') + '.',
    b.calls && b.weighted != null && full.length > 1 ? `${rank === 1 ? 'Heaviest' : 'Number ' + rank} of ${full.length} days with known usage.` : '',
    b.weighted_unknown_rows ? (b.weighted == null ? 'None of them reported usage.' : `${b.weighted_unknown_rows === b.calls ? 'None of them reported' : exact(b.weighted_unknown_rows) + ' of them did not report'} all of their usage.`) : '',
    notYet(b).length ? `${names(notYet(b))} not recorded yet.` : '', last ? 'Today is still running.' : ''].filter(Boolean).join(' ');
  const agents = Object.entries(b.agents || {}).sort((x, y) => (y[1].weighted || 0) - (x[1].weighted || 0));
  const of = tl.sizes && tl.sizes.sizes.sessions.filter((s) => s.first_call.slice(0, 10) === b.day), cut = tl.sizes && tl.sizes.sizes.left_out;
  const session = (s) => {
    const open = tl.sizes.sessions.some((x) => x.session === s.session && x.profile === s.profile);
    return line(dot(s.profile), open ? button('lnk id', s.session, () => openSession(s)) : s.session, compact(s.peak_prompt_tokens) + ' peak', 'id');
  };
  tl.panel.replaceChildren(
    el('div', '', el('p', 'big', partly(b) && b.weighted != null ? el('small', '', 'at least ') : null, b.calls && b.weighted == null ? 'Not reported' : num(b.calls ? b.weighted : 0), b.calls && b.weighted == null ? null : el('small', '', ' weighted units')), el('p', '', about)),
    el('div', '', agents.length ? [el('h3', '', 'By agent'), kv(agents.slice(0, LISTED).map(([id, a]) => line(dot(id), short(id), atLeast(a.weighted, a.weighted_unknown_rows)))),
      agents.length > LISTED ? el('p', '', `and ${plural(agents.length - LISTED, 'smaller agent')}`) : null] : null,
    b.calls ? [el('h3', '', 'Cache'), kv(line(null, 'Input read from cache', num(b.cache_read_share, { pct: true })),
      line(null, 'Rebuilds', c.rebuilds == null ? 'not reported' : c.rebuilds ? `${c.rebuild_unknown_calls ? 'at least ' : ''}${exact(c.rebuilds)} (${compact(c.rebuilt_tokens)} tokens)` : c.rebuild_unknown_calls ? 'none reported' : 'none'),
      c.unknown_calls ? line(null, 'Calls that did not report it', exact(c.unknown_calls)) : null,
      c.rebuild_unknown_calls > c.unknown_calls ? line(null, 'Calls that did not report writes', exact(c.rebuild_unknown_calls)) : null)] : null),
    el('div', '', of && (of.length || !cut) ? [el('h3', '', `Sessions started${of.length ? ` (${cut ? 'at least ' : ''}${of.length})` : ''}`), of.length ? kv(of.slice(0, 4).map(session)) : el('p', '', 'None with a reported size.'),
      of.length > 4 ? el('p', '', `and ${of.length - 4} smaller`) : null] : null,
    el('h3', '', 'Against your own baseline'), el('p', '', usualLine(b.day))));
}

// The unit is said where it is first used; the whole formula opens below the lanes.
function unitLine(models) {
  const w = models && models.weights;
  return w && w.uncached === 1 ? ` Usage is in weighted units: a new input token counts 1, one read from cache ${w.cache_read}, an output token ${w.output}.` : '';
}
function weightsText(models) {
  const w = models && models.weights;
  if (!w) return 'Weighted units add up input, output, cache-read and cache-write tokens with fixed weights.';
  return `Weighted units = ${Object.entries(w).map(([k, v]) => `${v} \u00d7 ${titled(k)}`).join(' + ')} tokens${models.model_multipliers ? ', times any model multipliers you configured' : ''}. `
    + 'They let you compare usage across days, agents and models. They are not a price, a bill or a saving.';
}
function renderTrend(d, ctx, models) {
  const sec = SECTIONS.trend, bs = d.buckets, keep = tl.d && tl.d.buckets[tl.day]?.day;
  Object.assign(tl, { d, ctx, lanes: [] });
  if (!bs.some((b) => b.covered)) return settle(sec, stateBox('Nothing is recorded for these days', 'The record starts after this range, or no agent has been imported yet.', GET_DATA));
  const kept = bs.findIndex((b) => b.day === keep);
  tl.day = kept >= 0 ? kept : bs.reduce((m, b, i) => ((b.weighted ?? (b.calls ? 0 : -1)) > (bs[m].weighted ?? (bs[m].calls ? 0 : -1)) ? i : m), bs.length - 1);
  const totals = new Map();
  for (const b of bs) for (const [id, a] of Object.entries(b.agents || {})) totals.set(id, a.weighted == null ? totals.get(id) ?? null : (totals.get(id) || 0) + a.weighted);
  const agents = [...totals].sort((x, y) => (y[1] || 0) - (x[1] || 0));
  tl.pickers = [dayPicker(), dayPicker()];
  tl.brief = el('p', '');
  tl.panel = el('div', 'dp');
  tl.say = el('p', 'sr');
  tl.say.setAttribute('role', 'status');
  const key = [];
  if (bs.some((b) => b.calls && b.weighted != null && partly(b))) key.push(el('span', '', el('i', 'capm'), 'a lower bound: some usage is missing'));
  if (bs.some((b) => b.calls && b.weighted == null)) key.push(el('span', '', el('i', 'outm'), 'calls that did not report usage'));
  if (bs.some((b) => b.calls && b.weighted != null && b.cache?.rebuilds === null)) key.push(el('span', '', el('i', 'outm'), 'below the cache line: rebuilds not reported'));
  if (bs.some((b) => !b.covered)) key.push(el('span', '', el('i', 'brm'), 'not recorded, so unknown'));
  const values = bs.map((b) => cells([dayLong(b.day), ...(b.covered ? [exact(b.calls), atLeast(b.weighted, partly(b)), atLeast(b.input_tokens, b.unknown_rows?.input_tokens), atLeast(b.output_tokens, b.unknown_rows?.output_tokens),
    num(b.cache_read_share, { pct: true }), atLeast(b.cache?.rebuilds, b.cache?.rebuild_unknown_calls)] : ['not recorded', '', '', '', '', ''])]));
  tl.last = sessionLane();
  tl.more = disclose('Unusual days and sessions', el('p', 'hint', 'Reading your baseline\u2026'));
  tl.more.id = 'unusual';
  sec.classList.toggle('roomy', agents.some(([id]) => short(id).length > 16));
  const side = el('aside', 'insp', tl.pickers[0].node, tl.panel);
  side.setAttribute('aria-label', 'The chosen day');
  settle(sec, el('div', 'lanes',
    el('div', 'tlh', el('h2', '', timelineTitle(bs, agents, short, dayLong, !!d.unreadable_ledgers)),
      el('p', 'sub', `The last ${d.days} UTC days: choose one to read it.${unitLine(models)}`)),
    el('div', 'mini', tl.pickers[1].node, tl.brief), usageLane(agents), cacheLane(), tl.last, tl.say,
    key.length ? el('div', 'key tlk', key) : null,
    el('div', 'tlm', disclose('Exact values by day', table('Usage by UTC day', ['UTC day', 'Calls', 'Weighted units', 'Input', 'Output', 'Read from cache', 'Rebuilds'], values)),
      tl.more, disclose('What a weighted unit is', el('p', 'hint', weightsText(models))))), side);
  readDay();
  if (tl.unusual !== undefined) drawUnusual();
}
// The sessions arrived (null: they failed). Only their lane and the day panel change; both keep their height.
function gotSessions(d) {
  tl.sizes = d;
  if (!tl.last) return;
  tl.lanes.pop();
  const now = sessionLane();
  tl.last.replaceWith(now);
  drawNew();
  tl.last = now;
  readDay();
}
function gotUnusual(d) {
  tl.unusual = d;
  if (tl.more) { drawUnusual(); readDay(); }
}

// ---- unusual activity ----
// The primary line never says "0 unusual" unless something was actually scored (assessment === 'assessed').
function anomalyLine(d) {
  const s = d.summary || {};
  const as = d.assessment || { days: s.metrics_scored ? 'assessed' : 'insufficient_history',
    sessions: !s.sessions_considered ? 'nothing_to_assess' : s.sessions_considered - (s.sessions_unscored || 0) > 0 ? 'assessed' : 'insufficient_history' };
  const n = (k, word) => `${k || 0} unusual ${word}${k === 1 ? '' : 's'}`;
  const kinds = Object.entries(d.judged || {}).filter(([, k]) => k.of && (k.unusual == null || Object.keys(k.not_judged).length)).map(([name, k]) => `${name[0].toUpperCase() + name.slice(1)}: ${k.said}.`).join(' ');
  if (d.judged) {
    const said = [['days', 'day'], ['sessions', 'session']].filter(([k]) => d.judged[k].unusual != null).map(([k, word]) => n(d.judged[k].unusual, word));
    return [said.join(' \u00b7 ') || 'Unusual activity could not be judged', said.length > 0, kinds || (d.judged.sessions.of ? null : 'No sessions in this window to assess.')];
  }
  if (as.days !== 'assessed' && as.sessions !== 'assessed') return ['Not enough history yet to assess unusual activity', false, null];
  const done = [], notYet = [];
  if (as.days === 'assessed') done.push(n(s.days_flagged, 'day')); else notYet.push('days');
  if (as.sessions === 'assessed') done.push(n(s.sessions_flagged, 'session'));
  else if (as.sessions === 'insufficient_history') notYet.push('sessions');
  const sub = [notYet.length ? `Not enough history yet to assess ${notYet.join(' or ')}.` : null,
    as.sessions === 'nothing_to_assess' ? 'No sessions in this window to assess.' : null].filter(Boolean).join(' ');
  return [done.join(' \u00b7 '), true, sub || null];
}
// What the heading speaks for. A value can be judged without a score, so this counts what was judged, not what was scored.
function judgedLine(d, exact) {
  const of = (k, word) => `${exact(d.judged[k].judged)} of ${exact(d.judged[k].of)} ${word}`;
  return d.judged ? `Judged: ${of('days', 'days')}, ${of('sessions', 'sessions')}. A value equal to a flat baseline is judged without a score.` : '';
}
const fmt = (name, v) => (v == null ? null : /share|rate/.test(name) ? Math.round(v * 100) + '%' : compact(v));
function drawUnusual() {
  const d = tl.unusual, body = tl.more.lastChild, head = tl.more.firstChild;
  if (!d) { head.textContent = 'Unusual days and sessions'; return body.replaceChildren(el('p', 'hint', 'The baseline could not be loaded. Use Refresh to try again.')); }
  const [lead, , sub] = anomalyLine(d), s = d.summary || {}, rows = [];
  const add = (what, metrics, all) => { for (const [k, m] of Object.entries(metrics)) if (all || m.flagged) rows.push(cells([what, titled(k), `${fmt(k, m.value)} (${m.direction || 'off'})`, fmt(k, m.baseline_median) ?? 'unknown', m.reason || ''], 2)); };
  for (const x of d.days || []) add(dayLong(x.day), x.metrics);
  for (const x of d.sessions || []) add(el('span', '', dot(x.profile), ' ', el('span', 'id', x.session), ' ', short(x.profile)), x.metrics, true);
  head.textContent = lead;
  const skipped = Object.entries(s.metrics_not_scored || {}).map(([k, v]) => `${exact(v)} metric-days: ${k}`).join('; ');
  body.replaceChildren(...[sub ? el('p', 'hint', sub) : null,
    rows.length ? table('Unusual days and sessions', ['Day or session', 'Measure', 'Value', 'Usually', ['', 'o']], rows, 2) : null,
    el('p', 'hint', `Compared with your own baseline over ${d.window?.days ?? d.days ?? 14} days. A day is judged only when at least ${d.min_baseline} covered days come before it. `
      + `${judgedLine(d, exact)}${skipped ? ` Without a score: ${skipped}.` : ''}`)].filter(Boolean));
}

// ---- findings ----
// What to say where tool results were not all read: '' when they were. Without it an empty list reads as good news.
function unread(cov) {
  const who = cov?.not_checked || [];
  return who.length ? `Tool output ${cov.status === 'partial' ? 'partly checked' : 'not checked'} (${who.map(short).join(', ')}): repeated reads and large results may be missing.` : '';
}
const evidence = (ev) => Object.entries(ev || {}).filter(([, v]) => typeof v === 'number' || typeof v === 'string').map(([k, v]) => `${titled(k)} ${typeof v === 'number' ? compact(v) : v}`).join(', ');
const PLACES = {  // where on this page a finding's own command would have looked
  'tokenscope tools': ['sec-tools', 'See the tools', () => { byId('tools-report').open = true; }], 'tokenscope sessions': ['sec-sessions', 'See the sessions'],
  'tokenscope anomalies': ['sec-trend', 'See the unusual days', () => { if (tl.more) tl.more.open = true; }], 'tokenscope waste': ['sec-trend', 'See the days'], 'tokenscope models': ['sec-tools', 'See the models'],
};
// A row: findings with the same advice, as the engine put them together (`parts` of a problem), under its headline.
function findingRow(group, head = group[0].p.headline, level = 'h3') {
  const [f] = group, detail = [];
  const row = (k, values) => { const all = [...new Set(values.flat().filter(Boolean))]; if (all.length) detail.push(el('div', '', el('dt', '', k), el('dd', '', all.join(' \u00b7 ')))); };
  row('Rule', group.map((x) => x.title && x.title !== x.p.headline && `${x.rule ? x.rule + ': ' : ''}${x.title}`));
  row('Evidence', group.map((x) => x.plain && x.impact));
  row('Why it was raised', group.map((x) => x.reason));
  row('Possible cause', group.map((x) => x.cause));
  row('Other explanations', group.map((x) => x.alternatives));
  row('Trade-offs', group.map((x) => (x.tradeoffs || []).length ? x.tradeoffs : x.risk));
  row('How to check it worked', group.map((x) => x.verify));
  row('Limits of this finding', group.map((x) => x.limitations));
  const closer = [...new Set(group.flatMap((x) => [x.inspect, x.id && `tokenscope optimise --explain ${x.id}`]).filter(Boolean))];
  if (closer.length) detail.push(el('div', '', el('dt', '', 'Look closer'), el('dd', '', closer.map((c) => [el('code', 'cmd', c), ' ']))));
  const [id, text, open] = PLACES[f.inspect] || [], link = id && set(el('a', 'lnk', text), { href: '#' + id });
  if (open) link.addEventListener('click', open);
  // the names stand in the headline, or before what was seen of each
  const many = group.length > 1, about = (x) => (x.p.about || []).map(short), inHead = f.p.pattern;
  const rel = (x) => x.relation_text && el('p', 'hint', upper(x.relation_text)), alike = group.every((x) => x.relation_text === f.relation_text);
  const ev = (x) => el('span', 'ev', sq(x.p.measured ? 'ck' : 'est'), x.p.evidence), same = group.every((x) => x.p.evidence === f.p.evidence);
  const seen = (x) => (about(x).length && (many || !inHead) ? [el('b', '', about(x).join(', ') + ': '), x.p.observation] : upper(x.p.observation));
  return el('li', '', el('div', '', el(level, '', head), group.map((x) => [x.p.observation && el('p', 'obs', seen(x)), same ? null : ev(x), alike ? null : rel(x)]), same ? ev(f) : null, alike ? rel(f) : null), el('p', 'do', el('b', '', 'What to do'), ' ', f.action), el('div', 'go', link),
    detail.length ? disclose('Why it is listed', el('dl', 'why', detail)) : null);
}
// A problem of the engine: what to do first on top, then what else was found with it. Nothing is grouped here.
function problemRow(problem, byId) {
  const parts = problem.parts.map((x) => [x.findings.map((id) => byId.get(id)).filter(Boolean), x.headline]).filter(([g]) => g.length);
  const [[first, head], ...rest] = parts, row = findingRow(first, head), left = problem.findings.filter((id) => !byId.has(id)).length;
  if (problem.note) row.append(el('div', 'also', el('p', 'hint', problem.note), rest.length ? el('ul', 'finds', rest.map(([g, h]) => findingRow(g, h, 'h4'))) : null,
    left ? el('p', 'hint', `${plural(left, 'more finding')}: `, el('code', 'cmd', `tokenscope optimise --explain ${problem.id}`)) : null));
  return row;
}
// Under the lead: the first finding, so that what to do next is said before anybody scrolls.
function pointTo(text, more) {
  byId('first').replaceChildren(...(text ? [el('span', '', 'Look at first: '), set(el('a', 'lnk', text), { href: '#sec-look' }), more ? `, and ${exact(more)} more` : ''] : []));
}
function renderLook(opt, rec, overview) {
  let items = (opt.findings || []).map((f) => ({ ...f, p: f.plain || { headline: f.title, observation: f.impact, evidence: titled(f.evidence_level), measured: f.evidence_level === 'observed' } }));
  if (!items.length) items = ((rec && rec.recommendations) || []).filter((r) => r.kind !== 'context').map((r) => ({ action: r.action, p: { headline: r.title, observation: evidence(r.evidence), evidence: titled(r.confidence || 'estimate'), measured: r.confidence === 'measured' } }));
  const cov = opt.tool_output || (rec && rec.tool_output), gap = unread(cov), byId = new Map(items.map((f) => [f.id, f]));
  const rows = opt.problems?.length ? opt.problems.map((p) => problemRow(p, byId)) : items.map((f) => findingRow([f]));
  const notes = [gap || (cov?.status === 'checked' ? 'Tool output was checked for every agent in this range.' : ''),
    opt.coverage?.retention_limited && !Object.keys(overview?.stored_from || {}).length ? `${opt.coverage.covered_days < 1 ? 'Less than one' : 'About ' + Math.round(opt.coverage.covered_days)} of ${plural(opt.coverage.requested_days, 'day')} could be looked at: older calls are not stored.` : ''].filter(Boolean);
  // one that says itself that the evidence is missing is listed below, but nobody is sent to it
  pointTo(rows.length && items[0].evidence_level !== 'insufficient_evidence' ? rows[0].querySelector('h3').textContent : '', rows.length - 1);
  if (!rows.length) {
    return settle(SECTIONS.look, stateBox(gap ? 'Not everything was checked' : 'Nothing stands out',
      `No rule found a pattern strong enough to act on in ${range(state.days)}. That is not proof there is nothing to improve: short or sparse history cannot support a finding.`), notes.map((t) => el('p', 'hint', t)));
  }
  settle(SECTIONS.look, el('div', '', el('h2', '', 'What to look at first'), el('p', 'sub', opt.order || 'Ordered by strength of evidence. Sizes measure different things and are not compared.')),
    el('ol', 'finds', rows.slice(0, 3)), rows.length > 3 ? disclose(`Show ${plural(rows.length - 3, 'more problem')}`, el('ol', 'finds', rows.slice(3))) : null,
    notes.length ? el('div', 'notes', notes.map((t) => el('p', 'hint', t))) : null);
}

// ---- context: what fills a prompt ----
// It reads session files, so it is asked for only when the section comes into view.
const SOURCES = { hermes: 'Hermes', 'claude-code': 'Claude Code', codex: 'Codex', opencode: 'OpenCode', sdk: 'SDK agents' };
function contextTitle(parts, source) {
  const top = parts.filter((p) => p.est_tokens).slice(0, 2).map((p) => p.component);
  return !top.length ? 'What fills the context' : `${source ? `In ${source}, ` : ''}${top.join(' and ')} ${top.length > 1 ? 'are the largest parts' : 'is the largest part'} of the context that can be named`;
}
function promptBar(l, ctx) {
  const chat = (ctx?.chats || []).find((c) => c.profile === l.profile), size = l.measured_prompt_tokens, known = chat ? chat.cap : l.profile.startsWith('agent:') ? null : ctx?.cap;
  const cap = known && known >= size ? known : null, whole = cap || size, soon = cap && (chat ? chat.handoff_soon ?? ctx.handoff_soon : ctx.handoff_soon);
  const parts = [...l.components.map((c) => ['t', c.component, c.est_tokens]), ...(l.unexplained_tokens ? [['un', 'not named', l.unexplained_tokens]] : [])];
  const list = (all) => el('ul', 'wl', all.map(([cls, name, v]) => el('li', '', sq(cls === 't' ? 'est' : 'unn'), el('span', 'name', name), num(v))));
  if (l.unexplained_tokens == null) return [el('p', 'hint', 'The estimate of the parts is larger than the measured prompt, so they are listed and not drawn as shares of it.'), list(parts)];
  return chart('prompt', (w) => {
    const bar = el('div', 'wbar'), axis = el('div', 'wax'), rest = [];
    for (const part of parts) {
      const [cls, name, v] = part, px = (w * v) / whole, fits = px > name.length * 7.4 + 18;
      if (!fits) rest.push(part);
      const d = el('div', cls, fits ? [el('b', '', name), num(v)] : null);
      d.style.width = (100 * v) / whole + '%';
      d.title = `${name}: ${exact(v)} tokens`;
      if (px >= 2) bar.append(d);
    }
    const mark = (v, text, cls) => { const m = el('span', cls, text); m.style.left = (100 * v) / whole + '%'; axis.append(m); };
    mark(0, '0', 'l');
    if (soon && soon < cap) mark(soon, [el('em', '', 'hand off, '), compact(soon)], '');
    mark(whole, [el('em', '', cap ? 'limit, ' : 'this prompt, '), compact(whole)], 'e');
    return [bar, axis, rest.length ? list(rest) : ''];
  });
}
function renderContext(data, ctx) {
  const all = data.sources, able = all.filter((s) => s.components && s.components.parts.length);
  const unable = all.filter((s) => !able.includes(s)).map((s) => el('p', 'hint', `${SOURCES[s.source] || s.source}: not checked. ${s.support.reason ? s.support.reason[0].toUpperCase() + s.support.reason.slice(1) + '.' : 'No tool results or loaded files were recorded.'}`));
  if (!able.length) return settle(SECTIONS.context, el('h2', '', 'What fills the context'), all.length ? unable : el('p', 'hint', `No main chat call in ${range(state.days)}.`));
  const size = (x) => x.largest_request?.measured_prompt_tokens || 0;  // the first one shown is where the largest prompt is
  const s = able.find((x) => x.source === state.contextOf) || able.reduce((a, b) => (size(b) > size(a) ? b : a)), l = s.largest_request, parts = s.components.parts;
  const tabs = able.length > 1 ? el('div', 'tabs', able.map((x) => {
    const b = button('btn', SOURCES[x.source] || x.source, () => { state.contextOf = x.source; renderContext(data, ctx); SECTIONS.context.querySelector('.tabs [aria-pressed=true]').focus(); });
    b.setAttribute('aria-pressed', x === s);
    return b;
  })) : null;
  const most = Math.max(1, ...parts.map((p) => p.est_resent_tokens));
  const rows = [...parts].sort((a, b) => b.est_resent_tokens - a.est_resent_tokens).map((p) => {
    const bar = el('div', 'hb');
    bar.style.width = (100 * p.est_resent_tokens) / most + '%';
    const row = cells([p.component, p.est_resent_tokens ? bar : '', least(p.est_resent_tokens, p.image_results && !p.est_resent_tokens), least(p.est_tokens, p.image_results), p.est_tokens && !p.image_results ? Math.round(p.est_resent_tokens / p.est_tokens) + '\u00d7' : num(null)]);
    row.children[1].className = 'w';
    row.children[3].className = 'o';
    return row;
  });
  const head = ['Part', '', 'Sent again', ['Entered once', 'o'], 'Times'];
  settle(SECTIONS.context, el('div', '', el('h2', '', contextTitle(parts, tabs && (SOURCES[s.source] || s.source))),
    el('p', 'sub', 'What enters the context stays there and is sent again with every later call. The size of a prompt is measured. The sizes of its parts are estimated from the length of their text.')), tabs,
    l ? el('div', '', el('h3', '', 'The largest prompt, opened: ', num(l.measured_prompt_tokens), ' tokens'),
      el('p', 'sub', `Session ${l.session}, ${short(l.profile)}${l.subagent ? ' (a subagent)' : ''}, call ${exact(l.request)}. \u201cNot named\u201d is the system prompt, messages, replies and the error of the estimate.`), promptBar(l, ctx)) : null,
    el('div', '', el('h3', '', `Sent again, ${range(data.days)}`), el('p', 'sub', 'Estimated size of each part, times the later calls that carried it. It leaves out the call it first entered in. An upper bound where no compaction was recorded.'),
      el('div', 'gapt', table('Parts sent again', head, rows.slice(0, 8))), rows.length > 8 ? disclose(plural(rows.length - 8, 'smaller part'), table('Smaller parts', head, rows.slice(8))) : null, imagesNote(parts, 'component') ? el('p', 'hint', imagesNote(parts, 'component')) : null),
    s.support.state === 'partial' ? el('p', 'hint', `Incomplete: ${s.support.reason}.`) : null, unable);
}
let contextWatch = null;
function prepareContext(get, days, ctl) {
  const sec = SECTIONS.context;
  contextWatch?.disconnect();
  if (!sec.childElementCount) skeleton('context'); else sec.setAttribute('aria-busy', 'true');
  if (!sec.querySelector('.paper')) sec.append(el('p', 'paper', 'What fills the context is read when you scroll to it. It had not been read for this range when the page was printed.'));
  contextWatch = new IntersectionObserver((seen) => {
    if (!seen.some((e) => e.isIntersecting)) return;
    contextWatch.disconnect();
    if (!sec.querySelector('h2')) sec.prepend(el('p', 'hint', 'Reading what the prompts held\u2026'));
    Promise.all([get('composition', days), get('context')]).then(() => ctl.signal.aborted || section('context', [['composition', days], ['context']], (d, c) => steady(sec, () => renderContext(d, c)), 'The contents of the prompts', get, ctl));
  }, { rootMargin: '200px' });
  contextWatch.observe(sec);
}

// ---- sessions ----
const ss = { d: null, ctx: null, open: null, against: null };
const keyOf = (s) => `${s.profile}/${s.session}`;
const REBUILD = 30000;
function curve(s, w, peak) {
  const h = 30, g = svg('svg', { width: w, height: h, 'aria-hidden': 'true' }), x = (call) => (w * (call - 1)) / Math.max(1, s.calls - 1), y = (v) => h - 1 - ((h - 3) * v) / peak;
  const points = s.points.filter((p) => p.input != null);
  if (points.length > 1) {
    const line = points.map((p) => `${x(p.call)},${y(p.input)}`);
    g.append(svg('path', { d: `M${x(points[0].call)},${h}L${line.join('L')}L${x(points[points.length - 1].call)},${h}Z`, class: 'area' }), svg('path', { d: 'M' + line.join('L'), class: 'curve' }));
  } else if (points.length) g.append(svg('circle', { cx: 4, cy: y(points[0].input), r: 3, class: 'f ck' }));
  else g.append(svg('path', { d: `M0,${h - 1}H${w}`, class: 'unk' }));
  for (const p of points) if (p.write >= REBUILD) g.append(svg('circle', { cx: x(p.call), cy: y(p.input), r: 4, class: 'mk f ch' }));
  return g;
}
// One bar per call, in call order: never elapsed time. Sessions that are compared share `max`.
function trace(s, max, soon) {
  const p = s.points, note = el('output', ''), select = el('select', '', p.map((c, i) => set(el('option', '', `Call ${c.call}`), { value: i })));
  let band = null, bw = 0, chosen = Math.max(0, p.findIndex((c) => c.input === s.peak_prompt_tokens));
  select.setAttribute('aria-label', `Call of session ${s.session}`);
  function choose(i) {
    chosen = select.selectedIndex = i;
    band?.setAttribute('x', GUTTER + i * bw);
    const c = p[i];
    const text = `${c.input == null ? 'prompt size not reported' : `${exact(c.input)} in the prompt`}, ${c.read == null ? 'cache use not reported' : `${exact(c.read)} read from cache, ${c.write == null ? 'writes not reported' : exact(c.write) + ' written to it'}`}, ${c.output == null ? 'output not reported' : exact(c.output) + ' out'}. ${c.model || 'Unknown model'}, ${when(c.at)}.`;
    if (note.textContent !== text) note.textContent = text;  // a redraw is not news to a screen reader
  }
  select.addEventListener('input', () => choose(select.selectedIndex));
  const plot = chart('', (w) => {
    const h = 220, g = svg('svg', { width: w, height: h + 26, 'aria-hidden': 'true' }), y = (v) => h - ((h - TOP) * v) / max;
    bw = (w - GUTTER) / p.length;
    const bar = Math.max(1.5, Math.min(14, bw - (bw > 5 ? 2 : 0.5)));
    band = g.appendChild(svg('rect', { y: 0, width: bw, height: h, class: 'band' }));
    const sized = p.some((c) => c.input != null);
    if (sized) rule(g, w, y(max), compact(max));
    if (sized && (!soon || Math.abs(soon / max - 0.5) > 0.12)) rule(g, w, y(max / 2), compact(max / 2));
    rule(g, w, h, null, 'base');
    p.forEach((c, i) => {
      const x = GUTTER + (i + 0.5) * bw - bar / 2, read = c.read != null && c.read <= c.input ? c.read : 0;
      if (c.input == null) g.append(svg('rect', { x, y: h - 16, width: bar, height: 16, class: 'unk' }));
      else {
        if (read) g.append(svg('path', { d: barPath(x, y(read), bar, h - y(read), 0), class: 'f cr' }));
        if (c.input > read) g.append(svg('path', { d: barPath(x, y(c.input), bar, Math.max(1.5, y(read) - y(c.input)), 3), class: 'f ' + (c.write >= REBUILD ? 'ch' : 'ck') }));
      }
    });
    if (soon && soon < max) rule(g, w, y(soon), compact(soon), 'lim');
    p.forEach((c, i) => { const hit = svg('rect', { x: GUTTER + i * bw, y: 0, width: bw, height: h, class: 'hit' }); hit.addEventListener('click', () => choose(i)); g.append(hit); });
    const first = svg('text', { x: GUTTER, y: h + 18 }, 'call 1'), end = svg('text', { x: w, y: h + 18, 'text-anchor': 'end' }, s.calls > 1 ? `call ${exact(s.calls)}${p.length < s.calls ? `, ${p.length} drawn` : ''}` : '');
    g.append(first, end);
    choose(chosen);
    return g;
  }, `Prompt size of ${plural(p.length, 'call')} of session ${s.session}, in call order. Use the call menu for exact values.`);
  choose(chosen);
  return el('div', 'tr', plot, el('div', 'call', select, note));
}
const FACTS = [
  ['Calls', (s) => exact(s.calls) + (s.failed_calls ? `, ${exact(s.failed_calls)} failed` : '')], ['Largest prompt', (s) => exact(s.peak_prompt_tokens)],
  ['Rebuilds', (s) => (s.cache_rebuilds == null ? 'not reported' : (s.cache_write_unknown_calls ? 'at least ' : '') + exact(s.cache_rebuilds))], ['Read from cache', (s) => num(s.cache_share, { pct: true })],
  ['Weighted units', (s) => atLeast(s.weighted, s.weighted_unknown_rows)], ['Input', (s) => num(s.tokens.input_tokens)], ['Output', (s) => num(s.tokens.output_tokens)], ['Model', (s) => s.model || 'unknown'],
  ['Project', project], ['First call', (s) => when(s.first_call)], ['Last call', (s) => when(s.last_call)], ['Started by', (s) => (s.delegated ? 'another agent' : 'no other agent recorded')],
];
const whose = (s) => short(s.profile) + (project(s) === s.project ? `, ${s.project}` : '');  // the project only where there is one
function drawSessions() {
  const all = ss.d.sessions, a = all.find((s) => keyOf(s) === ss.open) || all[0], b = all.find((s) => keyOf(s) === ss.against && s !== a) || null;
  const peak = Math.max(1, ...all.map((s) => s.peak_prompt_tokens || 0));
  ss.list.replaceChildren(el('div', 'hd', el('i'), el('span', '', 'Session'), el('span', '', 'Prompt size, call by call'), el('span', 'r', 'Largest'), el('span', 'r o', 'Units')), ...all.map((s) => {
    const row = button('', '', () => { openSession(s, true); });
    row.append(dot(s.profile), el('span', 'id', s.session), chart('', (w) => curve(s, w, peak)), el('span', 'r num', num(s.peak_prompt_tokens)), el('span', 'r num o', orMore(s.weighted, s.weighted_unknown_rows)), el('small', '', whose(s)));
    row.title = `${s.session}, ${whose(s)}`;
    row.setAttribute('aria-pressed', s === a);
    row.setAttribute('aria-label', `Session ${s.session}, ${whose(s)}: largest prompt ${compact(s.peak_prompt_tokens) || 'not reported'}, ${s.weighted == null ? 'usage not reported' : (s.weighted_unknown_rows ? 'at least ' : '') + compact(s.weighted) + ' weighted units'}`);
    return row;
  }));
  const other = el('select', '', set(el('option', '', 'no other session'), { value: '' }), all.filter((s) => s !== a).map((s) => set(el('option', '', `${s.session}, ${short(s.profile)}`), { value: keyOf(s) })));
  other.value = b ? keyOf(b) : '';
  other.id = 'against';
  other.addEventListener('input', () => { ss.against = other.value; drawSessions(); byId('against').focus(); });
  const pair = b ? [a, b] : [a], limits = pair.map((s) => sharedLimit(ss.ctx && { ...ss.ctx, chats: ss.ctx.chats.filter((c) => c.profile === s.profile) }))
    .map((l, i) => (pair[i].profile.startsWith('agent:') && !ss.ctx?.chats.some((c) => c.profile === pair[i].profile) ? null : l));
  const top = Math.max(1, ...pair.map((s) => s.peak_prompt_tokens || 0)), cap = Math.max(0, ...limits.map((l) => (l ? l.cap : 0))), max = top > cap ? nice(top) : cap;
  const who = (s) => el('h3', '', el('span', 'id', s.session), ` ${short(s.profile)}, ${project(s)}`);
  const marks = pair.some((s) => s.points.some((p) => p.input == null));
  ss.pane.replaceChildren(...[el('div', 'sdh', b ? el('h3', '', 'Two sessions on one scale') : who(a), all.length > 1 ? el('label', 'cmp', 'Compare with', other) : null),
    el('div', 'key', el('span', '', sq('cr'), 'read from cache'), el('span', '', sq('ck'), 'new in this call'), el('span', '', sq('ch'), 'rebuilt: 30K or more written'),
      limits.some((l) => l && l.soon < max) ? el('span', '', el('i', 'dash'), 'hand-off mark') : null, marks ? el('span', '', el('i', 'outm'), 'size not reported') : null),
    pair.map((s, i) => { const t = trace(s, max, limits[i]?.soon); if (b) t.prepend(who(s)); return t; }),
    b ? [table('Two sessions compared', ['', ...pair.map((s) => [s.session, 'id'])], FACTS.map(([name, f]) => cells([name, ...pair.map(f)]))), el('p', 'hint', 'Check that the tasks and their outcomes match. Lower usage alone does not show better work.')]
      : el('dl', 'sf', FACTS.map(([name, f]) => el('div', '', el('dt', '', name), el('dd', '', f(a)))))].flat(9).filter(Boolean));
  drawNew();
}
function openSession(s, stay) {
  ss.open = keyOf(s);
  drawSessions();
  const row = ss.list.querySelector('[aria-pressed=true]');
  if (stay) row.focus({ preventScroll: true });
  else { SECTIONS.sessions.scrollIntoView(); row.focus({ preventScroll: true }); }
}
function renderSessions(d, ctx) {
  const n = d.sessions.length;
  const loose = d.unattributed?.calls || 0;
  const apart = loose ? `${exact(loose)} ${loose === 1 ? 'call names' : 'calls name'} no session and ${loose === 1 ? 'is' : 'are'} not shown here. ` : '';
  if (!n) return settle(SECTIONS.sessions, stateBox('No sessions in this range', apart + 'No call in this range names a session. Choose a longer range, or import usage:', GET_DATA));
  Object.assign(ss, { d, ctx, list: el('div', 'sl'), pane: el('div', 'sheet sd') });
  settle(SECTIONS.sessions, el('div', '', el('h2', '', n === 1 ? 'One session, and where it grew' : d.sessions.every((s) => s.weighted == null) ? `${n < d.total_sessions ? `${n} of ${exact(d.total_sessions)}` : n} sessions, none with known usage` : n === d.total_sessions ? `${n} sessions, and where they grew` : `The ${n === 10 ? 'ten' : n} heaviest sessions, and where they grew`),
    el('p', 'sub', `${n < d.total_sessions ? `Of ${exact(d.total_sessions)}. ` : ''}${n > 1 ? 'All curves share one scale. ' : ''}${apart}An orange mark is a cache rebuild.`)), el('div', 'ss', ss.list, ss.pane));
  drawSessions();
}

// ---- before and after ----
// Equal numbers of full days on both sides of `cut` (an index). Only days that every agent's record covers count, and today
// does not: it is still running. A measure is null where a call on either side did not report what it needs.
function beforeAfter(buckets, cut) {
  let first = buckets.length - 1;  // today
  while (first > 0 && buckets[first - 1].covered && !(buckets[first - 1].unrecorded_profiles || []).length) first--;
  const end = buckets.length - 1, n = Math.min(cut - first, end - cut);
  if (n < 2) return { first, end, n };
  const sides = [buckets.slice(cut - n, cut), buckets.slice(cut, cut + n)];
  const add = (days, f) => days.reduce((t, b) => (t == null || f(b) == null ? null : t + f(b)), 0);
  const calls = (days) => add(days, (b) => b.calls), units = (days) => add(days, (b) => (b.weighted_unknown_rows ? null : b.weighted));
  const input = (days) => add(days, (b) => (b.unknown_rows && b.unknown_rows.input_tokens ? null : b.input_tokens));
  const rebuilds = (days) => add(days, (b) => (b.cache && !b.cache.rebuild_unknown_calls ? b.cache.rebuilds : null));
  const per = (f, by) => (days) => { const a = f(days), c = by(days); return a == null || !c ? null : a / c; };
  const days = (list) => list.length;
  const rows = [['Weighted units per day', per(units, days)], ['Calls per day', per(calls, days)], ['Weighted units per call', per(units, calls)],
    ['Input tokens per call', per(input, calls)], ['Rebuilds per 100 calls', per((d) => { const r = rebuilds(d); return r == null ? null : 100 * r; }, calls)]];
  return { first, end, n, rows: rows.map(([name, f]) => { const [a, b] = sides.map(f); return { name, before: a, after: b, pct: a && b != null ? 100 * (b / a - 1) : null }; }) };
}
function renderChange(d) {
  const bs = d.buckets, sec = SECTIONS.change, span = beforeAfter(bs, 0), first = span.first + 2, last = span.end - 2;
  let cut = bs.findIndex((b) => b.day === state.cut);
  const intro = (n, picker) => el('div', 'ch2', el('div', '', el('h2', '', 'Before and after a change'),
    el('p', 'sub', n ? `Choose the day you changed something. The ${n} full days before it are set against the ${n} days from it on.${bs[cut].day === state.cut ? '' : ' Until you choose, it is the middle of what can be compared.'}` : 'Set the days before a change against the days after it.')), picker);
  if (last < first) return settle(sec, intro(0), el('p', 'hint', `This needs at least four full days ${state.source || state.sources.length < 2 ? 'on record' : 'that are recorded for every agent'}. ${bs[0].covered && !notYet(bs[0]).length && d.days < 90 ? 'Choose a longer range.' : !state.source && state.sources.length > 1 && bs.some((b) => notYet(b).length) ? 'Choose one agent, or come back when there is more history.' : 'Come back when there is more history.'}`));
  if (cut < first || cut > last) cut = Math.floor((first + last + 1) / 2);
  const { n, rows } = beforeAfter(bs, cut);
  const select = el('select', '', bs.slice(first, last + 1).map((b) => set(el('option', '', dayLong(b.day)), { value: b.day })));
  select.value = bs[cut].day;
  select.id = 'cut';
  select.addEventListener('input', () => { state.cut = select.value; renderChange(d); byId('cut').focus(); });
  const show = (v) => (v == null ? 'unknown' : v < 100 ? v.toFixed(1).replace(/\.0$/, '') : compact(v));
  const most = Math.max(20, Math.ceil(Math.max(0, ...rows.map((r) => Math.abs(r.pct || 0))) / 10) * 10), grid = el('div', 'cg');
  const scale = chart('', (w) => {
    const s = svg('svg', { width: w, height: 14, 'aria-hidden': 'true' });
    for (const [x, anchor, text] of [[0, 'start', signed(-most)], [w / 2, 'middle', 'no change'], [w, 'end', signed(most)]]) s.append(svg('text', { x, y: 12, 'text-anchor': anchor }, text));
    return s;
  });
  grid.append(el('div', 'th', 'Per day or call'), el('div', 'v th', 'Before to after'), el('div', 'ax th', scale));
  for (const r of rows) {
    const mark = r.pct == null ? el('span', 'hint', r.before == null || r.after == null ? 'Not compared: some calls did not report it.' : r.after ? 'There was none before, so there is no percentage.' : 'None before or after.') : chart('', (w) => {
      const s = svg('svg', { width: w, height: 20, 'aria-hidden': 'true' }), x = w / 2 + ((w / 2 - 8) * r.pct) / most;
      s.append(svg('line', { x1: w / 2, x2: w / 2, y1: -12, y2: 32, class: 'base' }), svg('line', { x1: w / 2, x2: x, y1: 10, y2: 10, class: 's cx', 'stroke-width': 3 }), svg('circle', { cx: x, cy: 10, r: 6, class: 'f ck' }));
      return s;
    });
    grid.append(el('div', 'nm', r.name), el('div', 'v', r.before == null && r.after == null ? '' : [show(r.before), ' to ', el('b', '', show(r.after))], el('span', '', r.pct == null ? '' : signed(r.pct))), el('div', 'ax', mark));
  }
  settle(sec, intro(n, el('label', '', 'Changed on', select)), grid,
    el('p', 'hint', `This shows a difference, not its cause: the work itself may have changed. It is no verdict either: the command tokenscope experiment gives one, on a date fixed in advance. ${n < 7 ? `With ${n} days on each side, one busy day can make it. ` : ''}Today is left out because it is still running.`));
}

// ---- models and tools ----
function renderUsage(models) {
  const sec = SECTIONS.usage, all = models.models, intro = (title) => el('h2', '', title);
  if (!all.length) return settle(sec, intro('Models and tools'), el('p', 'hint', `No calls in ${range(state.days)}.`));
  const row = (m) => {
    const bar = el('div', 'sbar');
    bar.style.width = (m.share_pct || 0) + '%';
    const r = cells([m.model, m.share_pct ? bar : '', m.share_pct == null ? num(null) : (m.share_pct < 1 && m.share_pct ? '<1' : Math.round(m.share_pct)) + '%', atLeast(m.weighted, m.weighted_unknown_rows), num(m.calls, { full: true }),
      atLeast(m.input_tokens, m.unknown_rows?.input_tokens), atLeast(m.output_tokens, m.unknown_rows?.output_tokens), num(m.cache_read_share, { pct: true })]);
    r.children[1].className = 'm mw';
    [5, 6, 7].forEach((i) => { r.children[i].className = 'o'; });
    return r;
  };
  const heads = ['Model', ['', 'mw'], 'Share', 'Weighted units', 'Calls', ['Input', 'o'], ['Output', 'o'], ['Read from cache', 'o']];
  const known = models.share_basis === 'known usage';
  settle(sec, el('div', '', intro(titleOf(leadClause(all.map((x) => [x.model, x.share_pct]), (x) => x, known, 'models')) || 'Models and tools'),
    el('p', 'sub', `Usage by model in ${range(state.days)}.${models.weighted_unknown_rows ? ` ${plural(models.weighted_unknown_rows, 'call')} did not report all of their usage: the units hold what they did report.` : ''}`)),
    el('div', 'gapt', table('Usage by model', heads, all.slice(0, 6).map(row))), all.length > 6 ? disclose(plural(all.length - 6, 'more model'), table('More models', heads, all.slice(6).map(row))) : null);
}
function roundTrips(d) {
  if (!d || !d.follow_up_calls) return [];
  const b = d.batching, line = (text, value, how) => el('li', '', text + ': ', value, ` (${how})`);
  const rows = d.tools.map((t) => cells([t.tool, num(t.follow_up_calls), num(t.mean_result_tokens), num(t.mean_follow_up_input), num(t.batching.runs), atLeast(t.batching.known_units, t.batching.calls_unknown)]));
  return [el('h4', '', 'Round trips'), el('p', 'hint', 'The call after a result sends the whole context again, mostly from cache. Its size often matters more than the result.'),
    el('ul', 'hint', line('Main calls that were the next call after a tool result', num(d.follow_up_share, { pct: true }), 'observed, in sessions with recorded results'),
      line('Share of input that retained tool results can have filled', num(d.exposure.share_of_input, { pct: true }), 'estimated'),
      line('Sent again in runs that might have been batched', b.known_share == null ? num(null) : (100 * b.known_share).toFixed(1) + '% of weighted units',
        b.calls_unknown ? `incomplete: ${plural(b.calls_unknown, 'call')} did not report cache use` : 'at most, for the runs found; not a saving')),
    table('Round trips by tool', ['Tool', 'Calls after a result', 'Mean result (est.)', 'Mean input of that call', 'Runs that might batch', 'Sent again in them (units)'], rows)];
}
// Tool scans run only on demand. A new scope aborts the old fetch and clears its result.
function prepareTools(get, days, ctl) {
  const report = byId('tools-report'), body = byId('tools-body');
  body.replaceChildren();
  async function load() {
    if (!report.open || body.childElementCount) return;
    body.replaceChildren(el('p', 'hint', 'Reading tool results\u2026'));
    const data = await get('tools', days);
    if (ctl.signal.aborted) return;
    if (!data || data.status !== 'ok') return body.replaceChildren(problem(data || { status: 'error' }, 'Tool results', () => refreshAll(true)));
    const gap = unread(data.tool_output);
    if (!data.tool_results) return body.replaceChildren(el('p', 'hint', gap || `No tool results were recorded in ${range(state.days)}.`));
    const rows = data.tools.map((t) => cells([t.tool, num(t.calls), least(t.result_tokens, t.image_results), t.image_results ? least(t.reread_tokens, t.image_results && !(t.upper_bound && t.reread_tokens)) : el('span', '', t.upper_bound ? 'up to ' : '', num(t.reread_tokens))]));
    body.replaceChildren(el('div', 'more-body', gap ? el('p', 'hint', gap) : null, el('p', 'hint', 'Sizes are estimated from the length of the text. \u201cSent as context\u201d is the size of the results times the calls after them, the first of these included: do not add it to measured tokens.'), imagesNote(data.tools, 'tool') ? el('p', 'hint', imagesNote(data.tools, 'tool')) : null,
      table('Tools', ['Tool', 'Calls', 'Result tokens (est.)', 'Sent as context (est.)'], rows), roundTrips(data.round_trips)));
  }
  report.addEventListener('toggle', load, { signal: ctl.signal });
  load();
}

// ---- controls ----
function seg(host, items, current, pick) {
  host.replaceChildren(...items.map(([value, text, title]) => {
    const b = el('button', '', text);
    b.type = 'button';
    b.setAttribute('aria-pressed', String(String(value) === String(current)));
    if (title) b.title = title;
    b.addEventListener('click', () => pick(value));
    return b;
  }));
}

// Agent picker: one choice (the server takes a single source). Active = a call inside the selected date range.
const picker = { open: false, all: false, nav: false };
const isActive = (s) => !!s.last_call && Date.now() - Date.parse(s.last_call) <= state.days * 86400e3;
function pickerItems() {
  const qv = document.getElementById('agent-q').value.trim().toLowerCase();
  const sorted = [...state.sources].sort((a, b) => (isActive(b) - isActive(a)) || String(b.last_call || '').localeCompare(String(a.last_call || '')) || a.label.localeCompare(b.label));
  const active = sorted.filter(isActive);
  const pool = qv || picker.all ? sorted : sorted.filter((s) => isActive(s) || s.id === state.source);
  return { list: pool.filter((s) => !qv || s.label.toLowerCase().includes(qv) || s.id.toLowerCase().includes(qv)), active: active.length, total: sorted.length, qv };
}
function drawPicker() {
  const cur = document.getElementById('agent-current');
  cur.textContent = state.source ? label(state.source) : 'All agents';
  const { list, active, total, qv } = pickerItems();
  const ul = document.getElementById('agent-list');
  const opt = (id, text, note, inactive) => {
    const inp = Object.assign(document.createElement('input'), { type: 'radio', name: 'agent', value: id, checked: id === state.source });
    // Arrow keys only move the choice (native radio behaviour); any other activation (pointer, assistive technology,
    // Enter, Space, Done) applies it. An arrow key fires a click synchronously after its keydown, so the flag set
    // there and cleared on the next task tells the two apart without relying on click.detail.
    inp.addEventListener('click', () => { if (!picker.nav) applyPick(id); });
    inp.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); applyPick(id); } });
    return el('li', inactive ? 'inactive' : '', el('label', '', inp, el('span', 'ol', text), el('span', 'on', note)));
  };
  const items = [];
  if (!qv) items.push(opt('', 'All agents', `${total} ledger${total === 1 ? '' : 's'}`, false));
  for (const s of list) items.push(opt(s.id, s.label, isActive(s) ? `${compact(s.calls)} call${s.calls === 1 ? '' : 's'}` : s.calls ? 'no calls in range' : 'no calls recorded', !isActive(s)));
  ul.replaceChildren(...items);
  document.getElementById('agent-count').textContent = qv ? `${list.length} match${list.length === 1 ? '' : 'es'}`
    : `${active} active in the last ${state.days === 1 ? '24 h' : state.days + ' days'}${picker.all ? `, ${total - active} inactive shown` : ''}`;
  const more = document.getElementById('agent-more');
  more.hidden = !!qv || active === total;
  more.textContent = picker.all ? 'Hide inactive agents' : `Show all (${total - active} inactive)`;
  more.setAttribute('aria-pressed', String(picker.all));
}
function applyPick(id) {
  const changed = id !== state.source;
  state.source = id;
  closePicker(true);
  if (changed) refreshAll();
}
function openPicker() {
  picker.open = true;
  document.getElementById('agent-panel').hidden = false;
  document.getElementById('agent-btn').setAttribute('aria-expanded', 'true');
  drawPicker();
  // touch screens: focus the current choice, not the search box, so the on-screen keyboard does not cover the list
  const coarse = window.matchMedia && matchMedia('(pointer: coarse)').matches;
  (coarse && document.querySelector('#agent-list input:checked')) ? document.querySelector('#agent-list input:checked').focus() : document.getElementById('agent-q').focus();
}
function closePicker(focus) {
  picker.open = false;
  document.getElementById('agent-panel').hidden = true;
  document.getElementById('agent-btn').setAttribute('aria-expanded', 'false');
  document.getElementById('agent-q').value = '';
  if (focus) document.getElementById('agent-btn').focus();
}
function wirePicker() {
  document.getElementById('agent-btn').addEventListener('click', () => (picker.open ? closePicker(false) : openPicker()));
  document.getElementById('agent-q').addEventListener('input', drawPicker);
  document.getElementById('agent-list').addEventListener('keydown', (e) => {
    if (e.key.startsWith('Arrow')) { picker.nav = true; setTimeout(() => { picker.nav = false; }); }
  });
  document.getElementById('agent-more').addEventListener('click', () => { picker.all = !picker.all; drawPicker(); });
  document.getElementById('agent-done').addEventListener('click', () => {
    const c = document.querySelector('#agent-list input:checked');
    c ? applyPick(c.value) : closePicker(true);
  });
  document.getElementById('agent-q').addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown') { e.preventDefault(); const f = document.querySelector('#agent-list input:checked') || document.querySelector('#agent-list input'); if (f) f.focus(); }
  });
  document.getElementById('picker').addEventListener('keydown', (e) => { if (e.key === 'Escape' && picker.open) { e.preventDefault(); closePicker(true); } });
  document.addEventListener('click', (e) => { if (picker.open && !document.getElementById('picker').contains(e.target)) closePicker(false); });
}

function drawControls() {
  drawPicker();
  const dayItems = DAY_CHOICES.includes(state.days) ? DAY_CHOICES : [...DAY_CHOICES, state.days].sort((a, b) => a - b);
  seg(byId('days'), dayItems.map((n) => [n, n === 1 ? '24h' : n + 'd', n === 1 ? 'Last 24 hours' : `Last ${n} days`]), state.days, (v) => {
    state.days = +v;
    refreshAll();
    byId('days').querySelector('[aria-pressed=true]').focus();
  });
  byId('scope-line').textContent = `Showing ${state.source ? label(state.source) : 'all agents'}, ${range(state.days)}`;
}
function syncUrl() {
  const p = new URLSearchParams({ days: state.days });
  if (state.source) p.set('source', state.source);
  history.replaceState(null, '', '?' + p + location.hash);
}

function onboarding(reason) {
  const o = byId('onboarding'), way = (cmd, text) => el('li', '', el('code', 'cmd', cmd), el('p', 'sub', text));
  o.hidden = false;
  o.className = 'onboard';
  o.replaceChildren(el('h1', '', reason), el('p', 'sub', 'TokenScope reads usage that your agents already recorded on this computer. Run one of these in a terminal, then reload this page.'),
    el('ul', '', way('tokenscope init', 'finds Claude Code, Codex, OpenCode and Hermes data and imports it. It never changes their files.'),
      way('tokenscope ingest claude-code', 'imports one agent. Also: codex, opencode.'),
      way('tokenscope demo --out ./demo', 'writes made-up data to look around with. Then run tokenscope dashboard --home ./demo.')),
    el('p', 'hint', 'Hermes Agent records by itself once the TokenScope plugin is enabled.'));
  for (const s of document.querySelectorAll('.controls, .rail, .skip, main > :not(#onboarding)')) s.hidden = true;
}

function refreshAll(hard = false) {
  if (state.ctl) state.ctl.abort();
  const ctl = state.ctl = new AbortController();
  age.at = null;
  age.held = 0;
  syncUrl();
  drawControls();
  drawAge();
  ctxShown = null;
  Object.assign(tl, { sizes: undefined, unusual: undefined, last: null, more: null });
  for (const [name, sec] of Object.entries(SECTIONS)) {
    if (name === 'context') continue;  // it loads when it comes into view
    if (!sec.childElementCount && name !== 'data') skeleton(name);
    sec.setAttribute('aria-busy', 'true');
  }
  if (!byId('first').childElementCount) byId('first').replaceChildren('Looking for what stands out\u2026');
  const memo = new Map();  // one request per route+range per refresh, however many sections use it
  const get = (route, extra = {}) => {
    const key = route + JSON.stringify(extra);
    if (!memo.has(key)) {
      memo.set(key, api(route, hard ? { ...extra, refresh: '1' } : extra, ctl.signal).then((r) => {
        if (!ctl.signal.aborted) { age.at = Date.now(); age.held = Math.max(age.held, r.data_age_s || 0); drawAge(); }
        return r;
      }).catch((e) => (e.name === 'AbortError' ? null : { status: 'error', issues: ['could not reach the local server'] })));
    }
    return memo.get(key);
  };
  // the lanes need some days to show a shape, and the baseline needs two weeks
  const d = { days: state.days }, t = { days: Math.max(state.days, 7) }, a = { days: Math.max(state.days, 14) };
  section('ctx', [['context']], renderCtx, 'Context status', get, ctl);
  section('head', [['models', d], ['overview', d], ['trend', t]], renderHead, 'Total usage', get, ctl);
  section('data', [['trust', d]], (t) => renderData(t, get), 'The data check', get, ctl);
  const lanes = section('trend', [['trend', t], ['context'], ['models', d]], renderTrend, 'The timeline', get, ctl);
  section('look', [['optimise', d], ['recommendations', d], ['overview', d]], renderLook, 'Findings', get, ctl).then(() => { if (!ctl.signal.aborted && !SECTIONS.look.querySelector('.finds')) pointTo(''); });
  section('sessions', [['sessions', d], ['context']], renderSessions, 'Sessions', get, ctl);
  section('change', [['trend', t]], renderChange, 'Before and after', get, ctl);
  section('usage', [['models', d]], renderUsage, 'Models', get, ctl);
  for (const [request, got] of [[get('sessions', t), gotSessions], [get('anomalies', a), gotUnusual]]) {
    Promise.all([request, lanes]).then(([r]) => { if (!ctl.signal.aborted) got(r && r.status === 'ok' ? r : null); });
  }
  prepareContext(get, d, ctl);
  prepareTools(get, d, ctl);
}

// The one request that writes: the server reads new agent files into its ledgers. force: also when it did so under a minute ago.
const update = (force) => fetch(`/api/update${force ? '?force=1' : ''}`, { method: 'POST', headers: { 'X-TokenScope-Token': TOKEN } }).catch(() => null);

// Fetch the ledger list (hard: bypass the server cache, so a ledger created while the page is open shows up).
async function loadSources(hard) {
  const res = await api('sources', hard ? { refresh: '1' } : {}, state.ctl.signal).catch(() => null);
  if (res && res.status === 'ok') {
    state.sources = res.sources;
    labels.clear();
    slots.clear();
    for (const s of res.sources) labels.set(s.id, s.label);
    // the four agents with the most recorded calls own a colour, whatever the range or the filter
    [...res.sources].sort((a, b) => b.calls - a.calls || a.id.localeCompare(b.id)).forEach((s, i) => slots.set(s.id, i < 4 ? 'c' + (i + 1) : 'cx'));
    if (state.source && !labels.has(state.source)) state.source = '';
    age.updates = res.updates || [];
  }
  return res;
}

async function start() {
  if (!TOKEN) return onboarding('This page needs the URL that tokenscope dashboard printed');
  for (const name of Object.keys(SECTIONS)) skeleton(name);
  state.ctl = new AbortController();
  wirePicker();
  const links = Array.from(document.querySelectorAll('.rail a'));
  let current;
  function markSection() {
    // the last sections are too short to reach the top: at the end of the page the one you asked for counts, else the last
    const place = (link) => document.querySelector(link.hash).getBoundingClientRect().top, end = window.scrollY > 0 && window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 2;
    const active = (end && (links.find((link) => link.hash === location.hash && place(link) >= 0) || links[links.length - 1])) || links.filter((link) => place(link) <= 130).pop() || links[0];
    if (current === active) return;
    current = active;
    for (const link of links) {
      if (link === active) link.setAttribute('aria-current', 'location');
      else link.removeAttribute('aria-current');
    }
  }
  window.addEventListener('scroll', markSection, { passive: true });
  markSection();
  byId('refresh').addEventListener('click', async () => {
    byId('age').replaceChildren('Reading new files\u2026');
    byId('scope-line').textContent = 'Reading new files\u2026';  // said aloud; the scope is said again when the new figures are asked for
    await update(true);
    await loadSources(true);
    refreshAll(true);
  });
  wireUpdates();
  // Paper has no menus: it says what was chosen. The labels in the prompt bar are fitted to its width, the other charts scale.
  const prompts = (width) => { for (const host of document.querySelectorAll('.prompt')) redraw(host, width || host.clientWidth); };
  window.addEventListener('beforeprint', () => {
    byId('printed').textContent = `${state.source ? label(state.source) : 'All agents'}, ${range(state.days)}. Printed ${when(new Date().toISOString())}`;
    prompts(680);
  });
  window.addEventListener('afterprint', () => prompts());
  seg(byId('days'), DAY_CHOICES.map((n) => [n, n === 1 ? '24h' : n + 'd']), state.days, () => {});
  await update(false);
  const res = await loadSources(false);
  if (!res || res.status !== 'ok') return onboarding(res ? (res.issues || ['the server refused the request']).join('; ') : 'The local server did not answer');
  if (!res.sources.length) {
    const t = await api('trust', { days: state.days }, state.ctl.signal).catch(() => null);  // no list: none yet, or none that can be read?
    if (t?.data_trust?.state !== 'unreadable') return onboarding('No usage is recorded yet');
    onboarding('Your usage could not be read');
    byId('onboarding').replaceChildren(el('h1', '', 'Your usage could not be read'), el('p', 'sub', 'There is a record here, but none of it can be opened, so there are no figures to show.'), SECTIONS.data);
    return renderData(t, (route, extra) => api(route, extra, state.ctl.signal).catch(() => ({ status: 'error' })));
  }
  refreshAll();
  setInterval(pollContext, POLL_MS);
  setInterval(drawAge, POLL_MS);
  document.addEventListener('visibilitychange', pollContext);
}
start();
