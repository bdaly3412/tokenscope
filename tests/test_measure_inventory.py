"""#131: a report cannot bypass the measurement contract without one of these failing.

1. The function that prices a row refuses one of unknown usage, so no report can count a missing number as 0.
2. Every caller of it is listed below with what it does about the rows it must leave out.
3. Every function that adds up token counters itself, without that price, is listed with the same answer.
4. Hiding usage counters never gives an `optimise` finding, raises its status or raises a share it reports."""
import ast
import random
import re
from pathlib import Path

import pytest
import test_rec_accuracy as workloads

from tokenscope import counterfactual, diagnose
from tokenscope import optimise as op

PACKAGE = Path(diagnose.__file__).parent
PRICERS = {'weighted', '_weighted', '_weighted_total'}  # diagnose.weighted, the alias it is imported under, attrib's wrapper

# (file, function) -> what happens to a row of unknown usage. A new entry needs the same answer, and if the figure is
# compared, gated on or turned into a share, the rows left out must be able to withhold that (docs/measurement.md).
CALLERS = {
    ('attrib.py', '_weighted_total'): 'the wrapper itself: refuses like weighted()',
    ('attrib.py', 'windows_report'): 'guarded; counted, `used` is a lower bound and `used_bounds` covers them',
    ('counterfactual.py', 'units'): 'callers pass known rows only; weighted() refuses the rest',
    ('diagnose.py', 'diagnose'): 'guarded; counted, `weighted_bounds` covers them',
    ('experiment.py', 'window_metrics'): 'guarded; counted, and every claim uses measure.claim_bounds over all calls',
    ('export.py', 'record'): 'guarded; exported as null',
    ('roundtrip.py', 'analyse'): 'guarded; counted, shares are taken against measure.bounds of every call',
    ('summary.py', '_weigh'): 'guarded; breakdown shares, labelled `share_basis: known usage`',
    ('summary.py', 'build'): 'guarded; counted, a change figure is withheld and `weighted_bounds` covers them',
    ('summary.py', 'digest_metrics'): 'guarded; counted, diff_metrics withholds the change figure',
    ('whatif.py', '_delta'): 'gets only the sessions whatif() kept: every row known',
    ('whatif.py', 'whatif'): 'rows of unknown usage are removed first and counted',
}


def pricing_calls():
    found = set()

    def visit(node, path, function):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = node.name
        if isinstance(node, ast.Call):
            f = node.func
            name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
            if name in PRICERS:
                found.add((path, function))
        for child in ast.iter_child_nodes(node):
            visit(child, path, function)

    for source in PACKAGE.rglob('*.py'):
        visit(ast.parse(source.read_text(encoding='utf-8')), source.relative_to(PACKAGE).as_posix(), '<module>')
    return found


def test_every_caller_of_the_row_price_says_what_it_does_with_unknown_usage():
    assert pricing_calls() == set(CALLERS)


