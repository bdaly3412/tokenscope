// A small stand-in for the browser, enough to run tokenscope/web/app.js under Node (tests/test_dashboard_page.py).
// It holds a tree of nodes, a few selectors, and no layout: what a page looks like is not tested here.
// stdin: {tree, script, payloads, query, width, steps}. stdout: what the page showed, asked for and logged.
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const log = { errors: [], asked: [], tags: {}, texts: {}, held: [] };
const TEXT = Symbol('text');
// every timer that has not run yet, so that `settle` knows when nothing is left to happen
const timers = new Set(), later = setTimeout, never = clearTimeout;
globalThis.setTimeout = (f, ms, ...args) => { const t = later(() => { timers.delete(t); f(...args); }, ms); timers.add(t); return t; };
globalThis.clearTimeout = (t) => { timers.delete(t); never(t); };

class Node {
  constructor(tag) { this.tagName = tag.toUpperCase(); this.kids = []; this.attrs = {}; this.parent = null; this.on = {}; this.style = {}; this.hidden = false; log.tags[tag] = (log.tags[tag] || 0) + 1; }
  adopt(list) {
    return list.map((n) => {
      if (!(n instanceof Node)) { if (typeof n === 'object') log.errors.push(`appended ${n}`); return { [TEXT]: String(n), parent: this }; }
      n.remove();
      n.parent = this;
      return n;
    });
  }
  append(...n) { this.kids.push(...this.adopt(n)); }
  appendChild(n) { this.append(n); return n; }
  prepend(...n) { this.kids.unshift(...this.adopt(n)); }
  replaceChildren(...n) { if (log.observing) log.errors.push('drawn inside a ResizeObserver'); for (const k of this.kids) k.parent = null; this.kids = []; this.append(...n); }
  remove() { if (this.parent) this.parent.kids = this.parent.kids.filter((k) => k !== this); this.parent = null; }
  replaceWith(n) { const to = this.parent, i = to.kids.indexOf(this); this.parent = null; n.remove(); n.parent = to; to.kids[i] = n; }
  get children() { return this.kids.filter((k) => k instanceof Node); }
  get childElementCount() { return this.children.length; }
  get firstChild() { return this.kids[0]; }
  get lastChild() { return this.kids[this.kids.length - 1]; }
  get options() { return this.children; }
  get textContent() { return this.kids.map((k) => (k instanceof Node ? k.textContent : k[TEXT])).join(''); }
  set textContent(v) { this.replaceChildren(v); }
  get id() { return this.attrs.id || ''; } set id(v) { this.attrs.id = v; }
  get className() { return this.attrs.class || ''; } set className(v) { this.attrs.class = v; }
  get hash() { return this.attrs.href || ''; }
  get classList() { const all = () => this.className.split(/\s+/).filter(Boolean); return { contains: (c) => all().includes(c), toggle: (c, on) => { this.className = [...all().filter((x) => x !== c), ...(on ? [c] : [])].join(' '); } }; }
  setAttribute(k, v) { this.attrs[k] = String(v); if (/^(x|y|cx|cy|r|width|height|d|x1|x2|y1|y2)$/.test(k) && /NaN|undefined|Infinity/.test(v)) log.errors.push(`${this.tagName} ${k}=${v}`); }
  getAttribute(k) { return this.attrs[k] ?? null; }
  hasAttribute(k) { return k in this.attrs; }
  removeAttribute(k) { delete this.attrs[k]; }
  addEventListener(type, f, o) { (this.on[type] ||= []).push(f); o?.signal?.addEventListener('abort', () => { this.on[type] = this.on[type].filter((x) => x !== f); }); }
  fire(type, more = {}) { for (let n = this; n; n = type === 'toggle' ? null : n.parent) for (const f of [...(n.on[type] || [])]) f({ target: this, preventDefault() {}, ...more }); }
  contains(n) { for (; n; n = n.parent) if (n === this) return true; return false; }
  get isConnected() { return document.documentElement.contains(this); }
  get clientWidth() { return this.isConnected ? input.width : 0; }
  getBoundingClientRect() { return { top: log.top || 0 }; }
  scrollIntoView() {}
  focus() { document.activeElement = this; }
  get open() { return this.isOpen || false; }
  set open(v) { if (!!v !== this.open) { this.isOpen = !!v; setTimeout(() => this.fire('toggle')); } }
  get value() { return this.val ?? (this.tagName === 'SELECT' ? this.children[this.selectedIndex]?.value ?? '' : ''); }
  set value(v) { this.val = String(v); if (this.tagName === 'SELECT') { this.at = Math.max(0, this.children.findIndex((o) => o.value === String(v))); this.val = undefined; } }
  get selectedIndex() { return this.at ?? 0; } set selectedIndex(i) { this.at = i; }
  *walk() { for (const k of this.children) { yield k; yield* k.walk(); } }
  matches(sel) {
    const parts = sel.trim().split(/\s+/);
    const one = (n, s) => (s.match(/:not\([^)]*\)|:checked|\[[^\]]*\]|[#.]?[\w-]+/g) || []).every((t) => (t.startsWith(':not') ? !one(n, t.slice(5, -1)) : t === ':checked' ? n.checked : t[0] === '#' ? n.id === t.slice(1)
      : t[0] === '.' ? n.classList.contains(t.slice(1)) : t[0] === '[' ? (([k, v]) => n.attrs[k] === v)(t.slice(1, -1).split('=')) : n.tagName === t.toUpperCase()));
    const up = (n, i) => {
      if (i < 0) return true;
      if (parts[i] === '>') return !!n.parent && one(n.parent, parts[i - 1]) && up(n.parent, i - 2);
      for (let p = n.parent; p; p = p.parent) if (one(p, parts[i]) && up(p, i - 1)) return true;
      return false;
    };
    return one(this, parts[parts.length - 1]) && up(this, parts.length - 2);
  }
  querySelectorAll(sel) { const any = sel.split(','); return [...this.walk()].filter((n) => any.some((s) => n.matches(s))); }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
}

