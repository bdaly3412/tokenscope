"""#131: a report cannot bypass the measurement contract without one of these failing.

1. The function that prices a row refuses one of unknown usage, so no report can count a missing number as 0.
2. Every caller of it is listed below with what it does about the rows it must leave out.
3. Hiding usage counters never gives an `optimise` finding, raises its status or raises a share it reports."""
import ast
import random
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
