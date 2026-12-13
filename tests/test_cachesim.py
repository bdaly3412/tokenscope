import json
import sqlite3
import subprocess
import sys
import time

import pytest

from tokenscope import cachesim as cs
from tokenscope import sources
from tokenscope.cli import main
from test_v2 import call

NOW = time.time()
H = 3600.0
SENTINEL = 'zq-sentinel-7731'
ANSWER_A = 'the invoice total is computed by summing every line item and then applying the regional tax rate'
ANSWER_B = 'completely unrelated words about weather gardens and holiday plans for the whole family this summer'


class Home:
    """Synthetic home: state.db messages + ledger rows. Each turn spends 1000 input + 100 output tokens (units 1500 at x1)."""

    def __init__(self, tmp_path, active=True, summary=True):
        self.home = tmp_path / 'hermes'
        self.home.mkdir(parents=True)
        self.db = sqlite3.connect(self.home / 'state.db')
        cols = 'session_id TEXT, role TEXT, content TEXT, tool_calls TEXT, timestamp REAL, id INTEGER PRIMARY KEY AUTOINCREMENT'
        self.db.executescript(f'CREATE TABLE sessions (id TEXT PRIMARY KEY, model TEXT, cwd TEXT, git_repo_root TEXT, parent_session_id TEXT);'
                              f'CREATE TABLE messages ({cols}{", active INTEGER DEFAULT 1" if active else ""}'
                              f'{", _compressed_summary INTEGER DEFAULT 0" if summary else ""})')
        self.n = 0

    def turn(self, sid, ago_h, user, answer=ANSWER_A, model='big', tools=False, usage=True, ledger=True):
        t = NOW - ago_h * H
        self.db.execute('INSERT INTO messages (session_id, role, content, tool_calls, timestamp) VALUES (?,?,?,?,?)', (sid, 'user', user, None, t))
        if tools:
            self.db.execute('INSERT INTO messages (session_id, role, content, tool_calls, timestamp) VALUES (?,?,?,?,?)',
                            (sid, 'assistant', '', '[{"id": "c1"}]', t + 1))
        self.db.execute('INSERT INTO messages (session_id, role, content, tool_calls, timestamp) VALUES (?,?,?,?,?)', (sid, 'assistant', answer, None, t + 2))
        if ledger:
            self.n += 1
            extra = {} if usage else {'usage': None}
            call(self.home / 'tokenscope' / 'ledger.sqlite3', f'c{self.n}', sid, t + 0.5, t + 1.5, 1000, out=100, model=model, **extra)
        self.db.commit()
        return self

    def run(self, **kw):
        self.db.close()
        since = NOW - 30 * 86400
        turns = cs.load_turns(self.home, None, since)
        rows = sources.load_requests(self.home)
        args = dict(thresholds=[1.0, 0.9, 0.7], mult={'big': 1.0, 'small': 0.5})
        args.update(kw)
        return cs.simulate(turns, rows, {}, args.pop('mult'), args.pop('thresholds'), **args)


def block(d, th):
    return next(b for b in d['thresholds'] if b['threshold'] == th)


def test_exact_hit_and_normalisation(tmp_path):
    h = Home(tmp_path).turn('a', 10, 'How is the invoice total computed?').turn('b', 5, '  how is  the INVOICE total computed？')
    d = h.run()
    b = block(d, 1.0)
    assert d['turns_eligible'] == 2 and b['exact_hits'] == 1 and b['hits'] == 1 and b['divergent_hits'] == 0
    assert b['optimistic_saving_units'] == b['net_saving_units'] == 1500 and b['optimistic_pct_of_eligible_units'] == 50.0


def test_near_hit_needs_threshold(tmp_path):
    q1 = 'explain how the invoice tax rate is applied to each line item in the billing module'
    q2 = 'explain how the invoice tax rate is applied to every line item in the billing module'  # 6 of 14 shingles shared => ~0.43
    q3 = 'explain how the invoice tax rate is applied to each line item in the billing code'  # high overlap
    d = Home(tmp_path).turn('a', 10, q1).turn('b', 8, q3).turn('c', 6, q2).run(thresholds=[1.0, 0.8, 0.3])
    assert block(d, 1.0)['hits'] == 0
    assert block(d, 0.8)['near_hits'] == 1 and block(d, 0.3)['near_hits'] == 2 and block(d, 0.3)['exact_hits'] == 0


