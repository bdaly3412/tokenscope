"""The two design helpers: contrast ratios recorded in DESIGN.md, and the single-file preview of the dashboard."""
import json
import re
import runpy
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'


@pytest.mark.docs
def test_recorded_contrast_is_computed_and_high_enough():
    m = runpy.run_path(str(SCRIPTS / 'design_tokens.py'))
    assert round(m['contrast']('#000000', '#ffffff'), 2) == 21 and round(m['contrast']('#777777', '#ffffff'), 2) == 4.48  # published WCAG values
    table = m['tokens'](m['DESIGN'].read_text(encoding='utf-8'))
    assert {'--ground', '--sheet', '--well', '--ink', '--ink-3', '--a1', '--a4', '--hot'} <= set(table)
    assert m['problems'](table) == []
    pale = dict(table, **{'--ink-3': ('#aaaaaa', *table['--ink-3'][1:])})  # too pale, and no longer the recorded ratio
    assert len(m['problems'](pale)) == 2
    assert m['problems']({k: v for k, v in table.items() if k != '--well'})


def test_preview_is_one_file_with_the_shipped_page_and_its_payloads(tmp_path):
    from tokenscope import demo, webdash
    home = tmp_path / 'demo'
    assert demo.run(type('A', (), dict(out=str(home), seed=7, days=2, anchor='now', now=None, force=False))()) in (0, None)
    m = runpy.run_path(str(SCRIPTS / 'preview_dashboard.py'))
    data = m['payloads'](home, 7, drop=['trend'])
    assert set(data) == {'sources', *webdash.ROUTES} and data['trend']['status'] == 'error' and data['models']['status'] == 'ok'
    page = m['bundle'](data, 7)
    assert '/static/' not in page and 'src=' not in page and not re.search(r'\d(vh|vmax)\b', page)
    assert json.dumps(data['models'])[1:200] in page and 'token=preview&days=7' in page


def test_preview_never_reads_the_agent_files_of_this_machine(tmp_path, monkeypatch):
    """A preview of a synthetic home must not show the real sessions beside it."""
    from tokenscope import claudecode, codex, opencode, webdash
    for name in ('CLAUDE_CONFIG_DIR', 'CODEX_HOME', 'OPENCODE_DATA_DIR'):
        monkeypatch.setenv(name, 'set to be put back')  # so that what main() sets does not outlive this test
        monkeypatch.delenv(name)
    m, seen = runpy.run_path(str(SCRIPTS / 'preview_dashboard.py')), []
    monkeypatch.setattr(webdash, 'Service', lambda home: seen.extend([claudecode.default_dir(), codex.default_dir(), opencode.default_dir()]) or 1 / 0)
    monkeypatch.setattr('sys.argv', ['preview', '--home', str(tmp_path), '--out', str(tmp_path / 'p.html')])
    with pytest.raises(ZeroDivisionError):
        m['main']()
    assert len(seen) == 3 and all(tmp_path in Path(p).parents for p in seen)