const build = ([tag, attrs, kids]) => { const n = new Node(tag); Object.assign(n.attrs, attrs); n.hidden = 'hidden' in attrs; n.append(...kids.map((k) => (typeof k === 'string' ? k : build(k)))); return n; };
const root = build(input.tree);
const document = Object.assign(new Node('#document'), {
  documentElement: root, hidden: false, activeElement: null, createElement: (t) => new Node(t), createElementNS: (ns, t) => new Node(t),
  getElementById: (id) => [...root.walk()].find((n) => n.id === id) || null, querySelector: (s) => root.querySelector(s), querySelectorAll: (s) => root.querySelectorAll(s),
});
const store = {}, seen = [];
Object.assign(globalThis, {
  document, location: { search: input.query, pathname: '/', hash: '' }, history: { replaceState: (a, b, url) => { log.url = url; } },
  sessionStorage: { getItem: (k) => store[k] ?? null, setItem: (k, v) => { store[k] = v; } },
  // drawing while the observer reports is what a browser logs as "ResizeObserver loop completed with undelivered notifications"
  ResizeObserver: class { constructor(f) { this.f = f; } observe(target) { setTimeout(() => { log.observing = true; this.f([{ target }]); log.observing = false; }); } unobserve() {} },
  requestAnimationFrame: (f) => setTimeout(f),
  IntersectionObserver: class { constructor(f) { this.f = f; } observe() { seen.push(this); } disconnect() { this.f = () => {}; } },
  fetch: async (url, options) => {
    const [route, query] = url.slice(5).split('?'), asked = new URLSearchParams(query);
    log.asked.push({ route, days: asked.get('days'), source: asked.get('source'), token: options.headers['X-TokenScope-Token'], method: options.method || 'GET', force: asked.get('force') });
    return { status: 200, json: async () => structuredClone(input.payloads[route]) };
  },
  setInterval: () => 0,
});
globalThis.window = Object.assign(new Node('#window'), { innerHeight: 900, scrollBy() {}, getSelection: () => null });
Object.defineProperty(globalThis, 'innerHeight', { value: 900 });
console.error = (e) => log.errors.push(String(e && e.stack || e));
process.on('unhandledRejection', (e) => log.errors.push('unhandled ' + (e.stack || e)));

