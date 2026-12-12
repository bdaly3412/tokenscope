"""scripts/release_check.py: the release workflow's gate on tag, versions and changelog."""
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('release_check', ROOT / 'scripts' / 'release_check.py')
release_check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release_check)

CHANGELOG = """# Changelog

## [Unreleased]

### Added
- not yet

## [1.2.0] - 2026-12-12

### Added
- The thing.

## [1.1.0] - 2026-12-01

- Older.

[Unreleased]: https://example.invalid/compare/v1.2.0...HEAD
[1.2.0]: https://example.invalid/releases/tag/v1.2.0
"""


@pytest.fixture
def repo(tmp_path):
    (tmp_path / 'dashboard').mkdir()
    (tmp_path / 'pyproject.toml').write_text('[project]\nname = "x"\nversion = "1.2.0"\n', encoding='utf-8')
    (tmp_path / 'plugin.yaml').write_text('name: x\nversion: "1.2.0"\n', encoding='utf-8')
    (tmp_path / 'dashboard' / 'manifest.json').write_text(json.dumps({'version': '1.2.0'}), encoding='utf-8')
    (tmp_path / 'CHANGELOG.md').write_text(CHANGELOG, encoding='utf-8')
    return tmp_path


def test_matching_tag_passes_and_notes_are_only_that_section(repo):
    assert release_check.check('v1.2.0', repo) == ('1.2.0', [])
    assert release_check.notes('1.2.0', repo) == '### Added\n- The thing.'
    assert release_check.notes('1.1.0', repo) == '- Older.'  # the link block is not part of the last section


@pytest.mark.parametrize('tag', ['1.2.0', 'v1.2', 'v1.2.0.1', 'v1.2.0-dev', 'refs/tags/v1.2.0'])
def test_malformed_tags_are_refused(repo, tag):
    version, problems = release_check.check(tag, repo)
    assert version is None and problems


def test_each_disagreeing_version_is_named(repo):
    (repo / 'plugin.yaml').write_text('name: x\nversion: "1.1.9"\n', encoding='utf-8')
    _, problems = release_check.check('v1.2.0', repo)
    assert problems == ["plugin.yaml says '1.1.9', the tag says '1.2.0'"]


def test_missing_or_empty_changelog_section_fails(repo):
    for name in ('pyproject.toml', 'plugin.yaml'):
        path = repo / name
        path.write_text(path.read_text(encoding='utf-8').replace('1.2.0', '1.3.0'), encoding='utf-8')
    (repo / 'dashboard' / 'manifest.json').write_text(json.dumps({'version': '1.3.0'}), encoding='utf-8')
    _, problems = release_check.check('v1.3.0', repo)
    assert problems == ['CHANGELOG.md has no non-empty "## [1.3.0]" section']
    (repo / 'CHANGELOG.md').write_text(CHANGELOG.replace('## [1.2.0]', '## [1.3.0] - x\n\n## [1.2.0]'), encoding='utf-8')
    assert release_check.check('v1.3.0', repo)[1] == ['CHANGELOG.md has no non-empty "## [1.3.0]" section']


def test_crlf_changelog_and_prerelease_tag(repo):
    for name in ('pyproject.toml', 'plugin.yaml'):
        path = repo / name
        path.write_text(path.read_text(encoding='utf-8').replace('1.2.0', '1.3.0-rc.1'), encoding='utf-8')
    (repo / 'dashboard' / 'manifest.json').write_text(json.dumps({'version': '1.3.0-rc.1'}), encoding='utf-8')
    text = CHANGELOG.replace('## [1.2.0]', '## [1.3.0-rc.1] - 2026-12-13\n\n- Candidate.\n\n## [1.2.0]')
    (repo / 'CHANGELOG.md').write_bytes(text.replace('\n', '\r\n').encode())
    assert release_check.check('v1.3.0-rc.1', repo) == ('1.3.0-rc.1', [])
    assert release_check.notes('1.3.0-rc.1', repo) == '- Candidate.'


def test_this_repository_is_consistent_with_itself():
    """plugin.yaml, pyproject.toml and the dashboard manifest carry one version."""
    found = set(release_check.versions().values())
    assert len(found) == 1, found


def test_single_quoted_plugin_version(repo):
    (repo / 'plugin.yaml').write_text("name: x\nversion: '1.2.0'\n", encoding='utf-8')
    assert release_check.check('v1.2.0', repo) == ('1.2.0', [])


def test_reference_link_inside_a_section_is_kept(repo):
    text = CHANGELOG.replace('- The thing.', '- The thing, see [the docs][docs].\n\n[docs]: https://example.invalid/docs\n\n- More.')
    (repo / 'CHANGELOG.md').write_text(text, encoding='utf-8')
    assert release_check.notes('1.2.0', repo).endswith('[docs]: https://example.invalid/docs\n\n- More.')
    assert release_check.notes('1.1.0', repo) == '- Older.'


def test_trailing_blank_line_after_link_references(repo):
    (repo / 'CHANGELOG.md').write_text(CHANGELOG + '\n\n', encoding='utf-8')
    assert release_check.notes('1.1.0', repo) == '- Older.'


def test_root_flag(repo, capsys):
    assert release_check.main(['v1.2.0', '--root', str(repo)]) == 0
    assert capsys.readouterr().out.strip() == '1.2.0'


def test_cli_writes_notes(repo, tmp_path, capsys):
    out = tmp_path / 'notes.md'
    assert release_check.main(['v1.2.0', '--notes', str(out)], root=repo) == 0
    assert out.read_text(encoding='utf-8') == '### Added\n- The thing.\n'
    assert capsys.readouterr().out.strip() == '1.2.0'
    assert release_check.main(['v9.9.9'], root=repo) == 1
    assert 'the tag says' in capsys.readouterr().err