# The same question for raw counters: (file, function) that adds them up, averages them, reads a missing one as 0 or does
# either in SQL -> what happens to a counter that was not reported.
RAW = {
    ('alert.py', 'last_main'): 'SQL: size of one call, null when any part is',
    ('anomalies.py', '_share_bounds'): 'an interval: a call that did not report counts at its least and at its most',
    ('attrib.py', 'projects_report'): 'known rows only; unknown ones counted, ranked by `weighted_bounds`',
    ('attrib.py', 'waste_report'): 'known writes only; the others are `unknown` rebuilds',
    ('breakdown.py', '_sums'): 'a sum per counter with `unknown_rows` beside it, null when no call reported it',
    ('breakdown.py', '_session'): 'counts rebuilds, with `cache_write_unknown_calls` beside them',
    ('breakdown.py', '_cache_day'): 'only calls that say it and do not contradict themselves, `unknown_calls` and `rebuild_unknown_calls` beside the sums',
    ('breakdown.py', 'models_report'): 'a mean prompt over the calls that reported one, `unknown_rows` beside it',
    ('cachebust.py', 'report'): 'only pairs that reported both cache counters; the others are `cache_fields_missing`',
    ('cachebust.py', 'lost_prefix'): 'null when a counter it needs is missing; a write that is never reported adds nothing, so the loss is the least it can be',
    ('capture.py', 'check'): 'what the totals hold beyond the recorded calls; null when one gap has no known size',
    ('capture.py', '_missing'): 'the size of a gap at its most; None without a size, which load and writes take as infinite',
    ('capture.py', 'shortfall'): 'a total less its calls: a call that did not report counts as 0, so the rest is the most missing',
    ('capture.py', 'summary'): 'ingest: tokens known to be missing, printed as `at least`',
    ('claudecode.py', 'combine'): 'ingest: an unknown cache part stays null; it is 0 only in the check that the known ones fit in the prompt',
    ('composition.py', '_growth'): 'only stretches in which every request has a size; growth is null when none can be compared',
    ('composition.py', '_largest'): 'picks the largest reported prompt; requests without a size are left out',
    ('composition.py', '_measured'): 'measure.total: null when nothing was reported, with the silent requests counted beside each sum',
    ('composition.py', '_pair'): 'only pairs for which cachebust.lost_prefix could say; tells a shorter prompt from a break',
    ('composition.py', 'load'): 'adds no counter: the 0 is a missing start time, used for order only',
    ('compress.py', 'events'): 'null when a write is missing',
    ('compressexp.py', '_sum4'): 'attempts that _exact() found complete; the others are intervals',
    ('compressexp.py', '_workflow'): 'null when one attempt did not report the field',
    ('core.py', '_measurement_health'): 'SQL: known cache parts only for contradiction detection; missing counters counted separately, never added to usage totals',
    ('counterfactual.py', 'units'): 'prices one known row; weighted() refuses the rest',
    ('diagnose.py', 'diagnose'): 'known rows only; `field_coverage` and `weighted_bounds` cover the others',
    ('evalharness.py', '_tokens'): 'null when one row did not report the field',
    ('experiment.py', 'window_metrics'): 'known writes only; the others are counted by tally()',
    ('gate.py', 'rebuild_count'): 'counts calls, with the number that reported; the gate turns the rest into `unknown`',
    ('gate.py', 'waste_tokens'): 'counts the calls whose write is null; it adds findings, never a counter',
    ('history.py', '_calls'): 'splits a group back into its calls: a counter that is null in the group is null in each',
    ('history.py', '_groups'): 'a sum per set of reported counters: null when the calls of the group did not report it',
    ('history.py', '_known'): 'the 0 is only in the check that the known cache parts fit in the prompt',
    ('history.py', '_use'): 'measure.total, with the calls that reported and those that did not beside it; `weighted_bounds` covers them',
    ('measure.py', 'bounds'): 'the contract',
    ('measure.py', 'cache_read_known'): 'the contract',
    ('measure.py', 'cache_read_share'): 'the contract: a rate over the calls that reported both halves',
    ('opencode.py', 'ingest'): 'no sum: of two copies of a database, the session total that counted more',
    ('optimise.py', '_derive'): 'known rows only; `input_whole` is null when one is missing, and shares use that',
    ('optimise.py', '_observed'): 'measure.total: null when nothing was reported, else printed as "at least"',
    ('optimise.py', '_r03_session'): 'sessions whose calls all have a size; thresholds use the least share',
    ('optimise.py', '_r16_tasks'): 'null when a write is missing',
    ('optimise.py', '_uncached'): 'gives the share that holds whatever the silent calls read',
    ('optimise.py', 'pressure'): 'context beside a finding, labelled as known usage; no rule tests it',
    ('optimise.py', 'project_table'): 'the least and the most each project wrote',
    ('optimise.py', 'r03_context_growth'): 'adds what the flagged sessions reported; their share and status come from weighted_share()',
    ('optimise.py', 'r04_cache_rebuilds'): 'known rebuilds only; unknown writes and reads are counted',
    ('otel.py', '_input_total'): 'ingest: null when a part is missing',
    ('prices.py', 'quote'): 'refuses a missing counter; the 0 is a missing rate for 0 tokens',
    ('profile.py', 'usage_split'): 'known rows only; `unknown_usage_calls` and `cache_unreported_calls` beside them',
    ('roundtrip.py', '_expose'): 'known rows only; `exposure_split_unknown` and `calls_without_input` hold the rest',
    ('roundtrip.py', 'analyse'): 'known rows only; `follow_up_known` counts them',
    ('routing.py', 'simulate'): 'known rows only, a labelled simulation; the others are counted as left out',
    ('session.py', '_counters'): 'each sum is beside the number of calls that did not report it; null when none did, or when the group never reports writes',
    ('sources.py', 'unreadable'): 'SQL that only proves the ledger can be read; the sum is thrown away',
    ('statusline.py', 'SUM_24H'): 'SQL: sums with the number of calls that reported beside them, joined by measure.total',
    ('webdash.py', 'headline'): 'an older payload without `cache_read_share`: only models whose every call reported both',
    ('whatif.py', '_delta'): 'gets only the sessions whatif() kept: every row known',
    ('whatif.py', 'whatif'): 'rows of unknown usage are removed first and counted; a base size that does not show is null',
}
COUNTERS = {'input_tokens', 'output_tokens', 'cached_input_tokens', 'cache_write_tokens', 'reasoning_tokens'}
ADDERS = {'sum', 'fsum', 'total', 'mean', 'fmean', 'median'}
SQL_ADDS = re.compile(r'\b(sum|total|avg|coalesce|ifnull)\s*\(', re.I)