// Until the page has nothing left to do: answers arrive as promises, which have all run when setImmediate does, and the rest waits for a timer.
const settle = async () => {
  const end = Date.now() + 20000;
  do {
    await new Promise((r) => setImmediate(r));
    if (Date.now() > end) { log.errors.push('the page never came to rest'); return; }
  } while (timers.size);
};
const note = (name) => { log.texts[name] = Object.fromEntries(document.querySelectorAll('#updates, #age, main > section, .lead > section, .opening > section, #onboarding, #sec-usage, #first, #printed').map((s) => [s.id, s.textContent])); log.texts[name].busy = document.querySelectorAll('[aria-busy=true]').map((n) => n.id).join(' '); };
const STEPS = {
  scroll: () => { for (const o of seen) o.f([{ isIntersecting: true }]); },
  open: () => { for (const d of document.querySelectorAll('details')) d.open = true; },
  // every menu to each of its ends, then every button that is not a range, an agent or Refresh
  use: async () => {
    for (const id of new Set(document.querySelectorAll('main select').map((n, i) => i))) {
      for (const end of [-1, 0]) {
        const s = document.querySelectorAll('main select')[id];
        if (!s || !s.children.length) continue;
        s.selectedIndex = end < 0 ? s.children.length - 1 : 0;
        s.fire('input');
        await settle();
      }
    }
    for (let i = 0; i < document.querySelectorAll('.insp button, .sl button, .tabs button').length; i++) { document.querySelectorAll('.insp button, .sl button, .tabs button')[i].fire('click'); await settle(); }
    for (const hit of document.querySelectorAll('.hit')) hit.fire('click');
  },
  refresh: () => document.getElementById('refresh').fire('click'),
  menu: () => document.getElementById('agent-btn').fire('click'),
  // the keyboard on one button until it has nothing left to do; what it holds then goes to log.held
  lastDay: () => { const next = document.querySelectorAll('.insp button').find((b) => b.attrs['aria-label'] === 'Next day'); next.focus(); for (let i = 0; i < 95; i++) if (!next.disabled) next.fire('click'); log.held.push([next.disabled || false, next.attrs['aria-disabled'], document.querySelector('.insp select').selectedIndex]); },
  retry: async () => { const b = document.querySelectorAll('main button').find((n) => n.textContent === 'Retry'); b.focus(); b.fire('click'); await settle(); log.held.push(document.activeElement.isConnected); },
  print: () => window.fire('beforeprint'),
  bottom: () => { Object.assign(window, { scrollY: 100 }); root.scrollHeight = 1000; log.top = 500; window.fire('scroll'); log.top = 0; },
};
(async () => {
  await (async () => { (0, eval)(`(async () => {${input.script}\n})()`); })();
  await settle();
  note('start');
  log.askedAtStart = log.asked.map((a) => a.route);
  for (const step of input.steps) { await STEPS[step](); await settle(); note(step); }
  log.agents = document.getElementById('agent-list').children.map((n) => n.textContent);
  log.titles = document.querySelectorAll('main title').map((n) => n.textContent);
  log.labelled = document.querySelectorAll('main select, main button').filter((n) => !(n.textContent.trim() && n.tagName === 'BUTTON') && !n.attrs['aria-label'] && !(n.parent.tagName === 'LABEL')).map((n) => n.tagName + n.className);
  log.pictures = document.querySelectorAll('[role=img]').map((n) => [n.tagName, n.attrs['aria-label']]);
  log.loose = document.querySelectorAll('main svg').filter((n) => n.attrs['aria-hidden'] !== 'true').length;
  log.current = document.querySelectorAll('.rail a').filter((n) => n.attrs['aria-current']).map((n) => n.textContent);
  log.headings = document.querySelectorAll('h1, h2, h3, h4').map((n) => [n.tagName, n.textContent]);
  log.hidden = document.querySelectorAll('main > section').every((n) => n.hidden);
  // each problem of the findings section, as the ids its commands name, in reading order
  const inList = (n) => { for (n = n.parent; n; n = n.parent) if (n.tagName === 'LI') return true; return false; };
  log.problems = document.querySelectorAll('#sec-look li').filter((n) => !inList(n)).map((n) => [...n.textContent.matchAll(/--explain ([RG][0-9]*-[0-9a-f]{6})/g)].map((m) => m[1]));
  process.stdout.write(JSON.stringify(log), () => process.exit(0));
})();
