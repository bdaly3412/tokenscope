"""A page load reads each transcript once, computes one answer at a time with the light ones first, drops what nobody
waits for, and gives the same answers as one route asked alone (#252). No timing."""
import json
import os
import threading
import time
from unittest import mock

import pytest

from tokenscope import claudecode, cli, fanout, sources, webdash


def write(path, sid, calls):
    now = time.time() - 4000
    lines = []
    for i in range(calls):
        at = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now + i))
        base = dict(sessionId=sid, cwd=f'/w/{sid}', timestamp=at)
        lines += [dict(base, type='assistant', requestId=f'{sid}r{i}', message=dict(
                      id=f'{sid}m{i}', model='claude-x', content=[dict(type='tool_use', id=f't{i}', name='Read', input={'file_path': '/w/a.py'})],
                      usage=dict(input_tokens=5, cache_read_input_tokens=1000, cache_creation_input_tokens=10, output_tokens=5))),
                  dict(base, type='user', message=dict(content=[dict(type='tool_result', tool_use_id=f't{i}', content='a_b ' * 30_000)]))]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf-8') as fh:
        fh.writelines(json.dumps(x) + '\n' for x in lines)
    os.utime(path, (now + 1000, now + 1000))


@pytest.fixture
def home(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(tmp_path / 'claude'))
    for sid in ('one', 'two', 'three'):
        write(tmp_path / 'claude' / 'projects' / 'p' / f'{sid}.jsonl', sid, 3)
    assert cli.main(['ingest', 'claude-code', '--home', str(tmp_path / 'home')]) == 0
    capsys.readouterr()
    return tmp_path / 'home'


def together(service, routes):
    out = {}
    threads = [threading.Thread(target=lambda r=r: out.__setitem__(r, service.handle(r, {}))) for r in routes]
    [t.start() for t in threads]
    [t.join() for t in threads]
    return out


def test_routes_asked_at_once_read_each_file_once_and_answer_as_alone(home, monkeypatch):
    now = time.time()
    routes = [r for r in webdash.ROUTES if r not in ('composition', 'context')]
    alone = {}
    for route in routes:  # no shared scan and nothing kept, as a command would compute it
        service = webdash.Service(home, lambda: now, ingest=False)
        monkeypatch.setattr(sources, 'SCAN_TTL', 0)
        alone[route] = service.handle(route, {})
        service.close()
    reads, real = [], claudecode._file_results
    monkeypatch.setattr(claudecode, '_file_results', lambda path, *a: reads.append(path.stem) or real(path, *a))
    service = webdash.Service(home, lambda: now, ingest=False)
    try:
        got = together(service, routes)
    finally:
        service.close()
    assert got == alone and alone['waste'][1]['findings']
    assert sorted(reads) == ['one', 'three', 'two']


def test_a_kept_file_is_read_again_when_it_changes_and_every_window_is_cut_alike(home, monkeypatch):
    root = claudecode.default_dir(None)
    middle = sorted({r['ts'] for r in claudecode.load_tool_results(root)})[1]  # from the files: they hold whole seconds, the clock does not
    plain = {since: claudecode.load_tool_results(root, since) for since in (None, middle)}
    monkeypatch.setattr(sources, 'SCAN_TTL', 30)
    sources.scan_cache_clear()
    for since, rows in plain.items():
        got = claudecode.load_tool_results(root, since)
        assert got == rows
        got[0]['tool'] = 'changed by a caller'
        assert claudecode.load_tool_results(root, since) == rows
    assert len(plain[None]) > len(next(r for s, r in plain.items() if s)) > 0
    write(root / 'p' / 'one.jsonl', 'one', 1)
    assert len(claudecode.load_tool_results(root)) == len(plain[None]) + 1
    sources.scan_cache_clear()
    assert sources._files.stats()['entries'] == 0