def called(node):
    return getattr(node.func, 'id', getattr(node.func, 'attr', None)) if isinstance(node, ast.Call) else None


def is_text(node):
    """Lines of a rendered report: they show figures, they do not add them."""
    if isinstance(node, (ast.List, ast.Tuple)):
        return any(map(is_text, node.elts))
    if isinstance(node, (ast.ListComp, ast.GeneratorExp)):
        return is_text(node.elt)
    if isinstance(node, ast.BinOp):
        return is_text(node.left) or is_text(node.right)
    return isinstance(node, ast.JoinedStr) or isinstance(node, ast.Constant) and isinstance(node.value, str)


def zero(node):
    return isinstance(node, ast.Constant) and type(node.value) in (int, float) and node.value == 0


def counter_lists(trees):
    """Names of module constants that list counters, such as measure.COUNTERS."""
    return {t.id for tree in trees for n in tree.body if isinstance(n, ast.Assign) and isinstance(n.value, (ast.Tuple, ast.List, ast.Set))
            and any(isinstance(c, ast.Constant) and c.value in COUNTERS for c in ast.walk(n.value))
            for t in n.targets if isinstance(t, ast.Name)}


def adds_counters(function, lists):
    """Whether a function adds up counters it reads, by name or through a variable or list that holds them. It follows
    names inside one function only: a sum split over two functions is for the hiding tests to catch."""
    held = set(lists)

    def reads(node):
        if isinstance(node, ast.Compare) and all(isinstance(o, (ast.Is, ast.IsNot)) for o in node.ops):
            return False  # asks whether it was reported
        if isinstance(node, ast.Constant):
            return isinstance(node.value, str) and node.value in COUNTERS
        if called(node) in ('cache_write', 'after_idle'):  # measure.cache_write reads the counter named after it, attrib.after_idle yields it
            return True
        if isinstance(node, ast.Name) and node.id in held or isinstance(node, ast.Attribute) and node.attr in lists:
            return True
        return any(map(reads, node.values if isinstance(node, ast.Dict) else ast.iter_child_nodes(node)))

    nodes, before = list(ast.walk(function)), None
    while before != len(held):
        before = len(held)
        for n in nodes:
            source, targets = ((n.value, n.targets) if isinstance(n, ast.Assign) else
                               (n.iter, [n.target]) if isinstance(n, (ast.For, ast.comprehension)) else
                               (n.value, [n.target]) if isinstance(n, ast.NamedExpr) else (None, ()))
            if source is not None and reads(source):
                held |= {x.id for t in targets for x in ast.walk(t) if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Store)}

    def adds(n):
        if isinstance(n, ast.Constant):
            return isinstance(n.value, str) and SQL_ADDS.search(n.value) and any(c in n.value for c in COUNTERS)
        if isinstance(n, ast.AugAssign):
            return isinstance(n.op, ast.Add) and not is_text(n.value) and reads(n.value)
        if isinstance(n, ast.Assign) and isinstance(n.value, ast.BinOp) and isinstance(n.value.op, ast.Add):  # t = t + x
            return ast.unparse(n.targets[0]) in map(ast.unparse, (n.value.left, n.value.right)) and reads(n.value)
        if isinstance(n, ast.BoolOp):
            return isinstance(n.op, ast.Or) and zero(n.values[-1]) and reads(n.values[0])
        return called(n) in ADDERS and any(map(reads, n.args)) or \
            called(n) == 'get' and len(n.args) == 2 and zero(n.args[1]) and reads(n.args[0])

    return any(map(adds, nodes))


