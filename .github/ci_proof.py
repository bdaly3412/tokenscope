"""The claims behind `ci-ok`, checked by machine. Standard library only.

    python .github/ci_proof.py selftest          the checker and the workflow keep their invariants
    python .github/ci_proof.py gate RESULT...    exit 0 only if there is a result and every one is `success`
    python .github/ci_proof.py coverage DIR N    N junit reports: collected tests == tests that ran + exemptions

What a green `ci-ok` claims, and nothing more:

1. Every job in tests.yml reported `success`. A new job cannot be left out of the gate (invariant below).
2. Every test collected on a required cell ran on at least one required cell, or is listed by name in
   ci-exempt.txt. A listed test that starts running, or disappears, fails too, so the list cannot go stale.
3. Every required cell delivered its report.

It does not claim that the code is correct, that exempted tests pass, or anything about macOS (macos.yml).
"""
import itertools
import re
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
EXEMPT = HERE / 'ci-exempt.txt'
RESULTS = ('success', 'failure', 'cancelled', 'skipped')  # every value of needs.<job>.result


def gate(results):
    return bool(results) and all(r == 'success' for r in results)


def read_reports(directory):
    """(collected, ran) over all junit reports. An expected failure (xfail) counts as ran."""
    collected, ran = set(), set()
    reports = sorted(Path(directory).rglob('*.xml'))
    for report in reports:
        for case in ET.parse(report).getroot().iter('testcase'):
            name = f"{case.get('classname')}::{case.get('name')}".removeprefix('::')
            collected.add(name)
            skip = case.find('skipped')
            if skip is None or skip.get('type') == 'pytest.xfail':
                ran.add(name)
    return reports, collected, ran


def exemptions(text):
    return {line.strip() for line in text.splitlines() if line.strip() and not line.startswith('#')}


def coverage_errors(collected, ran, exempt):
    never = collected - ran
    return ([f'never ran and is not exempt: {t}' for t in sorted(never - exempt)]
            + [f'exempt but it ran, remove the line: {t}' for t in sorted(exempt & ran)]
            + [f'exempt but no such test, remove the line: {t}' for t in sorted(exempt - collected)])


def jobs(workflow):
    """Job ids of a workflow: the keys indented two spaces under `jobs:`."""
    return re.findall(r'^  ([A-Za-z0-9_-]+):\s*$', workflow.split('\njobs:\n', 1)[1], re.M)


def selftest():
    # The gate, over every result vector up to six jobs: it passes on exactly the all-success ones.
    for n in range(7):
        passed = [v for v in itertools.product(RESULTS, repeat=n) if gate(v)]
        assert passed == ([('success',) * n] if n else []), (n, passed)

    # Coverage, over every (collected, ran, exempt) on three tests: no error exactly when
    # collected is the disjoint union of ran and exempt.
    universe = ('a', 'b', 'c')
    subsets = [set(c) for n in range(4) for c in itertools.combinations(universe, n)]
    for collected, ran, exempt in itertools.product(subsets, repeat=3):
        if ran <= collected:  # a test cannot run without being collected
            holds = ran | exempt == collected and not ran & exempt
            assert (not coverage_errors(collected, ran, exempt)) == holds, (collected, ran, exempt)

    # The report reader keeps the difference between ran, skipped and xfail.
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, 'r.xml').write_text(
            '<testsuites><testsuite><testcase classname="m" name="ok"/><testcase classname="m" name="bad">'
            '<failure/></testcase><testcase classname="m" name="x"><skipped type="pytest.xfail"/></testcase>'
            '<testcase classname="" name="mod"><skipped type="pytest.skip"/></testcase></testsuite></testsuites>',
            encoding='utf-8')
        _, collected, ran = read_reports(tmp)
    assert collected == {'m::ok', 'm::bad', 'm::x', 'mod'} and ran == {'m::ok', 'm::bad', 'm::x'}

    # The workflow itself: ci-ok needs every other job, and nothing required runs on macOS.
    workflow = (HERE / 'workflows' / 'tests.yml').read_text(encoding='utf-8')
    needs = re.search(r'^  ci-ok:\n(?:    .*\n)*?    needs: \[(.*)\]', workflow, re.M)[1]
    assert sorted(x.strip() for x in needs.split(',')) == sorted(set(jobs(workflow)) - {'ci-ok'}), needs
    code = '\n'.join(line.split('#')[0] for line in workflow.splitlines())
    assert 'macos' not in code, 'a required job must not wait for a macOS runner'
    print('selftest: gate, coverage and workflow invariants hold')


def main(argv):
    command, args = argv[0], argv[1:]
    if command == 'selftest':
        selftest()
        return 0
    if command == 'gate':
        print('job results:', ' '.join(args))
        return 0 if gate(args) else 1
    if command == 'coverage':
        reports, collected, ran = read_reports(args[0])
        errors = coverage_errors(collected, ran, exemptions(EXEMPT.read_text(encoding='utf-8')))
        if len(reports) != int(args[1]):
            errors.insert(0, f'expected {args[1]} reports, found {len(reports)}')
        for error in errors:
            print(f'::error::{error}')
        print(f'{len(reports)} reports, {len(collected)} tests, {len(ran)} ran, {len(collected - ran)} did not')
        return 1 if errors else 0
    raise SystemExit(f'unknown command {command}')


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
