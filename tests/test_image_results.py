"""An image in a tool result has no recorded size: unknown, never 0 tokens (docs/measurement.md)."""
import json

import pytest
from test_agent_profiling import fixture, tool_rows
from test_claudecode import asst, result, use, write

from tokenscope import attrib, claudecode, codex, opencode, sdk, summary
from tokenscope.cli import main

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