def raw_adders(sources):
    trees = {name: ast.parse(text) for name, text in sources.items()}
    lists, found = counter_lists(trees.values()), set()
    for name, tree in trees.items():
        for owner in ast.walk(tree):
            for n in owner.body if isinstance(owner, (ast.Module, ast.ClassDef)) else ():
                if not isinstance(n, ast.ClassDef) and adds_counters(n, lists):
                    found.add((name, getattr(n, 'name', None) or ast.unparse(n.targets[0] if isinstance(n, ast.Assign) else n)))
    return found


def test_every_function_that_adds_up_raw_counters_says_what_it_does_with_unknown_usage():
    found = raw_adders({p.relative_to(PACKAGE).as_posix(): p.read_text(encoding='utf-8') for p in PACKAGE.rglob('*.py')})
    new, gone = sorted(found - set(RAW)), sorted(set(RAW) - found)
    assert new == [], 'new raw sums: use tokenscope/measure.py, or list them in RAW with the answer'
    assert gone == [], 'these no longer add up raw counters: remove them from RAW'


@pytest.mark.parametrize('body', [
    "return sum(r['input_tokens'] or 0 for r in rows)",
    "return sum(r['output_tokens'] for r in rows if r['output_tokens'] is not None)",
    "return sum(r.get('cached_input_tokens', 0) for r in rows)",
    "t = 0\n    for r in rows:\n        t += r['input_tokens']\n    return t",
    "t = 0\n    for r in rows:\n        t = t + r['input_tokens']\n    return t",
    "sizes = [r['input_tokens'] for r in rows]\n    known = [s for s in sizes if s]\n    return statistics.median(known)",
    "return sum(measure.cache_write(r, silent) or 0 for r in rows)",
    "return {k: sum(r[k] or 0 for r in rows) for k in FIELDS}",
    "return sum(sum(r[k] for r in rows) for k in measure.FIELDS)",
    "return rows.execute('SELECT SUM(input_tokens) FROM requests')",
    "return rows.execute('SELECT COALESCE(output_tokens, 0) FROM requests')"])
def test_a_raw_sum_is_seen_however_it_is_written(body):
    fields = "FIELDS = ('input_tokens', 'output_tokens')\n"
    assert raw_adders({'new.py': f'{fields}def bypass(rows):\n    {body}\n'}) == {('new.py', 'bypass')}


@pytest.mark.parametrize('body', [
    "return sum(r['input_tokens'] is None for r in rows)",
    "return measure.add(measure.bounds(r, w) for r in rows)",
    "return [r['input_tokens'] for r in rows]",
    "lines = []\n    lines += [f\"{r['input_tokens']} in\" for r in rows]\n    return lines"])
def test_reading_counting_and_printing_are_not_raw_sums(body):
    assert raw_adders({'new.py': f'def fine(rows):\n    {body}\n'}) == set()


