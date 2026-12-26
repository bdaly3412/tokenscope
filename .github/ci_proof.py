"""The claims behind `ci-ok`, checked by machine. Standard library only.

    python .github/ci_proof.py selftest          the checker and the workflow keep their invariants
    python .github/ci_proof.py gate RESULT...    exit 0 only if there is a result and every one is `success`
    python .github/ci_proof.py coverage DIR N    N junit reports: collected tests == tests that ran + exemptions

What a green `ci-ok` claims, and nothing more:

1. Every job in tests.yml reported `success`. A new job cannot be left out of the gate, and a failed or skipped
   step cannot look like a success (`workflow_errors`; `MUTANTS` are broken workflows it must reject).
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


def workflow_errors(text):
    """Ways this workflow could report a green `ci-ok` without every job having passed.

    Deliberately stricter than YAML: a line it cannot read is an error, never ignored."""
    code = re.sub(r'(^|\s)#.*', '', text, flags=re.M)  # a `#` inside a string only makes the check stricter
    body = code.split('\njobs:', 1)[1]
    blocks, errors = {}, []
    for line in body.splitlines():
        header = re.fullmatch(r'  ([A-Za-z0-9_-]+):\s*', line)
        if header:
            block = blocks.setdefault(header[1], [])
        elif re.match(r' {0,3}\S', line):
            errors.append(f'cannot read this line under jobs: {line!r}')
        elif blocks:
            block.append(line.rstrip())
    gate_job = blocks.pop('ci-ok', [])
    # Without always(), a failed job leaves ci-ok skipped, and GitHub accepts a skipped required check.
    if '    if: always()' not in gate_job:
        errors.append('ci-ok must run with `if: always()`')
    if f"    needs: [{', '.join(blocks)}]" not in gate_job:
        errors.append(f"ci-ok must need every other job, in order: [{', '.join(blocks)}]")
    if '          RESULTS: ${{ join(needs.*.result, \' \') }}' not in gate_job \
            or gate_job[-1:] != ['          python3 .github/ci_proof.py gate "${results[@]}"']:
        errors.append('ci-ok must end by passing every result to the gate')
    if len(re.findall(r'\bif["\']?\s*:', body)) != 1:
        errors.append('only ci-ok may have an `if:`: a skipped step does not fail its job')
    for word in ('continue-on-error', '||', 'set +e', 'macos'):  # macos: a required job must not wait for a runner
        if word in body:
            errors.append(f'not allowed in the required workflow: {word}')
    for name, block in blocks.items():
        for step in re.split(r'^      - ', '\n'.join(block), flags=re.M)[1:]:
            # PowerShell, the default on Windows, goes on after a failed command that is not the last one, and the
            # default Linux shell ignores a failure before a pipe. `shell: bash` does neither.
            if re.search(r'\brun:.*\|', step) and '\n        shell: bash\n' not in step:
                errors.append(f'{name}: a multi-line or piped run needs `shell: bash`')
    return errors


# (text in tests.yml, replacement): each one could hide a failure, so workflow_errors must reject it.
MUTANTS = (
    ('    if: always()\n', ''),
    ('    if: always()\n', '    if: success()\n'),
    ('  lint:\n', '  lint:\n    continue-on-error: true\n'),
    ('  package:\n', '  extra:  # new\n    runs-on: ubuntu-latest\n  package:\n'),
    ('  package:\n', '  "extra":\n    runs-on: ubuntu-latest\n  package:\n'),
    ('  package:\n', '  extra: {runs-on: ubuntu-latest}\n  package:\n'),
    (', package]', ']'),
    ('needs.*.result', 'needs.lint.result'),
    ('gate "${results[@]}"', 'gate success'),
    ('gate "${results[@]}"', 'gate "${results[@]}" || true'),
    ('      - run: python -m pytest', '      - if: false\n        run: python -m pytest'),
    ('        shell: bash\n', ''),
    ('--junitxml=', '| tee log --junitxml='),
    ('windows-latest', 'macos-latest'),
)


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

    # The workflow itself, and every broken version of it.
    workflow = (HERE / 'workflows' / 'tests.yml').read_text(encoding='utf-8')
    assert not workflow_errors(workflow), workflow_errors(workflow)
    others = [p.name for p in (HERE / 'workflows').glob('*.y*ml') if p.name != 'tests.yml'
              and re.search(r'^\s*(name:\s*)?["\']?ci-ok\b', p.read_text(encoding='utf-8'), re.M)]
    assert not others, f'only tests.yml may report a check called ci-ok: {others}'
    for old, new in MUTANTS:
        assert old in workflow, f'mutant no longer applies: {old!r}'
        assert workflow_errors(workflow.replace(old, new, 1)), f'accepted a broken workflow: {old!r} -> {new!r}'
    print(f'selftest: gate, coverage and workflow invariants hold; {len(MUTANTS)} broken workflows rejected')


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
