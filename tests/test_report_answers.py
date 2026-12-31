"""What a report prints, against the rows it was made from: small shares, missing usage, quiet windows, partial days."""
import json
import time

import pytest

from test_v2 import call
from tokenscope import breakdown, dashboard_data, measure, summary
from tokenscope.cli import main

DAY = 86400


def said(capsys, *args):
    capsys.readouterr()
    assert main([str(a) for a in args]) == 0
    return capsys.readouterr().out


# --- a share is 0% or 100% only when it is ------------------------------------------------------------------------

@pytest.mark.parametrize('share, places, text', [
    (None, 0, 'unknown'), (0, 0, '0%'), (1, 0, '100%'), (0.001, 0, '<1%'), (0.996, 0, '>99%'), (0.61, 0, '61%'),
    (0.0001, 1, '<0.1%'), (0.9999, 1, '>99.9%'), (0.25, 1, '25.0%'), (0.0, 1, '0.0%')])
def test_share_text(share, places, text):
    assert measure.share_text(share, places) == text


def test_a_model_that_was_used_never_reads_0_percent(tmp_path, capsys):
    db, now = tmp_path / 'tokenscope' / 'ledger.sqlite3', time.time()
    for i in range(3):
        call(db, i, 's', now - 100 + i, now - 99 + i, 100_000, model='big', read=100)
    call(db, 9, 't', now - 60, now - 59, 100, out=0, model='tiny')
    today = said(capsys, 'today', '--home', tmp_path)
    assert 'big >99%, tiny <1%' in today and 'big 100%' not in today and '0%,' not in today
    models = said(capsys, 'models', '--home', tmp_path)
    assert '(<0.1%)' in models and '(>99.9%)' in models and 'cache-read <1%' in models
    d = json.loads(said(capsys, 'today', '--home', tmp_path, '--json'))
    assert [m for m, _ in d['by_model']] == ['big', 'tiny'] and all(0 < v < 100 for _, v in d['by_model'])
    page = dashboard_data.overview(tmp_path, days=1, now=now)['today']['by_model']
    assert all(0 < v < 100 for _, v in page) and sum(v for _, v in page) == 100


def test_the_only_model_still_reads_100_percent():
    assert summary._shares({'m': 0.1 + 0.2}, 3) == [('m', 100)] and summary._shares({}, 3) == []
    d = breakdown.models_report([], {})
    assert d['models'] == [] and 'models' in breakdown.render_models(d)
