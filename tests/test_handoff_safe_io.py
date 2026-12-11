import datetime
import os
import stat

import pytest

from tokenscope import handoff

SHA = 'b' * 40


def _repo(tmp_path, head):
    (tmp_path / '.git').mkdir()
    (tmp_path / '.git' / 'HEAD').write_text(head)
    return tmp_path


def _link(src, dst, **kw):
    try:
        os.symlink(src, dst, **kw)
    except (OSError, NotImplementedError):
        pytest.skip('symlinks not creatable')


def test_fifo_head_unreadable(tmp_path, monkeypatch):
    root = _repo(tmp_path, 'ref: refs/heads/m')
    with monkeypatch.context() as m:  # undo before teardown: pytest's own fixtures call os.fstat on 3.14
        m.setattr(handoff.os, 'fstat', lambda fd: type('S', (), {'st_mode': stat.S_IFIFO})())
        head = handoff._read(root / '.git' / 'HEAD'), handoff._head(root)
    assert head == ('', None)


@pytest.mark.skipif(not hasattr(os, 'mkfifo'), reason='no mkfifo')
def test_real_fifo_does_not_block(tmp_path):
    os.mkfifo(tmp_path / 'F')
    assert handoff._read(tmp_path / 'F') == ''


def test_symlinked_head_and_ref(tmp_path):
    root = _repo(tmp_path, '')
    (tmp_path / 'real').write_text(SHA)
    (root / '.git' / 'HEAD').unlink()
    _link(tmp_path / 'real', root / '.git' / 'HEAD')
    assert handoff._head(root) is None
    (root / '.git' / 'HEAD').unlink()
    (root / '.git' / 'HEAD').write_text('ref: refs/heads/m')
    (root / '.git' / 'refs' / 'heads').mkdir(parents=True)
    _link(tmp_path / 'real', root / '.git' / 'refs' / 'heads' / 'm')
    assert handoff._head(root) == 'm @ ?'


def test_oversize_unreadable(tmp_path):
    f = tmp_path / 'x'
    f.write_text('a' * 5000)
    assert handoff._read(f) == ''
    assert handoff._read(f, 1 << 20) == 'a' * 5000


@pytest.mark.parametrize('ref', ['refs/..\\..\\x', '../x', 'refs/../x', 'refs/a b', '/etc/x'])
def test_bad_ref_names(tmp_path, ref):
    root = _repo(tmp_path, f'ref: {ref}')
    assert handoff._resolve(root / '.git', ref) is None
    assert handoff._head(root).endswith('@ ?')


def test_sanitised_output(tmp_path):
    root = _repo(tmp_path, 'ref: refs/heads/ok\nINJECT: x')
    assert '\n' not in handoff._head(root)
    (root / '.git' / 'HEAD').write_text('ref: refs/heads/a\x00b')
    assert '\x00' not in handoff._head(root)
    assert len(handoff._clean('a' * 500)) == 120
    try:
        (tmp_path / 'bad\nname.txt').write_text('x')
    except OSError:
        pytest.skip('newline filenames unsupported')
    out = handoff.write_auto(tmp_path).read_text()
    assert 'bad?name.txt' in out and '\nname.txt' not in out


def test_write_refuses_symlinked_dir_and_target(tmp_path):
    now = datetime.datetime(2026, 1, 1, 1, 1, 1)
    d = tmp_path / 'elsewhere'
    d.mkdir()
    root = tmp_path / 'r'
    root.mkdir()
    _link(d, root / handoff.DIR, target_is_directory=True)
    assert handoff.write_auto(root, now) is None
    assert not list(d.iterdir())
    (root / handoff.DIR).unlink()
    (root / handoff.DIR).mkdir()
    victim = tmp_path / 'victim'
    _link(victim, root / handoff.DIR / 'auto-20260101-010101.md')
    assert handoff.write_auto(root, now) is None
    assert not victim.exists()
    assert not [p for p in (root / handoff.DIR).iterdir() if p.suffix == '.tmp']


def test_tmp_unlinked_on_failure(tmp_path, monkeypatch):
    def boom(a, b):
        raise OSError('x')
    monkeypatch.setattr(handoff.os, 'replace', boom)
    assert handoff.write_auto(tmp_path) is None
    assert list((tmp_path / handoff.DIR).iterdir()) == []


def test_exclude_symlink_refused_and_single_line(tmp_path):
    root = _repo(tmp_path, SHA)
    (root / '.git' / 'info').mkdir()
    ex = root / '.git' / 'info' / 'exclude'
    victim = tmp_path / 'v'
    victim.write_text('keep')
    _link(victim, ex)
    handoff._exclude(root)
    assert victim.read_text() == 'keep'
    ex.unlink()
    ex.write_text('x')
    handoff._exclude(root)
    handoff._exclude(root)
    assert ex.read_text() == 'x\n' + handoff.DIR + '\n'


def test_recent_scan_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(handoff, 'MAX_SCAN', 3)
    for i in range(10):
        (tmp_path / f'f{i}').write_text('x')
    assert len(handoff._recent(tmp_path)) == 3
