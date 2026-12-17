"""Claude Code and Codex plugin packages under plugins/: manifests, marketplaces, hooks, skills, repo version."""

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CLAUDE, CODEX = ROOT / 'plugins' / 'claude-code', ROOT / 'plugins' / 'codex'
VERSION = re.search(r'^version = "([^"]+)"', (ROOT / 'pyproject.toml').read_text(encoding='utf-8'), re.M)[1]
MANIFESTS = {'claude-code': CLAUDE / '.claude-plugin' / 'plugin.json', 'codex': CODEX / 'plugin.json'}
MARKETPLACES = {'claude-code': ROOT / '.claude-plugin' / 'marketplace.json',
                'codex': ROOT / '.agents' / 'plugins' / 'marketplace.json'}


def load(path):
    return json.loads(path.read_text(encoding='utf-8'))


@pytest.mark.parametrize('agent', MANIFESTS)
def test_manifest_fields_and_version(agent):
    m = load(MANIFESTS[agent])
    assert m['name'] == 'tokenscope' and m['version'] == VERSION and m['license'] == 'Apache-2.0'
    for key in ('description', 'homepage', 'repository', 'keywords', 'author'):
        assert m[key]
    assert len(((CLAUDE if agent == 'claude-code' else CODEX) / 'README.md').read_text(encoding='utf-8').split()) >= 40


@pytest.mark.parametrize('agent', MARKETPLACES)
def test_marketplace_entry_matches_plugin(agent):
    mk = load(MARKETPLACES[agent])
    assert mk['name'] == 'tokenscope' and not mk['name'].startswith(('claude', 'anthropic'))
    (entry,) = mk['plugins']
    assert entry['name'] == load(MANIFESTS[agent])['name']
    source = entry['source'] if agent == 'claude-code' else entry['source']['path']
    assert source == f'./plugins/{agent}' and '..' not in source
    assert (ROOT / source / MANIFESTS[agent].relative_to(ROOT / 'plugins' / agent)).is_file()
    if 'version' in entry:
        assert entry['version'] == VERSION


@pytest.mark.parametrize('agent', MANIFESTS)
def test_hooks_never_fail_the_agent(agent):
    hooks = load((CLAUDE if agent == 'claude-code' else CODEX) / 'hooks' / 'hooks.json')['hooks']
    assert set(hooks) == {'SessionStart', 'Stop', 'SessionEnd'}
    fallback = '|| true' if agent == 'claude-code' else "|| echo '{}'"
    for event, groups in hooks.items():
        for group in groups:
            for h in group['hooks']:
                assert h['type'] == 'command' and 0 < h['timeout'] <= 5
                cmd = h['command']
                assert cmd.startswith('command -v tokenscope >/dev/null 2>&1 && ') and cmd.endswith(fallback)
                assert f'tokenscope hook {agent} --event {event}' in cmd
                assert 'exit' not in cmd
                if agent == 'codex':
                    assert h['command_windows'].endswith('|| echo {}"')
    assert hooks['SessionEnd'][0]['hooks'][0]['timeout'] <= 3 or agent == 'claude-code'


def test_no_symlinks_or_escaping_paths_under_plugins():
    for path in (ROOT / 'plugins').rglob('*'):
        assert not path.is_symlink(), path
    assert not (ROOT / '.gitmodules').exists()
    out = subprocess.run(['git', 'ls-files', '-s', 'plugins'], cwd=ROOT, capture_output=True, text=True).stdout
    assert not [line for line in out.splitlines() if line.startswith(('120000', '160000'))]


def test_skills_have_frontmatter_and_copies_match_the_source():
    sys.path.insert(0, str(ROOT / 'scripts'))
    try:
        import sync_plugin_skills
    finally:
        sys.path.pop(0)
    assert not sync_plugin_skills.drift(), 'run: python scripts/sync_plugin_skills.py'
    names = {p.parent.name for p in sync_plugin_skills.SOURCE.glob('*/SKILL.md')}
    assert {'usage', 'context-waste', 'optimise', 'dashboard'} <= names
    for skill in sync_plugin_skills.SOURCE.glob('*/SKILL.md'):
        text = skill.read_text(encoding='utf-8')
        head = re.match(r'---\nname: ([\w-]+)\ndescription: (Use when .+)\n---\n', text)
        assert head and head[1] == skill.parent.name
        assert 'not billing' in text and 'unknown' in text and 'tokenscope-ai' in text
