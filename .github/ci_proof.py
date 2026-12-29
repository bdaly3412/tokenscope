"""The claims behind `ci-ok`, checked by machine. Standard library only.

    python .github/ci_proof.py selftest          the checker and the workflow keep their invariants
    python .github/ci_proof.py gate RESULT...    selftest, then exit 0 only if every result is `success`
    python .github/ci_proof.py versions          the version files agree
    python .github/ci_proof.py coverage DIR N    N junit reports: collected tests == tests that ran + exemptions

What a green `ci-ok` claims, and nothing more:

1. Every job in tests.yml reported `success`. A new job cannot be left out of the gate, and a failed or skipped
   step cannot look like a success (`workflow_errors`; `MUTANTS` are broken workflows it must reject).
2. Every test collected on a required cell ran on at least one required cell, or is listed by name in
   ci-exempt.txt. A listed test that starts running, or disappears, fails too, so the list cannot go stale.
3. Every required cell delivered its report.

A pull request can edit this file and the workflows, so changes under .github/ and ci/ still need a reviewer.
It does not claim that the code is correct, that exempted tests pass, or anything about macOS, which no workflow runs.
"""
import itertools
import re
import runpy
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
    """(collected, ran) over all junit reports. An expected failure (xfail) counts as ran, unless marked run=False."""
    collected, ran = set(), set()
    reports = sorted(Path(directory).rglob('*.xml'))
    for report in reports:
        for case in ET.parse(report).getroot().iter('testcase'):
            name = f"{case.get('classname')}::{case.get('name')}".removeprefix('::')
            collected.add(name)
            skip = case.find('skipped')
            if skip is None or (skip.get('type') == 'pytest.xfail' and '[NOTRUN]' not in skip.get('message', '')):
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
    """Ways this workflow could report a green `ci-ok` without every command having passed.

    An allowlist, deliberately stricter than YAML: a run is one plain command, or a `run: |` block of them under
    `shell: bash` (which stops at the first failure). Whatever it cannot read is an error, never ignored."""
    lines = [line.rstrip() for line in text.split('\njobs:\n', 1)[1].splitlines() if not re.match(r'\s*(#|$)', line)]
    blocks, errors = {}, []
    for line in lines:
        header = re.fullmatch(r'  ([A-Za-z0-9_-]+):', line)
        if header:
            block = blocks.setdefault(header[1], [])
        elif not blocks or not line.startswith('    '):
            errors.append(f'cannot read this line under jobs: {line!r}')
        else:
            block.append(line)
    gate_job = blocks.pop('ci-ok', [])
    # Without always(), a failed job leaves ci-ok skipped, and GitHub accepts a skipped required check.
    if '    if: always()' not in gate_job:
        errors.append('ci-ok must run with `if: always()`')
    if f"    needs: [{', '.join(blocks)}]" not in gate_job:
        errors.append(f"ci-ok must need every other job, in order: [{', '.join(blocks)}]")
    if gate_job[-6:] != GATE_STEP:
        errors.append('ci-ok must end by passing every result to the gate')
    for before, line in zip(['', *lines], lines):
        if re.search(r'\brun["\']?\s*:\s*([|>]|$)', line):
            # PowerShell, the default on Windows, goes on after a failed command that is not the last one.
            if (before, line) != ('        shell: bash', '        run: |'):
                errors.append(f'a multi-line run must be `run: |` right after `shell: bash`: {line!r}')
        elif found := re.search(r'[;&|]|\bset \+|\bexit\b|\btrap\b|continue-on-error', line):
            errors.append(f'{found[0]!r} could hide a failure: {line!r}')
        # `set -e` ignores a negated command, and a command substituted into another command's arguments.
        if re.match(r'\s*!', line) or re.search(r'`|[<>]\(', line) or ('$(' in line and not re.fullmatch(r'\s*\w+=\$\([^()]*\)', line)):
            errors.append(f'its failure would be ignored: {line!r}')
        if 'PYTEST_ADDOPTS' in line:
            errors.append(f'pytest options can deselect tests: {line!r}')
        if re.search(r'\buses["\']?\s*:\s*["\']?\.', line):
            errors.append(f'steps in a local action are not checked here: {line!r}')
        if re.search(r'\bshell["\']?\s*:', line) and line != '        shell: bash':
            errors.append(f'only `shell: bash` is allowed: {line!r}')
        if re.search(r'\bif["\']?\s*:', line) and line != '    if: always()':
            errors.append(f'a skipped step does not fail its job: {line!r}')
        if 'macos' in line:
            errors.append(f'a required job must not wait for a macOS runner: {line!r}')
    for name, command in REQUIRED:
        if not any(line.strip().removeprefix('- ').removeprefix('run: ') == command for line in blocks.get(name, [])):
            errors.append(f'{name} must run `{command}`')
    return errors