@pytest.mark.parametrize('pricer', sorted(PRICERS - {'weighted'}))
def test_the_inventory_names_cover_the_import_aliases(pricer):
    for source in PACKAGE.rglob('*.py'):
        for node in ast.walk(ast.parse(source.read_text(encoding='utf-8'))):
            if isinstance(node, ast.ImportFrom):
                for a in node.names:
                    assert not (a.name in PRICERS and (a.asname or a.name) not in PRICERS), (source.name, a.asname)


ROW = dict(input_tokens=1000, output_tokens=10, cached_input_tokens=600, cache_write_tokens=100)


@pytest.mark.parametrize('broken', [dict(input_tokens=None), dict(output_tokens=None), dict(cached_input_tokens=None),
                                    dict(cache_write_tokens=None), dict(cached_input_tokens=950)])
def test_a_row_of_unknown_usage_has_no_price(broken):
    for price in (lambda r: diagnose.weighted(r, diagnose.DEFAULT_WEIGHTS), lambda r: counterfactual.units(r, 1.0),
                  lambda r: counterfactual.units(r, 1.0, cold=True)):
        with pytest.raises(ValueError):
            price(dict(ROW, **broken))


def test_a_known_row_is_priced_as_before():
    assert diagnose.weighted(ROW, diagnose.DEFAULT_WEIGHTS) == dict(uncached=300, cache_read=60.0, cache_write=125.0, output=50)


STATUS = ('collect_evidence', 'observation', 'experiment', 'investigate', 'verified')
HIDE = dict(write=('cache_write_tokens',), read=('cached_input_tokens',), split=('cached_input_tokens', 'cache_write_tokens'),
            output=('output_tokens',), input=('input_tokens',),
            all=('input_tokens', 'output_tokens', 'cached_input_tokens', 'cache_write_tokens'))


def findings(kw, project):
    d = workloads.doc(kw, project)
    assert d['rule_errors'] == [] and op.render(d)
    # one R05 at most, for the model that carries half or more: with an exact tie either model is a true answer
    return {f['rule'] if f['rule'] == 'R05' else f['id']: f for f in d['findings']}


def share(f):
    return f['impact'].get('share_of_window_input', f['impact'].get('share_of_window_weighted'))


@pytest.mark.parametrize('n', [n for n in range(1, 24) if hasattr(workloads, f's{n}')])
def test_hiding_usage_never_adds_to_the_recommendations(n):
    kw = getattr(workloads, f's{n}')()
    for project in (None, 'hot') if n == 21 else (None,):
        base = findings(kw, project)
        for mode, keys in HIDE.items():
            for fraction in (0.02, 0.3, 0.95):
                for seed in range(2):
                    rng = random.Random(f'{n} {mode} {fraction} {seed}')
                    rows = [dict(r, **dict.fromkeys(keys)) if rng.random() < fraction else r for r in kw['rows']]
                    for key, f in findings(dict(kw, rows=rows), project).items():
                        where, before = (mode, fraction, seed, project, f['rule'], f['title']), base.get(key)
                        assert before is not None, where
                        assert STATUS.index(f['status']) <= STATUS.index(before['status']), where
                        assert share(f) is None or (share(before) is not None and share(f) <= share(before)), where


def test_a_project_is_not_singled_out_while_its_comparables_may_have_written_as_much():
    """'hot' writes 4,000 of every 10,000 prompt tokens, the others 500. A call of theirs that reports neither cache
    counter may have written all of it; one that reports 9,000 read may have written only the other 1,000."""
    rows = workloads.project_rows('hot', 3, write=4_000) + workloads.project_rows('b', 3) + workloads.project_rows('c', 3)
    meta = workloads.meta_for(hot=3, b=3, c=3)

    def r14(**hidden):
        changed = [dict(r, **hidden) if r['session_id'][0] in 'bc' and i % 2 else r for i, r in enumerate(rows)]
        return workloads.pick(workloads.doc(dict(rows=changed, meta=meta), 'hot'), 'R14')

    assert r14() and r14(cache_write_tokens=None)
    assert not r14(cache_write_tokens=None, cached_input_tokens=None)
    assert not r14(input_tokens=None)