def test_followup_tool_mutable_exclusions_and_lift_flags(tmp_path):
    h = Home(tmp_path)
    h.turn('a', 20, 'what does the parser do').turn('a', 19, 'what does the parser do')  # second is a follow-up in session a
    h.turn('b', 18, 'summarise the billing module', tools=True)
    h.turn('c', 17, 'summarise the billing module', tools=True)  # first turn of c, tools
    h.turn('d', 16, 'what is the latest build status')
    h.turn('e', 15, 'what is the latest build status')
    d = h.run()
    assert d['exclusions'] == dict(followup=1, tool_dependent=2, mutable=2, empty_text=0, unknown_cost=0)
    assert d['turns'] == 6 and d['turns_eligible'] == 1
    assert d['redundant_but_excluded']['followup']['turns'] == 1 and d['redundant_but_excluded']['tool_dependent']['turns'] == 1
    assert d['redundant_but_excluded']['mutable']['turns'] == 1 and d['redundant_but_excluded']['mutable']['units'] == 1500
    h2 = Home(tmp_path / 'x')
    h2.turn('a', 20, 'what does the parser do').turn('a', 19, 'what does the parser do')
    d2 = h2.run(followups=True)
    assert d2['exclusions']['followup'] == 0 and block(d2, 1.0)['exact_hits'] == 1


def test_tool_turns_lift_and_mutable_word_boundaries(tmp_path):
    h = Home(tmp_path).turn('a', 20, 'summarise the billing module', tools=True).turn('b', 19, 'summarise the billing module', tools=True)
    h.turn('c', 18, 'explain knowledge of unknown nowhere').turn('d', 17, 'explain knowledge of unknown nowhere')  # contains 'now' inside words only
    d = h.run(tool_turns=True)
    assert d['exclusions']['tool_dependent'] == 0 and d['exclusions']['mutable'] == 0 and block(d, 1.0)['exact_hits'] == 2


def test_ttl_and_model_keying(tmp_path):
    h = Home(tmp_path).turn('a', 300, 'same question').turn('b', 10, 'same question')  # 290 h apart > 168 h
    assert block(h.run(), 1.0)['hits'] == 0
    h = Home(tmp_path / 'y')
    h.turn('a', 300, 'same question').turn('b', 10, 'same question')
    assert block(h.run(ttl_hours=400), 1.0)['hits'] == 1
    h = Home(tmp_path / 'z')
    h.turn('a', 10, 'same question', model='big').turn('b', 9, 'same question', model='small')
    assert block(h.run(), 1.0)['hits'] == 0


def test_divergent_answer_reduces_net_saving(tmp_path):
    h = Home(tmp_path).turn('a', 10, 'same question', answer=ANSWER_A).turn('b', 9, 'same question', answer=ANSWER_B)
    b = block(h.run(), 1.0)
    assert b['hits'] == 1 and b['divergent_hits'] == 1 and b['optimistic_saving_units'] == 1500 and b['net_saving_units'] == -1500


def test_net_saving_mixed_agree_and_divergent(tmp_path):
    h = Home(tmp_path).turn('a', 10, 'q one', answer=ANSWER_A).turn('b', 9, 'q one', answer=ANSWER_A)
    h.turn('c', 8, 'q two', answer=ANSWER_A).turn('d', 7, 'q two', answer=ANSWER_B)
    b = block(h.run(), 1.0)
    assert b['hits'] == 2 and b['divergent_hits'] == 1 and b['optimistic_saving_units'] == 3000 and b['net_saving_units'] == 0.0  # +1500 -1500
    h = Home(tmp_path / 'm')
    h.turn('a', 10, 'q one', answer=ANSWER_A).turn('b', 9, 'q one', answer=ANSWER_A).turn('c', 8, 'q one', answer=ANSWER_A)
    h.turn('d', 7, 'q two', answer=ANSWER_A).turn('e', 6, 'q two', answer=ANSWER_B)
    b = block(h.run(), 1.0)
    assert b['hits'] == 3 and b['divergent_hits'] == 1 and b['net_saving_units'] == 1500.0


def test_unknown_usage_counted_not_priced(tmp_path):
    h = Home(tmp_path).turn('a', 10, 'q one', ledger=False).turn('b', 9, 'q one').turn('c', 8, 'q one')
    h.turn('d', 7, 'q two', usage=False)
    d = h.run()
    assert d['exclusions']['unknown_cost'] == 2 and d['turns_unknown_cost'] == 2 and d['turns_eligible'] == 2
    assert d['all_turn_units'] == 3000 and block(d, 1.0)['exact_hits'] == 1  # the unpriced first turn is never a cache source