def test_light_answers_go_first_and_one_at_a_time():
    turns, order, running = fanout.Turns(), [], []

    def ask(name, heavy):
        with turns.turn(heavy=heavy):
            running.append(name)
            assert len(running) == 1
            time.sleep(0.02)
            order.append(running.pop())

    with turns.turn(heavy=False):
        threads = [threading.Thread(target=ask, args=a) for a in (('heavy', True), ('light', False), ('other', False))]
        for t in threads:
            t.start()
            time.sleep(0.05)
    [t.join() for t in threads]
    assert order[-1] == 'heavy' and len(order) == 3


def test_what_nobody_waits_for_is_not_computed_and_others_still_get_it(home):
    built = []
    service = webdash.Service(home, ingest=False)
    real = webdash.ROUTES['waste']
    try:
        with mock.patch.dict(webdash.ROUTES, waste=(7, lambda *a: built.append(1) or real[1](*a), True)):
            with pytest.raises(fanout.Gone):
                service.handle('waste', {}, gone=lambda: True)
            assert built == []
            assert service.handle('waste', {})[1]['status'] == 'ok' and built == [1]
    finally:
        service.close()


def test_reader_processes_follow_the_cpus_of_the_process(monkeypatch):
    monkeypatch.setattr(os, 'cpu_count', lambda: 64)
    monkeypatch.setattr(os, 'process_cpu_count', lambda: 2, raising=False)
    assert fanout.cpus() == 2
    monkeypatch.delattr(os, 'process_cpu_count')
    monkeypatch.setattr(os, 'sched_getaffinity', lambda pid: {0, 1, 2}, raising=False)
    assert fanout.cpus() == 3


def test_the_folder_of_a_session_is_read_once_from_the_first_request_on(home, monkeypatch):
    root, reads, real = claudecode.default_dir(None), [], claudecode._cwd
    monkeypatch.setattr(claudecode, '_cwd', lambda path: reads.append(path.stem) or real(path))
    monkeypatch.setattr(sources, 'SCAN_TTL', 30)
    sources.scan_cache_clear()
    first = claudecode.session_meta(root, {'one', 'two', 'three'})
    assert claudecode.session_meta(root, {'one', 'two', 'three'}) == first and first['one']['cwd'] == '/w/one'
    assert sorted(reads) == ['one', 'three', 'two']


def test_an_answer_whose_files_are_all_read_does_not_wait_for_the_files_of_another(home, monkeypatch):
    root = claudecode.default_dir(None)
    monkeypatch.setattr(sources, 'SCAN_TTL', 30)
    sources.scan_cache_clear()
    rows, got, taken, done = claudecode.load_tool_results(root), [], threading.Event(), threading.Event()

    def reader():  # another range is being read, by a request that has no turn yet
        with fanout.ONE:
            taken.set()
            done.wait(30)

    threads = [threading.Thread(target=reader), threading.Thread(target=lambda: got.append(claudecode.load_tool_results(root)))]
    threads[0].start()
    taken.wait(30)
    threads[1].start()
    threads[1].join(5)
    waited = threads[1].is_alive()
    done.set()
    [t.join() for t in threads]
    assert got == [rows] and not waited


def test_an_answer_begun_before_an_update_is_not_served_after_it(home, tmp_path, monkeypatch):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path / 'home'))
    service, real = webdash.Service(home, ingest=True), webdash.ROUTES['models'][1]
    read, go_on, old = threading.Event(), threading.Event(), []

    def slow(*a):
        out = real(*a)
        read.set()
        go_on.wait(30)
        return out

    try:
        with mock.patch.dict(webdash.ROUTES, models=(7, slow, True)):
            thread = threading.Thread(target=lambda: old.append(service.handle('models', {})[1]['calls']))
            thread.start()
            read.wait(30)
            write(tmp_path / 'claude' / 'projects' / 'p' / 'four.jsonl', 'four', 2)
            states = [u['state'] for u in service.update(force=True)['updates']]
            go_on.set()
            thread.join()
        assert states == ['updated'] and old == [9]
        assert service.handle('models', {})[1]['calls'] == 11
    finally:
        go_on.set()
        service.close()
