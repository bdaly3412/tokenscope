// Enough of React and of the two Hermes hosts to run dashboard/dist/index.js and desktop/plugin.js without either
// (tests/test_hermes_tabs.py). It holds a tree of elements and hooks by position; it has no layout, so what a tab looks
// like is not tested here. In Node: stdin {tab, script, payloads, steps}, stdout what the tab showed and asked for.
(function (root) {
  const Fragment = Symbol('fragment');
  const createElement = (type, props, ...kids) => {
    if (type === undefined || type === null) throw new Error('element without a type');
    const { key, ...rest } = props || {};
    return { type, key, props: { ...rest, children: kids.length > 1 ? kids : kids.length ? kids[0] : rest.children } };
  };

  function mount(element, changed) {
    const cells = new Map();
    let at = null, used, queued = false, live = true;
    const slot = () => at.list[at.n++] || (at.list[at.n - 1] = {});
    const later = () => { if (!queued && live) { queued = true; Promise.resolve().then(() => { queued = false; if (live) draw(); }); } };
    const same = (a, b) => a && b && a.length === b.length && a.every((v, i) => Object.is(v, b[i]));
    hooks.useState = (init) => {
      const s = slot();
      if (!('v' in s)) { s.v = typeof init === 'function' ? init() : init; s.set = (v) => { const next = typeof v === 'function' ? v(s.v) : v; if (!Object.is(next, s.v)) { s.v = next; later(); } }; }
      return [s.v, s.set];
    };
    hooks.useEffect = (run, deps) => { const s = slot(); if (!same(s.deps, deps)) { s.deps = deps; s.run = run; } };
    hooks.useCallback = (f, deps) => { const s = slot(); if (!same(s.deps, deps)) { s.deps = deps; s.v = f; } return s.v; };
    const walk = (node, path) => {
      if (node === null || node === undefined || typeof node === 'boolean') return [];
      if (Array.isArray(node)) {
        const keys = node.map((k) => k?.key).filter((k) => k !== undefined && k !== null);
        if (new Set(keys).size !== keys.length) throw new Error('two children with the same key: ' + keys);
        return node.flatMap((k, i) => walk(k, `${path}/${k?.key ?? i}`));
      }
      if (typeof node !== 'object') return [String(node)];
      if (!node.type) throw new Error('an object is not something React can show: ' + JSON.stringify(node));
      if (node.type === Fragment) return walk(node.props.children, path);
      if (typeof node.type === 'function') {
        const here = `${path}<${node.type.name}>`, before = at;
        if (!cells.has(here)) cells.set(here, { list: [], n: 0 });
        used.add(here);
        at = cells.get(here);
        at.n = 0;
        const out = node.type(node.props);
        at = before;
        return walk(out, here);
      }
      const { children, ...attrs } = node.props;
      return [{ tag: node.type, attrs, kids: walk(children, `${path}/${node.type}`) }];
    };
    const drop = (cell) => { for (const s of cell.list) if (s.cleanup) s.cleanup(); };
    const draw = () => {
      used = new Set();
      const tree = walk(element, '');
      for (const [k, c] of cells) if (!used.has(k)) { drop(c); cells.delete(k); }
      changed(tree);
      for (const c of [...cells.values()]) for (const s of c.list) if (s.run) { const run = s.run; s.run = null; if (s.cleanup) s.cleanup(); s.cleanup = run(); }
    };
    draw();
    return () => { live = false; for (const c of cells.values()) drop(c); };
  }

  const hooks = {};
  const via = Object.fromEntries(['useState', 'useEffect', 'useCallback'].map((k) => [k, (...a) => hooks[k](...a)]));
  const Button = (props) => createElement('button', { type: 'button', ...props });
  // The page of either tab. `ask(path)` answers "/overview?days=7" with a payload or rejects.
  function load(tab, script, ask) {
    let page = null;
    if (tab === 'web') {
      const at = '/api/plugins/tokenscope';
      root.window = root.window || root;
      root.window.__HERMES_PLUGIN_SDK__ = { React: { createElement, Fragment }, hooks: via, components: { Button }, fetchJSON: (p) => ask(p.slice(at.length)) };
      root.window.__HERMES_PLUGINS__ = { register: (name, component) => { page = createElement(component); } };
      new Function(script)();
    } else {
      const body = script.replace(/^import .*$/gm, '').replace(/^export default /m, 'return ');
      new Function('Button', 'createElement', 'Fragment', ...Object.keys(via), body)(Button, createElement, Fragment, ...Object.values(via))
        .register({ rest: ask, onDispose() {}, registerMany: (items) => { page = items.find((i) => i.area === 'routes').render(); } });
    }
    return page;
  }
  root.HermesTabs = { createElement, Fragment, mount, load };

  if (typeof require !== 'function' || typeof process !== 'object') return;
  const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
  const text = (n) => (typeof n === 'string' ? n : n.kids.map(text).join(''));
  const all = (list) => list.flatMap((n) => (typeof n === 'string' ? [] : [n, ...all(n.kids)]));
  root.document = { createElement: () => ({ remove() {} }), head: { appendChild() {} } };
  let tree = [], down = false;
  const asked = [], shown = {};
  const ask = async (path) => {
    asked.push(path);
    const got = input.payloads[path.slice(1).split('?')[0]];
    if (down || got === undefined) throw new Error('HTTP 500');
    return structuredClone(got);
  };
  const settle = async () => { for (let i = 0; i < 20; i++) await new Promise((r) => setTimeout(r)); };
  const press = async (label) => {
    const b = all(tree).find((n) => n.tag === 'button' && (n.attrs['aria-label'] === label || text(n) === label));
    if (!b) throw new Error('no button ' + label);
    b.attrs.onClick({});
    await settle();
  };
  (async () => {
    mount(load(input.tab, input.script, ask), (t) => { tree = t; });
    await settle();
    for (const step of ['open', ...(input.steps || [])]) {
      if (step === 'down') down = true;
      else if (step !== 'open') await press(step);
      const sections = all(tree).filter((n) => n.tag === 'section');
      shown[step] = { tree, text: tree.map(text).join(''), sections: Object.fromEntries(sections.map((s) => [s.attrs['aria-labelledby'], text(s)])) };
    }
    process.stdout.write(JSON.stringify({ asked, shown }), () => process.exit(0));
  })().catch((e) => { console.error(e && e.stack || e); process.exit(1); });
})(globalThis);
