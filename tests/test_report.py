"""tokenscope report: self-contained HTML, escaping, unknown days, privacy defaults, file/stdout handling."""
import io
import re
import sqlite3
import sys

import pytest

from test_breakdown import T0, home_with
from test_v2 import call
from tokenscope import report
from tokenscope.cli import main

NASTY = '<script>alert(1)</script>'
QUOTE = '" onload=x'


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr('time.time', lambda: T0)
    return home_with(tmp_path)


def page(home, **kw):
    return report.build(home, None, kw.pop('days', 14), T0, **kw)


def test_self_contained_and_accessible(home):
    out = page(home)
    for bad in ('http://', 'https://', '<script', '<link', ' src=', 'url(http', '@import', '<img', '<iframe'):
        assert bad not in out
    assert "default-src 'none'; style-src 'unsafe-inline'; img-src data:" in out
    assert 'Weighted units are a proxy, not billing.' in out and 'Generated' in out and '2026-12-10 12:00 UTC' in out
    assert out.count('<caption>') == 4 and '<th scope="col"' in out and '<svg' in out and '<title id="ct">' in out
    assert 'prefers-color-scheme:dark' in out and 'font-variant-numeric:tabular-nums' in out and 'overflow-x:auto' in out
    assert 'gradient' not in out.replace('url(#hatch)', '') and 'animation' not in out


def test_uncovered_days_are_unknown_not_zero(home):
    out = page(home)
    # ledger starts 3 days before T0: 14-day window has 10 uncovered days, each a hatched box + an 'unknown' table row
    assert out.count('class="unk"') == 10 and out.count(report.NOT_COVERED) >= 10 + 1  # + legend
    assert out.count(f'<td>{report.NOT_COVERED}</td>') == 10
    assert 'Ledger coverage starts' in out and 'class="mark"' in out  # a covered day has calls with unknown usage
    assert 'unknown' in out


def test_deterministic(home):
    assert page(home) == page(home)
    assert page(home, multipliers={'opus': 2}) != page(home)


def meta_session(home, sid, model, cwd=None):
    with sqlite3.connect(home / 'state.db') as c:
        c.execute('INSERT INTO sessions VALUES (?,?,?,?,?)', (sid, model, cwd, cwd, None))


def test_escaping(tmp_path):
    home = home_with(tmp_path)
    (home / 'profiles' / 'a&b').mkdir()  # the ledger keeps only identifier-shaped model names; state.db names are free text
    ledger = home / 'profiles' / 'a&b' / 'tokenscope' / 'ledger.sqlite3'
    call(ledger, 90, 'nasty-session', T0 - 50, T0 - 49, 100)
    call(ledger, 91, 'q-session', T0 - 40, T0 - 39, 100)
    meta_session(home, 'nasty-session', NASTY, '/x/' + NASTY)
    meta_session(home, 'q-session', QUOTE, '/x/' + QUOTE)
    for kw in ({}, {'include_projects': True, 'include_session_ids': True}):
        out = page(home, **kw)
        assert '<script' not in out and QUOTE not in out and NASTY not in out
        assert '&lt;script&gt;alert(1)&lt;/script&gt;' in out and '&quot; onload=x' in out and 'a&amp;b' in out
    assert '<td>&lt;script&gt;' in page(home)  # model still shown, as text
    assert '&quot; onload=x' not in page(home).split('<h2>Projects</h2>')[1]  # project names stay hidden by default
    assert '&quot; onload=x' in page(home, include_projects=True).split('<h2>Projects</h2>')[1]


def test_privacy_defaults(home, tmp_path):
    out = page(home)
    assert str(tmp_path) not in out and 'C:\\' not in out and 'C:/' not in out and 'proj</td>' not in out
    assert not any(s in out for s in ('hubsession', 'kidsession', 'othersession', 'state.db', 'ledger.sqlite3'))
    assert 'project 1' in out and report.sources.sid8('hubsession') in out
    full = page(home, include_session_ids=True, include_projects=True)
    assert 'hubsession' in full and 'proj</td>' in full and 'project 1' not in full
    assert str(tmp_path) not in full and 'C:\\' not in full


def test_cli_out_force_and_exit_codes(home, tmp_path, capsys):
    dest = tmp_path / 'r.html'
    assert main(['report', '--home', str(home), '--out', str(dest)]) == 0
    text = dest.read_text(encoding='utf-8')
    assert text.startswith('<!DOCTYPE html>') and 'Weighted units are a proxy' in text
    dest.write_text('keep', encoding='utf-8')
    assert main(['report', '--home', str(home), '--out', str(dest)]) == 2 and dest.read_text() == 'keep'
    assert 'pass --force' in capsys.readouterr().err
    assert main(['report', '--home', str(home), '--out', str(dest), '--force']) == 0 and dest.read_text(encoding='utf-8') == text
    assert main(['report', '--home', str(home)]) == 2  # neither --out nor --stdout
    assert main(['report', '--home', str(tmp_path / 'empty'), '--out', str(tmp_path / 'x.html')]) == 3
    assert not (tmp_path / 'x.html').exists()
    with pytest.raises(SystemExit) as e:
        main(['report', '--home', str(home), '--out', str(dest), '--stdout'])
    assert e.value.code == 2


def test_cli_stdout_is_utf8_bytes_on_cp1252(home, monkeypatch):
    call(home / 'tokenscope' / 'ledger.sqlite3', 95, 'uni', T0 - 30, T0 - 29, 100)
    meta_session(home, 'uni', 'mod\u00e9l\u20ac')
    buf = io.BytesIO()
    monkeypatch.setattr(sys, 'stdout', io.TextIOWrapper(buf, encoding='cp1252', errors='strict'))
    assert main(['report', '--home', str(home), '--stdout']) == 0
    sys.stdout.flush()
    assert 'mod\u00e9l\u20ac' in buf.getvalue().decode('utf-8')
    assert re.search(rb'<meta charset="utf-8">', buf.getvalue())