GATE_STEP = [
    '        env:',
    "          RESULTS: ${{ join(needs.*.result, ' ') }}",
    '        shell: bash',
    '        run: |',
    '          read -ra results <<< "$RESULTS"',
    '          python3 .github/ci_proof.py gate "${results[@]}"',
]
REQUIRED = (
    ('lint', 'python .github/ci_proof.py versions'),
    # Whole commands: a `-k` or `-m` here would leave tests out without a trace in the reports.
    ('pytest', 'python -m pytest -q -p no:cacheprovider -rs --junitxml=report-${{ matrix.os }}-${{ matrix.python }}.xml'),
    ('coverage', 'python .github/ci_proof.py coverage reports 7'),
    ('package', 'python scripts/check_dist.py dist/*.whl'),
    ('package', 'python scripts/check_dist.py dist/*.tar.gz'),
)

# (text in tests.yml, replacement): each one could hide a failure, so workflow_errors must reject it.
RUFF, WHEEL = 'run: ruff check --output-format=github .', 'python scripts/check_dist.py dist/*.whl'
COVERAGE = '      - run: python .github/ci_proof.py coverage reports 7\n'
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
    ('        shell: bash\n', '        shell: bash {0}\n'),
    ('windows-latest', 'macos-latest'),
    ('--junitxml=', '| tee log --junitxml='),
    ('.xml\n        timeout', '.xml; python scripts/summary.py\n        timeout'),
    (RUFF, 'shell: sh {0}\n        ' + RUFF),
    (RUFF, 'run: >-\n          ruff check .\n          | tee ruff.log'),
    (RUFF, 'run:\n          ruff check .\n          | tee ruff.log'),
    (WHEEL, WHEEL + ' && echo "wheel ok"'),
    (WHEEL, 'echo "wheel #1"; ' + WHEEL + ' || true'),
    (WHEEL, 'exit 0\n          ' + WHEEL),
    (WHEEL, WHEEL + ' &'),
    (WHEEL, '! ' + WHEEL),
    (WHEEL, WHEEL + '\n          echo "checked `python scripts/summary.py`"'),
    (WHEEL, WHEEL + '\n          cat <(python scripts/summary.py)'),
    ('  pytest:\n', '  pytest:\n    env:\n      PYTEST_ADDOPTS: -k core\n'),
    (WHEEL, WHEEL + '\n          echo "checked $(python scripts/summary.py)"'),
    (RUFF, 'uses: ./.github/actions/lint'),
    ('${{ matrix.python }}.xml\n        timeout', '${{ matrix.python }}.xml -m "not slow"\n        timeout'),
    (COVERAGE, ''),
    ('  package:\n', '  extra:\n    steps:\n    - run: make | tee log\n  package:\n'),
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
            '<testcase classname="m" name="n"><skipped type="pytest.xfail" message="[NOTRUN] hangs"/></testcase>'
            '<testcase classname="" name="mod"><skipped type="pytest.skip"/></testcase></testsuite></testsuites>',
            encoding='utf-8')
        _, collected, ran = read_reports(tmp)
    assert collected == {'m::ok', 'm::bad', 'm::x', 'm::n', 'mod'} and ran == {'m::ok', 'm::bad', 'm::x'}

    # Tests left out by pytest's own configuration would be missing from the reports too.
    for name in ('pyproject.toml', 'pytest.toml', '.pytest.toml', 'pytest.ini', '.pytest.ini', 'tox.ini', 'setup.cfg'):
        config = HERE.parent / name
        assert not config.exists() or 'addopts' not in config.read_text(encoding='utf-8'), f'{name}: addopts can deselect tests'
    # Dependabot may change files under .github/ only for github-actions; for others GitHub refuses the pull request.
    assert '/.github' not in (HERE / 'dependabot.yml').read_text(encoding='utf-8'), 'Dependabot cannot update files there'

    # The workflow itself, and every broken version of it.
    workflow = (HERE / 'workflows' / 'tests.yml').read_text(encoding='utf-8')
    assert 'PYTEST_ADDOPTS' not in workflow, 'pytest options can deselect tests'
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
    if command == 'versions':
        versions = runpy.run_path(str(HERE.parent / 'scripts' / 'release_check.py'))['versions']()
        print(versions)
        return 0 if len(set(versions.values())) == 1 else 1
    if command == 'gate':
        selftest()  # here too, so removing the lint step cannot switch the checks off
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
