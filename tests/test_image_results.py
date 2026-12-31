"""An image in a tool result has no recorded size: unknown, never 0 tokens (docs/measurement.md)."""
import json
import re
import shutil
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_agent_profiling import fixture, tool_rows
from test_claudecode import asst, result, use, write

from tokenscope import attrib, claudecode, codex, composition, dashboard_data as dd, mcpserver, opencode, optimise, profile, sdk, summary
from tokenscope.cli import main

ROOT = Path(__file__).resolve().parents[1]
IMAGE = {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png', 'data': 'A' * 400}}


@pytest.fixture
def ask(tmp_path, capsys):
    """A Claude Code session that read one picture three times and one text file, and what each command says of it."""
    lines = []
    for i, (path, content) in enumerate([('/x/a.png', [IMAGE])] * 3 + [('/x/b.txt', 'y' * 400)]):
        lines += [asst(10 * i, f'm{i}', f'r{i}', [use(f't{i}', 'Read', file_path=path)]), result(10 * i + 5, f't{i}', content)]
    write(tmp_path, [*lines, asst(60, 'm9', 'r9')])
    claudecode.ingest(tmp_path / 'projects', tmp_path / 'h')

    def run(*command):
        code = main([*command, '--home', str(tmp_path / 'h'), *(['--claude-dir', str(tmp_path)] if command[0] != 'check' else [])])
        return code, capsys.readouterr().out
    return run


def test_tools_and_waste_say_that_an_image_has_no_recorded_size(ask):
    (tool,) = json.loads(ask('tools', '--json')[1])['tools']
    assert (tool['calls'], tool['result_tokens'], tool['image_results']) == (4, 100, 3)
    line = next(x for x in ask('tools')[1].splitlines() if x.startswith('Read '))
    assert 'at least: 3 held images, size not recorded' in line
    (found,) = json.loads(ask('waste', '--json')[1])['findings']
    assert (found['kind'], found['tokens'], found['image_results']) == ('repeated_file_reads', 0, 2)
    text = ask('waste')[1]
    assert 'unknown tokens (2 held images, size not recorded)' in text and ' 0 tokens' not in text
    assert 'unknown tokens (2 held' in summary.first_action(dict(waste=[found], by_model=[]))


def test_check_does_not_pass_a_waste_limit_on_images_it_cannot_size(ask, tmp_path, monkeypatch):
    monkeypatch.setattr(claudecode, 'default_dir', lambda *_: tmp_path)
    code, out = ask('check', '--max-waste-per-day', '100', '--json', '--strict')
    (rule,) = json.loads(out)['rules']
    assert code == 4 and rule['status'] == 'unknown' and rule['observed'] is None
    assert '2 repeated file reads held images' in rule['reason']


def test_sizes_without_images_read_as_before():
    row = dict(tool='Read', chars=400, session='s', later_calls=2, path=None)
    (t,) = attrib.tools_report([row])['tools']
    assert attrib.tool_sizes(t) == dict(result_tokens='100', reread_tokens='200', max_result_tokens='100') and attrib.images_text(t) == ''
    (t,) = attrib.tools_report([dict(row, chars=0, images=1)])['tools']
    assert set(attrib.tool_sizes(t).values()) == {'unknown'}
    assert attrib.waste_size(dict(tokens=1200)) == '1,200 tokens'


@pytest.mark.parametrize('agent, module, name', [('codex', codex, '_output'), ('opencode', opencode, '_tool')])
def test_the_other_agents_mark_results_with_images(tmp_path, monkeypatch, agent, module, name):
    monkeypatch.setattr(sdk, 'FILE_DAYS', 3650)
    root, ingest = fixture(agent, tmp_path)
    ingest(root, tmp_path / 'h')
    assert not any('images' in r for r in tool_rows(agent, root, tmp_path / 'h'))
    read = getattr(module, name)
    add = (lambda got: got and (got[0], 1)) if agent == 'codex' else (lambda got: dict(got, images=1))
    monkeypatch.setattr(module, name, lambda *a: add(read(*a)))
    rows = tool_rows(agent, root, tmp_path / 'h')
    assert rows and all(r['images'] == 1 for r in rows)


def test_composition_does_not_show_a_picture_as_zero_tokens(ask):
    (source,) = json.loads(ask('composition', '--json')[1])['sources']
    (part,) = [p for p in source['components']['parts'] if p['component'] == 'Read']
    assert (part['items'], part['est_tokens'], part['image_results']) == (4, 100, 3)
    line = next(x for x in ask('composition')[1].splitlines() if x.strip().startswith('Read ') and 'items' in x)
    assert 'at least: 3 held images, size not recorded' in line
    alone = dict(part, est_tokens=0, est_resent_tokens=0)
    assert composition._least(0, alone) == 'unknown' and composition._least(0, dict(alone, image_results=0)) == '~0'


def test_every_other_summary_of_waste_says_it_too(ask, tmp_path, monkeypatch):
    monkeypatch.setattr(claudecode, 'default_dir', lambda *_: tmp_path)
    (found,) = dd.waste(tmp_path / 'h')['findings']
    assert (found['tokens'], found['image_results']) == (0, 2)
    text, data = mcpserver.context_waste(tmp_path / 'h', dict(agent='all', days=7), time.time())
    assert 'repeated file reads: 1 (unknown tokens (2 held images, size not recorded))' in text and data['findings'][0]['image_results'] == 2
    lines = '\n'.join(profile._finding_lines(dict(findings=[found], tool_output=None, unknown_cache_write_calls=0, idle_gap_rebuilds=0)))
    assert 'extra-read tokens unknown)' in lines


def test_a_picture_read_again_is_not_called_the_same_size():
    """Rule R02 is about reads of identical size. Two pictures both have 0 recorded characters."""
    def repeats(**more):
        rows = [dict(tool='Read', path='/x/a.png', session='s', chars=0, ts=i, bounded=False, later_calls=1, profile='p', **more) for i in range(14)]
        return optimise.r02_repeated_reads(SimpleNamespace(rs=rows, source='all', days=7, tool_input_whole=1000, bad_results=0))
    assert repeats() and repeats(images=1) == []


@pytest.mark.parametrize('name', ['dashboard/dist/index.js', 'desktop/plugin.js'])
def test_the_hermes_tabs_do_not_show_a_picture_as_zero_tokens(name):
    js = (ROOT / name).read_text(encoding='utf-8')
    parts = [re.search(rf'^( *)const {const} = (?:.*;|.*\{{.*\n(?:.*\n)*?\1\}};?)$', js, re.M).group(0)
             for const in ('nf', 'full', 'compact', 'least', 'imageNote', 'EVID', 'SKIP_EVID')]
    parts = ['const DASH = "-", safe = String;', *parts, re.search(r'^( *)function evidenceItems\(.*\n(?:.*\n)*?\1\}$', js, re.M).group(0)]
    ev = "evidenceItems({files: 2, repeat_read_tokens: 0, image_results: 2}).map((x) => x.join(' '))"
    got = node('\n'.join(parts), f"[least(0, 2), least(1500, 1), least(0, 0), least(1500), imageNote(1), imageNote(2), {ev}]")
    assert got == ['unknown', 'at least 1.5K', '0', '1.5K', '1 result held an image, size not recorded',
                   '2 results held an image, size not recorded',
                   ['2 files read repeatedly', 'unknown tokens in repeat reads', '2 held an image, size not recorded']]
    for call in ('least(r.result_tokens, r.image_results)', 'least(r.reread_tokens, r.image_results', 'least(f.tokens, f.image_results)'):
        assert call in js


def test_the_standalone_dashboard_does_not_show_a_picture_as_zero_tokens():
    js = (ROOT / 'tokenscope/web/app.js').read_text(encoding='utf-8')
    parts = ['const num = String, atLeast = (n, partial) => (partial ? `at least ${n}` : `${n}`), exact = String;']
    parts += [re.search(rf'^const {const} = .*$', js, re.M).group(0) for const in ('least', 'imagesNote')]
    got = node('\n'.join(parts), "[least(0, 2), least(9, 2), least(0, 0), imagesNote([{tool: 'Read', image_results: 2}, {tool: 'Bash', image_results: 0}], 'tool'), imagesNote([], 'tool')]")
    assert got == ['unknown', 'at least 9', '0', 'Results that held images, whose size is not recorded: Read (2).', None]
    assert 'least(p.est_tokens, p.image_results)' in js and 'least(t.result_tokens, t.image_results)' in js


def node(source, expr):
    if not shutil.which('node'):
        pytest.skip('node not installed')
    run = subprocess.run(['node', '-e', f'{source}\nprocess.stdout.write(JSON.stringify({expr}));'], capture_output=True, encoding='utf-8', check=True, timeout=30)
    return json.loads(run.stdout)