def test_missing_active_and_summary_columns(tmp_path):
    h = Home(tmp_path, active=False, summary=False).turn('a', 10, 'same question').turn('b', 9, 'same question')
    assert block(h.run(followups=True), 1.0)['exact_hits'] == 1


def test_compressed_summary_row_is_not_a_turn(tmp_path):
    h = Home(tmp_path).turn('a', 10, 'same question')
    h.db.execute("INSERT INTO messages (session_id, role, content, timestamp, _compressed_summary) VALUES ('a','user','summary of earlier work',?,1)", (NOW - 9 * H,))
    assert h.run()['turns'] == 1


def test_scales_to_thousands_of_turns():
    rows, turns = [], []
    for i in range(4000):
        text = f'please review module {i % 700} and explain what it does in detail with examples ' + ' '.join(f'w{(i % 700 * 7 + k) % 50}' for k in range(8))
        t = NOW - 3600 * 100 + i * 20
        turns.append(dict(profile='p', session=f's{i}', ts=t, end=None, text=cs.normalize(text), answer=cs.shingles('answer ' + str(i % 700) + ' x y'), tools=False, first=True))
        rows.append(dict(session_id=f's{i}', started_at=t + 1, kind='main', model='big', input_tokens=1000, output_tokens=10,
                         cached_input_tokens=0, cache_write_tokens=0))
    start = time.time()
    d = cs.simulate(turns, rows, {}, {'big': 1.0}, [1.0, 0.8])
    assert time.time() - start < 20 and d['turns_eligible'] == 4000 and block(d, 0.8)['hits'] >= block(d, 1.0)['hits'] > 0


def test_privacy_no_text_in_output(tmp_path, capsys):
    h = Home(tmp_path).turn('sess-secret-1', 10, f'how do I {SENTINEL}', answer=f'{ANSWER_A} {SENTINEL}').turn('sess-secret-2', 9, f'how do I {SENTINEL}', answer=ANSWER_B)
    h.db.close()
    for extra in ([], ['--json']):
        assert main(['cache-sim', '--home', str(h.home), '--include-followups', *extra]) == 0
        out = capsys.readouterr().out
        assert 'sess-secret' not in out and SENTINEL not in out and 'invoice' not in out
    assert 'SIMULATION: no cache was built or consulted' in out


def test_json_schema_keys_and_text_render(tmp_path, capsys):
    h = Home(tmp_path).turn('a', 10, 'same question').turn('b', 9, 'same question')
    h.db.close()
    assert main(['cache-sim', '--home', str(h.home), '--json']) == 0
    d = json.loads(capsys.readouterr().out)
    assert d['schema'] == 'tokenscope.cachesim.v1' and d['label'] == cs.LABEL
    assert {'assumptions', 'exclusions', 'redundant_but_excluded', 'thresholds', 'caveats', 'turns', 'all_turn_units'} <= set(d)
    assert [b['threshold'] for b in d['thresholds']] == [1.0, 0.9, 0.8, 0.7]
    assert {'exact_hits', 'near_hits', 'divergent_hits', 'optimistic_saving_units', 'net_saving_units', 'net_pct_of_all_units'} <= set(d['thresholds'][0])
    assert any('proxy' in c for c in d['caveats']) and any('lower bound' in c for c in d['caveats'])
    assert main(['cache-sim', '--home', str(h.home)]) == 0
    assert 'caveats:' in capsys.readouterr().out


@pytest.mark.parametrize('bad', [['--thresholds', '0'], ['--thresholds', '1.5'], ['--thresholds', '0.9,x'], ['--thresholds', 'nan'], ['--thresholds', '']])
def test_bad_thresholds_exit_3(tmp_path, bad):
    h = Home(tmp_path).turn('a', 10, 'same question')
    h.db.close()
    assert main(['cache-sim', '--home', str(h.home), *bad]) == 3


def test_no_ledger_exit_3(tmp_path):
    assert main(['cache-sim', '--home', str(tmp_path)]) == 3


def test_help_renders():
    run = subprocess.run([sys.executable, '-m', 'tokenscope', 'cache-sim', '--help'], capture_output=True, text=True, timeout=10)
    assert run.returncode == 0 and run.stderr == '' and '--thresholds' in run.stdout
