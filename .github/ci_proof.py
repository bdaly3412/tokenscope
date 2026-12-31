"""What CI runs for a change, and what a green `ci-ok` proves. docs/ci.md explains the design.

    python .github/ci_proof.py plan         what this change needs, as JSON (and as the step output `plan`)
    python .github/ci_proof.py gate DIR     exit 0 only if everything the plan needs ran and passed; DIR holds the test reports
    python .github/ci_proof.py cells        every supported cell, for release.yml
    python .github/ci_proof.py versions     the version files agree
    python .github/ci_proof.py selftest     the rules below and the workflows keep their invariants (needs PyYAML)

What a green `ci-ok` claims, and nothing more:

1. The plan was computed from the commit under test by `check` and again by the gate, with the same answer. Only a pull
   request to main can get less than the full plan, and only if every file it changes is of a kind listed here.
2. Every job ended exactly as the plan expects. A job that was skipped, cancelled or missing although the plan needs it
   fails the gate; so does a job the gate does not know.
3. Every planned test cell delivered its report, and every test collected on a planned cell ran on at least one of them or
   is listed by name in ci-exempt.txt. A test that one shard left to another must have run or been skipped there for its own reason.
4. For a docs-only change, only the tests marked `docs` ran. tests/conftest.py fails any other test that opens a
   documentation file, so a test cannot start to depend on one unnoticed.

A pull request can edit this file and the workflows, so changes under .github/ and ci/ still need a reviewer. So do changes
under tests/: a test runs in the process that writes the report, so hostile test code can write what it likes.
It does not claim that the code is correct, that exempted tests pass, that a `code` pull request passes on the cells only
the full plan has (they run on main after the merge), or anything about macOS, which no workflow runs.
"""
import itertools
import json
import os
import re
import runpy
import shlex
import subprocess
import sys
import tempfile
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
EXEMPT = HERE / 'ci-exempt.txt'

# --- the plan: which cells a change needs -----------------------------------------------------------------------------
# To change which Pythons or systems are tested, edit these lists; the workflows take their matrices from here.

LINUX, WINDOWS = 'ubuntu-latest', 'windows-latest'


def cell(system, python, shard='1of1'):
    return {'name': f'{system}-{python}-{shard}', 'os': system, 'python': python, 'shard': shard}


# Windows is split everywhere: its runners take 7 to 20 minutes for the same tests, and the job may take 20.
FULL = {'tests': [cell(LINUX, v) for v in ('3.11', '3.12', '3.13', '3.14')]
                 + [cell(WINDOWS, v, shard) for v in ('3.11', '3.13', '3.14') for shard in ('1of2', '2of2')],
        'package': [cell(s, v) for s in (LINUX, WINDOWS) for v in ('3.11', '3.14')]}
# Every test on both systems, on the oldest and the newest Python (one test needs 3.14).
CODE = {'tests': [cell(LINUX, '3.11'), cell(WINDOWS, '3.14', '1of2'), cell(WINDOWS, '3.14', '2of2')],
        'package': [cell(LINUX, '3.14')]}
DOCS = {'tests': [], 'package': []}
TIERS = {'docs': DOCS, 'code': CODE, 'full': FULL}  # smallest first

DOC_FILE = re.compile(r'(docs/.+|[^/]+)\.md|docs/img/.+\.(png|svg)')  # opened by no code, and only by tests marked `docs`
# Names every system can check out: a docs-only change never meets Windows before it is on main.
PORTABLE = re.compile(r'(?=.{1,120}$)(?!(.*/)?(con|prn|aux|nul|com\d|lpt\d)[./])([a-z0-9_-][a-z0-9_.-]*(?<!\.)(/|$))+', re.I | re.A)
CODE_FILE = re.compile(r'(tokenscope|dashboard|desktop|plugins|schemas|benchmarks|scripts|tests)/.+|__init__\.py')
# Inside those folders, but they decide what is tested, installed or released.
FULL_FILE = re.compile(r'(.*/)?(conftest\.py|\.git[^/]*)|tests/requirements[^/]*|scripts/(check_dist|release_check)\.py')


def is_doc(path):
    return bool(DOC_FILE.fullmatch(path))


def tier_of(status, old_mode, new_mode, path):
    """`status` as in git: A added, M modified, D deleted, T type changed. A rename arrives as D and A."""
    if FULL_FILE.fullmatch(path):
        return 'full'
    # Deleting or moving a document can break what refers to it, and a link or an executable is not a document.
    if is_doc(path) and PORTABLE.fullmatch(path) and status in 'AM' and new_mode == '100644' and old_mode in ('100644', '000000'):
        return 'docs'
    return 'code' if CODE_FILE.fullmatch(path) else 'full'


def git(*args, cwd):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True).stdout


def changed(root):
    """[(status, old mode, new mode, path)] between the base branch and the merge commit GitHub made for a pull request."""
    parents = git('rev-list', '--parents', '-n', '1', 'HEAD', cwd=root).split()[1:]
    if len(parents) != 2:
        raise ValueError(f'HEAD has {len(parents)} parents, not the two of a pull request merge')
    fields = git('diff-tree', '-r', '-z', '--no-renames', 'HEAD^1', 'HEAD', cwd=root).decode('utf-8', 'surrogateescape').split('\0')[:-1]
    changes = []
    for meta, path in zip(fields[::2], fields[1::2], strict=True):
        old_mode, new_mode, _, _, status = meta.removeprefix(':').split(' ')
        changes.append((status, old_mode, new_mode, path))
    return changes


def plan(event, base, root=HERE.parent):
    """Only a pull request to main may get less than everything, and only if every change is of a known kind. The check stays
    with the commit when a pull request is pointed at another base, and then the change is a different one."""
    tier, why = 'full', f'event {event!r}, base {base!r}'
    if (event, base) == ('pull_request', 'main'):
        try:
            tiers = [(tier_of(*change), change[3]) for change in changed(root)]
            tier = max((t for t, _ in tiers), key=list(TIERS).index)  # nothing changed: ValueError, like a failed diff
            why = f'{len(tiers)} changed files, decided by {next(path for t, path in tiers if t == tier)!r}'
        except (OSError, subprocess.CalledProcessError, ValueError) as error:
            tier, why = 'full', f'the change could not be read ({error})'
    return {'tier': tier, 'why': why, **TIERS[tier]}


# --- the gate: did what was planned happen? ---------------------------------------------------------------------------

OTHER_SHARD = 'runs in another shard'  # the reason tests/conftest.py skips with


def read_reports(directory):
    """{cell name: {test: state}} and {(test, cell name): seconds}; a state is 'ran', 'skipped' or 'other shard'.
    An expected failure (xfail) counts as ran, unless marked run=False."""
    cells, seconds = {}, {}
    for report in sorted(Path(directory).rglob('*.xml')):
        if report.stem in cells:
            raise SystemExit(f'::error::two reports from {report.stem}')
        states = cells[report.stem] = {}
        for case in ET.parse(report).getroot().iter('testcase'):
            name = f"{case.get('classname')}::{case.get('name')}".removeprefix('::')
            skip = case.find('skipped')
            message = '' if skip is None else skip.get('message', '')
            if skip is None or (skip.get('type') == 'pytest.xfail' and '[NOTRUN]' not in message):
                states[name] = 'ran'
                seconds[name, report.stem] = float(case.get('time') or 0)
            else:
                states.setdefault(name, 'other shard' if message == OTHER_SHARD else 'skipped')
    return cells, seconds


def exemptions(text):
    """(tests that run nowhere, tests that need a cell only the full plan has: the lines `full-only: <test>`)."""
    lines = {line.strip() for line in text.splitlines() if line.strip() and not line.startswith('#')}
    full_only = {line for line in lines if line.startswith('full-only: ')}
    return lines - full_only, {line.removeprefix('full-only: ') for line in full_only}


def coverage_errors(collected, ran, exempt, full_only=frozenset(), full=True):
    """`full_only` excuses a test from a smaller plan. The full plan must run it, and is where a stale line shows."""
    never = collected - ran
    return ([f'never ran and is not exempt: {t}' for t in sorted(never - exempt - (set() if full else full_only))]
            + [f'exempt but it ran, remove the line: {t}' for t in sorted(exempt & ran)]
            + [f'exempt but no such test, remove the line: {t}' for t in sorted((exempt | (full_only if full else set())) - collected)])


def shard_errors(cells):
    """The shards of one system and Python must have collected the same tests, and one of them must own each test."""
    groups, errors = {}, []
    for name, states in cells.items():
        groups.setdefault(name.rpartition('-')[0], []).append(states)
    for name, shards in groups.items():
        for test in sorted(set().union(*shards)):
            states = [shard.get(test) for shard in shards]
            if None in states or set(states) == {'other shard'}:
                errors.append(f'{name}: no shard took {test}, or not every shard collected it')
    return errors


def job_errors(needs, planned):
    """Compare `needs` (GitHub's result and outputs of every job) with the plan the gate computed itself."""
    expected = {'check': 'success', 'test': 'success' if planned['tests'] else 'skipped',
                'package': 'success' if planned['package'] else 'skipped'}
    errors = [f'{job}: the gate does not know this job' for job in sorted(set(needs) - set(expected))]
    for job, want in expected.items():
        got = needs.get(job, {}).get('result', 'missing')
        if got != want:
            errors.append(f'{job}: {got}, but ' + ('this change needs it' if want == 'success' else 'the plan has none'))
    try:
        used = json.loads(needs.get('check', {}).get('outputs', {}).get('plan', ''))
    except ValueError:
        used = None
    if used != planned:
        errors.append(f'the jobs did not get the plan of this commit: {used} is not {planned}')
    return errors


def report_errors(cells, planned, exempt, full_only=frozenset()):
    want, got = {c['name'] for c in planned['tests']}, set(cells)
    errors = [f'no test report from {n}' for n in sorted(want - got)] + [f'a report from {n}, which is not planned' for n in sorted(got - want)]
    if want and not errors:
        ran = {test for states in cells.values() for test, state in states.items() if state == 'ran'}
        errors = shard_errors(cells) + coverage_errors(set().union(*cells.values()), ran, exempt, full_only, planned['tier'] == 'full')
    return errors


def summary(needs, planned, cells, seconds, errors):
    lines = [f"## ci-ok {'failed' if errors else 'passed'}: `{planned['tier']}` plan", '', f"Why this plan: {planned['why']}", '']
    lines += [f'- **{error}**' for error in errors] + ['', '| Job | Result |', '|---|---|']
    for job, kind in (('check', None), ('test', 'tests'), ('package', 'package')):
        result = needs.get(job, {}).get('result', 'missing')
        lines.append(f"| {job} | {result}{', not needed for this change' if kind and not planned[kind] and result == 'skipped' else ''} |")
    for kind in ('tests', 'package'):
        here = {(c['os'], c['python']) for c in planned[kind]}
        if later := [f"{c['os']} {c['python']}" for c in FULL[kind] if (c['os'], c['python']) not in here]:
            lines.append(f"\nNot run here ({kind}), only on main and before a release: {', '.join(later)}")
    if cells:
        lines += ['', '| Cell | Collected | Ran | Test seconds, all workers |', '|---|---|---|---|']
        lines += [f"| {name} | {len(states)} | {list(states.values()).count('ran')} | {sum(s for (_, n), s in seconds.items() if n == name):.0f} |"
                  for name, states in cells.items()]
        lines += ['', 'Slowest tests:', ''] + [f'- {s:.1f} s `{t}` ({n})' for (t, n), s in sorted(seconds.items(), key=lambda x: -x[1])[:10]]
    return '\n'.join(lines) + '\n'


# --- the workflows: nothing in them may hide a failure ----------------------------------------------------------------

PLAN = 'needs.check.outputs.plan'
NOT_DOCS = f"fromJSON({PLAN}).tier != 'docs'"
CONDITIONS = {'test': NOT_DOCS, 'package': NOT_DOCS, 'ci-ok': 'always()'}  # every `if:` allowed in tests.yml
REPORTS = '${{ runner.temp }}/reports'  # not in the checkout: a link committed there could send a download over this file
GATE = 'python3 .github/ci_proof.py gate "$RUNNER_TEMP/reports"'
REQUIRED = {
    'check': ('ruff check --output-format=github .', 'actionlint', 'zizmor --offline --format=github .github/workflows',
              'python .github/ci_proof.py selftest', 'python .github/ci_proof.py versions', 'python -m pytest -q -p no:cacheprovider -m docs'),
    'package': ('python scripts/check_dist.py dist/*.whl', 'python scripts/check_dist.py dist/*.tar.gz'),
    'ci-ok': (GATE,),
}
# Options that cannot leave a test out. `-k`, `-m`, `--deselect`, a path or anything new needs a decision here.
PYTEST_OPTION = re.compile(r'-q|-rs|-n=\d+|-p=no:cacheprovider|--(dist|durations|basetemp|junitxml|shard)=.+')
# The shell stops at a failed command, but not at one inside these. `name=$(command)` does stop.
HIDES = re.compile(r'[;&|`]|\$\(|[<>]\(|\bset \+|\bexit\b|\btrap\b|^!')
ASSIGNMENT = re.compile(r'\w+=\$\([^()]*\)')


def walk(node, path=()):
    """Every (path, key, value) in parsed YAML."""
    for key, value in node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else ():
        yield path, key, value
        yield from walk(value, (*path, key))


def load(text):
    import yaml  # only `selftest` needs it: ci/requirements/lint.txt

    class Loader(yaml.SafeLoader):
        def construct_mapping(self, node, deep=False):
            keys = [self.construct_object(key) for key, _ in node.value]
            if len(set(keys)) != len(keys):  # PyYAML would silently keep the last one
                raise ValueError(f'a key is repeated: {keys}')
            return super().construct_mapping(node, deep)

    doc = yaml.load(text, Loader)
    doc['on'] = doc.pop(True, None)  # YAML 1.1 reads the key `on` as a boolean
    return doc


def commands(job):
    lines = (line.strip() for step in job['steps'] for line in str(step.get('run', '')).splitlines())
    return [line for line in lines if line and not line.startswith('#')]


def pytest_options(command):
    """The options of a `python -m pytest` command, each with its value; None for any other command."""
    words = shlex.split(command)
    if words[:3] != ['python', '-m', 'pytest']:
        return None
    options = []
    for word in words[3:]:
        if options and options[-1] in ('-n', '-p', '-m', '-k'):
            options[-1] += '=' + word
        else:
            options.append(word)
    return options


def common_errors(doc):
    """Rules for a workflow that verifies something."""
    errors = []
    if doc.get('permissions') != {'contents': 'read'}:
        errors.append('the workflow must start from `permissions: contents: read`')
    if {'pull_request_target', 'workflow_run'} & set(doc['on']):
        errors.append('a privileged trigger would give code from a fork write access')
    for path, key, value in walk(doc):
        where, value = '/'.join(map(str, (*path, key))), value if isinstance(value, str) else ''
        if key == 'continue-on-error':
            errors.append(f'{where} hides a failure')
        if 'macos' in value:
            errors.append(f'{where}: no job may wait for a macOS runner')
        if 'PYTEST_ADDOPTS' in (key, *value.split()):
            errors.append(f'{where}: pytest options can deselect tests')
        if key == 'uses' and not re.fullmatch(r'[\w.-]+/[\w./-]+@[0-9a-f]{40}', value):
            errors.append(f'{where}: {value!r} is not an action pinned to a commit')
    return errors


def matrix_errors(jobs, source):
    return [f'{name} must run every {kind} cell of {source}, on the system the cell names' for name, kind in (('test', 'tests'), ('package', 'package'))
            if jobs[name].get('strategy', {}).get('matrix') != {'cell': '${{ fromJSON(%s).%s }}' % (source, kind)}
            or jobs[name]['runs-on'] != '${{ matrix.cell.os }}']


def tests_errors(text):
    """Ways tests.yml could report a green `ci-ok` without everything the plan needs having passed."""
    doc = load(text)
    errors, jobs = common_errors(doc), doc['jobs']
    if {k: v for k, v in doc['on'].items() if k != 'schedule'} != {'push': {'branches': ['main']}, 'pull_request': None, 'workflow_dispatch': None}:
        errors.append('a filter on a trigger leaves the required check pending for ever, or a commit on main untested')
    if doc.get('defaults') != {'run': {'shell': 'bash'}}:
        errors.append('`defaults: run: shell: bash` stops at the first failed command or pipe, on Windows too')
    if set(jobs) != {'check', *CONDITIONS}:
        return [*errors, f'job_errors must decide what a new job means: {sorted(jobs)}']
    if set(jobs['ci-ok'].get('needs', ())) != set(jobs) - {'ci-ok'}:
        errors.append('ci-ok must need every other job')
    # Without always(), a failed job leaves ci-ok skipped, and GitHub accepts a skipped required check.
    errors += [f'{name} must have `if: {want}`' for name, want in CONDITIONS.items() if jobs[name].get('if') != want]
    for path, key, _ in walk(jobs):
        where = '/'.join(map(str, (*path, key)))
        if key == 'if' and path not in {(name,) for name in CONDITIONS}:
            errors.append(f'{where}: a skipped step or job does not look like a failure')
        if key in ('shell', 'defaults'):
            errors.append(f'{where}: another shell may go on after a failure')
        if key == 'permissions':
            errors.append(f'{where}: these jobs run code from pull requests and need no more than the workflow has')
    errors += matrix_errors(jobs, PLAN)
    for name, job in jobs.items():
        errors += [f'{name}: {found[0]!r} could hide a failure: {c}' for c in commands(job) if (found := HIDES.search(c)) and not ASSIGNMENT.fullmatch(c)]
        errors += [f'{name} must run `{want}`' for want in REQUIRED.get(name, ()) if want not in commands(job)]
    if (jobs['check'].get('outputs') != {'plan': '${{ steps.plan.outputs.plan }}'}
            or not any(s.get('id') == 'plan' and s.get('run') == 'python .github/ci_proof.py plan' for s in jobs['check']['steps'])):
        errors.append('check must compute the plan and output it')
    if not any(s.get('run') == GATE and s.get('env') == {'NEEDS': '${{ toJSON(needs) }}'} for s in jobs['ci-ok']['steps']):
        errors.append('ci-ok must pass every result to the gate')
    if [s['with'].get('path') for s in jobs['ci-ok']['steps'] if 'download-artifact' in s.get('uses', '')] != [REPORTS]:
        errors.append(f'ci-ok must download the reports to {REPORTS}, outside the checkout')
    for name in ('check', 'ci-ok'):
        if jobs[name]['steps'][0].get('with') != {'persist-credentials': False, 'fetch-depth': 2}:
            errors.append(f'{name} must check out the commit under test with its parents, to see what changed')
    runs = [options for c in commands(jobs['test']) if (options := pytest_options(c)) is not None]
    if len(runs) != 1 or not {'--shard=$SHARD', '--junitxml=$RUNNER_TEMP/report/$CELL.xml'} <= set(runs[0]):
        errors.append('test must run pytest once, for its shard, and write the report of its cell')
    errors += [f'pytest option {o!r} could leave tests out' for options in runs for o in options if not PYTEST_OPTION.fullmatch(o)]
    if jobs['test'].get('env') != {'CELL': '${{ matrix.cell.name }}', 'SHARD': '${{ matrix.cell.shard }}',
                                   'TOKENSCOPE_INVARIANT_SEEDS': "${{ github.event_name != 'pull_request' && '5' || '0' }}"}:
        errors.append('test must take its name and its shard from the plan, and check the larger random homes outside pull requests')
    return errors


def release_errors(text, tests_text):
    """What keeps an unverified or altered file from being signed or published by release.yml."""
    doc = load(text)
    errors, jobs = common_errors(doc), doc['jobs']

    def before(name):
        needs = jobs[name].get('needs', [])
        direct = {needs} if isinstance(needs, str) else set(needs)
        return direct.union(*map(before, direct))

    def test_minutes(job):
        return [s.get('timeout-minutes', 0) for s in job['steps'] if 'python -m pytest' in s.get('run', '')]

    for name, job in jobs.items():
        permissions = job.get('permissions', {})
        if permissions == 'write-all' or 'write' in dict(permissions).values():
            if not {'verify', 'test', 'build', 'package'} <= before(name):
                errors.append(f'{name} could sign or publish before everything was verified')
            if 'environment' not in job:
                errors.append(f'{name} can write without a protected environment')
            if any('checkout' in s.get('uses', '') or 'pip install' in s.get('run', '') for s in job['steps']):
                errors.append(f'{name} holds a privilege, so it must not run code from the repository or an index')
        condition = str(job.get('if', ''))
        if re.search(r'always|cancelled|failure', condition) and "needs.attest.result == 'success'" not in condition:
            errors.append(f'{name} could run although signing did not succeed')
    errors += [f'{name} must be unconditional' for name in ('test', 'package', 'attest') if 'if' in jobs[name]]
    # Test jobs run repository code while this run's artifacts can still be replaced; the output of a job cannot be.
    for name, variable in (('build', 'TOOLING_SHA256'), ('attest', 'SUMS_SHA256'), ('publish', 'SUMS_SHA256'),
                           ('publish', 'TOOLING_SHA256'), ('pypi', 'SUMS_SHA256')):
        if not any(f'"${variable}  ' in s.get('run', '') for s in jobs[name]['steps']):
            errors.append(f'{name} must compare the files it downloads with ${variable}, reported by the job that made them')
    errors += matrix_errors(jobs, 'needs.verify.outputs.cells')
    mine, theirs = test_minutes(jobs['test']), test_minutes(load(tests_text)['jobs']['test'])
    if not mine or min(mine) < max(theirs):
        errors.append(f'the release gives the tests less time ({mine} minutes) than a pull request does ({theirs})')
    return errors


# --- selftest ---------------------------------------------------------------------------------------------------------
# (text in the workflow, replacement): each one could hide a failure or skip a check, so the rules must reject it.

RUFF, WHEEL = 'run: ruff check --output-format=github .', 'python scripts/check_dist.py dist/*.whl'
PYTEST = 'python -m pytest -q -rs'
TESTS_MUTANTS = (
    ('    if: always()\n', ''),
    ('    if: always()\n', '    if: success()\n'),
    ('  check:\n', '  check:\n    continue-on-error: true\n'),
    ('  package:\n', '  extra:\n    runs-on: ubuntu-latest\n    steps: [{run: make}]\n  package:\n'),
    ('needs: [check, test, package]', 'needs: [check, package]'),
    ('toJSON(needs)', 'toJSON(needs.check)'),
    (GATE, GATE + ' || true'),
    ('path: ${{ runner.temp }}/reports', 'path: reports/'),
    (GATE, 'python3 .github/ci_proof.py plan'),
    ("tier != 'docs'", "tier == 'full'"),
    ("if: fromJSON(needs.check.outputs.plan).tier != 'docs'", "if: github.event.pull_request.title != 'docs'"),
    ('  pull_request:\n', "  pull_request:\n    paths-ignore: ['**.md']\n"),
    ('  pull_request:\n', '  pull_request:\n    types: [opened]\n'),
    ('  pull_request:\n', '  pull_request_target:\n'),
    ('    branches: [main]\n', "    branches: [main]\n    paths: ['tokenscope/**']\n"),
    ('outputs.plan).tests', 'outputs.plan).package'),
    ('cell: ${{ fromJSON(needs.check.outputs.plan).tests }}', 'cell: [{os: ubuntu-latest, python: "3.14", shard: 1of1}]'),
    ('runs-on: ${{ matrix.cell.os }}', 'runs-on: ubuntu-latest'),
    ('runs-on: ${{ matrix.cell.os }}', 'runs-on: macos-latest'),
    ('SHARD: ${{ matrix.cell.shard }}', 'SHARD: 1of2'),
    ("&& '5' || '0'", "&& '0' || '0'"),
    ('plan: ${{ steps.plan.outputs.plan }}', 'plan: ${{ github.event.pull_request.body }}'),
    ('fetch-depth: 2', 'fetch-depth: 1'),
    ('          fetch-depth: 2\n', '          fetch-depth: 2\n          ref: main\n'),
    ('    shell: bash\n', '    shell: sh\n'),
    (RUFF, 'shell: sh {0}\n        ' + RUFF),
    (RUFF, 'if: false\n        ' + RUFF),
    (RUFF, 'run: ruff check --exit-zero .'),
    (RUFF, 'uses: ./.github/actions/lint'),
    (RUFF, 'uses: someone/lint@v1'),
    ('ci_proof.py selftest', 'ci_proof.py versions'),
    ('-m docs', '-m "docs and not release"'),
    ('contents: read\n', 'contents: write\n'),
    ('  test:\n', '  test:\n    permissions: write-all\n'),
    ('  test:\n', '  test:\n    defaults: {run: {shell: sh}}\n'),
    (PYTEST, PYTEST + ' -k core'),
    (PYTEST, PYTEST + ' -m "not slow"'),
    (PYTEST, PYTEST + ' --deselect tests/test_core.py'),
    (PYTEST, PYTEST + ' tests/test_core.py'),
    (PYTEST, PYTEST + ' --maxfail=1'),
    ('--shard="$SHARD"', '--shard=1of9'),
    ('--junitxml="$RUNNER_TEMP/report/', '--junitxml="report/'),
    ('      CELL: ', '      PYTEST_ADDOPTS: -k core\n      CELL: '),
    (WHEEL, WHEEL + ' && echo "wheel ok"'),
    (WHEEL, WHEEL + ' &'),
    (WHEEL, WHEEL + ' | tee log'),
    (WHEEL, '! ' + WHEEL),
    (WHEEL, 'exit 0\n          ' + WHEEL),
    (WHEEL, WHEEL + '\n          echo "checked $(python scripts/summary.py)"'),
    (WHEEL, WHEEL + '\n          echo "checked `python scripts/summary.py`"'),
    (WHEEL, WHEEL + '\n          cat <(python scripts/summary.py)'),
    (WHEEL, 'echo dist/*.whl'),
)
RELEASE_MUTANTS = (
    ('needs: [build, test, package]', 'needs: [build, package]'),
    ('needs: [build, test, package]', 'needs: [build, test]'),
    ('needs: [build, test, package]', 'needs: [build, test, package]\n    if: always()'),
    ("needs.attest.result == 'success' &&", 'true &&'),
    ('    environment: release\n', ''),
    ('outputs.cells).tests', 'outputs.cells).package'),
    ('timeout-minutes: 30', 'timeout-minutes: 12'),
    *((f'"${name}  {file}', f'"$OTHER  {file}') for name, file in (
        ('TOOLING_SHA256', 'SHA256SUMS'), ('SUMS_SHA256', 'SHA256SUMS'), ('SUMS_SHA256', 'artifacts/dist'),
        ('TOOLING_SHA256', 'artifacts/tooling'), ('SUMS_SHA256', 'dist/SHA256SUMS'))),
    ('permissions:\n  contents: read\n', 'permissions: write-all\n'),
    ('  build:\n', '  build:\n    continue-on-error: true\n'),
    ('    permissions:\n      contents: read\n    outputs:', '    permissions:\n      id-token: write\n    outputs:'),
    ('  build:\n', '  build:\n    permissions: {id-token: write}\n'),  # a repeated key
)


def check_plan():
    modified, added, deleted = ('M', '100644', '100644'), ('A', '000000', '100644'), ('D', '100644', '000000')
    for want, changes in {
        'docs': [(*modified, 'README.md'), (*added, 'docs/new.md'), (*modified, 'docs/map/objects/ledger/_index.md'), (*modified, 'docs/img/logo.png')],
        'code': [(*modified, 'tokenscope/core.py'), (*deleted, 'tests/test_core.py'), (*modified, '__init__.py'), (*added, 'tests/fixture.md'),
                 (*modified, 'plugins/shared-skills/usage/SKILL.md'), (*modified, 'dashboard/manifest.json')],
        'full': [(*deleted, 'docs/core.md'), ('M', '100644', '100755', 'docs/core.md'), ('A', '000000', '120000', 'docs/link.md'),
                 ('T', '100644', '120000', 'README.md'), ('A', '000000', '160000', 'docs/submodule.md'), (*modified, 'docs/map/_tools/check.py'),
                 *((*added, p) for p in ('docs/core.md.py', 'docs/core.md\n.py', 'x.MD', 'docs/.gitattributes', 'tokenscope/.gitattributes', 'conftest.py',
                                         'pytest.ini', 'new/thing.py', '../README.md', 'tokenscope', 'tests/more/conftest.py',
                                         'docs/a:b.md', 'docs/aux.md', 'docs/COM1.notes.md', 'docs/nul/x.md', 'docs/a./x.md', 'docs/a b.md', 'docs/\u00e9.md',
                                         'docs/.md', f'docs/{"a" * 120}.md')),
                 *((*modified, p) for p in ('tests/conftest.py', 'tests/requirements.txt', 'scripts/check_dist.py', 'scripts/release_check.py',
                                            'pyproject.toml', 'plugin.yaml', 'LICENSE', '.gitignore', 'ci/requirements/lint.txt',
                                            '.github/ci_proof.py', '.github/pull_request_template.md', '.github/workflows/tests.yml'))],
    }.items():
        for change in changes:
            assert tier_of(*change) == want, (change, tier_of(*change), want)
    for event in ('push', 'schedule', 'workflow_dispatch', 'pull_request_target', 'merge_group', ''):
        assert plan(event, 'main')['tier'] == 'full', event

    # The smaller plan leaves out neither a system nor an end of the supported Pythons, and no shard.
    pythons = sorted({c['python'] for c in FULL['tests']}, key=lambda v: int(v.split('.')[1]))
    declared = re.findall(r'Python :: (3\.\d+)"', (HERE.parent / 'pyproject.toml').read_text(encoding='utf-8'))
    assert sorted(declared) == sorted(pythons), f'pyproject.toml declares {declared}, CI tests {pythons}'
    assert {c['os'] for c in CODE['tests']} == {c['os'] for c in FULL['tests']} and {pythons[0], pythons[-1]} <= {c['python'] for c in CODE['tests']}
    for tier in TIERS.values():
        names = [c['name'] for c in tier['tests']]
        assert len(names) == len(set(names))
        for c in tier['tests']:
            n = int(c['shard'].partition('of')[2])
            assert {cell(c['os'], c['python'], f'{k + 1}of{n}')['name'] for k in range(n)} <= set(names), c

    # Real git: what a pull request changes is read from its merge commit, whatever its own commits say.
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)

        def run(*args):
            git('-c', 'user.name=t', '-c', 'user.email=t@example.invalid', '-c', 'commit.gpgsign=false', *args, cwd=repo)

        def write(files):
            for name, content in files.items():
                path = repo / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.unlink() if content is None else path.write_text(content, encoding='utf-8')
            run('add', '-A')

        def pull_request(files):
            run('checkout', '-q', '-B', 'change', 'main')
            write(files)
            run('commit', '-q', '--allow-empty', '-m', 'docs only [skip tests]')
            run('checkout', '-q', '--detach', 'main')
            run('merge', '-q', '--no-ff', '-m', 'merge', 'change')
            assert plan('pull_request', 'another-branch', repo)['tier'] == 'full', 'a stacked pull request'
            return plan('pull_request', 'main', repo)['tier']

        code = 'long_enough_to_be_found_as_a_rename = 1\n' * 5
        run('init', '-q', '-b', 'main')
        write({'docs/a.md': 'a', 'tokenscope/a.py': code})
        run('commit', '-q', '-m', 'base')
        assert plan('pull_request', 'main', repo)['tier'] == 'full', 'not a merge commit'
        for files, want in (({'docs/a.md': 'b'}, 'docs'), ({'docs/a.md': 'b', 'tokenscope/a.py': 'b'}, 'code'), ({'docs/a.md': None}, 'full'),
                            ({'tokenscope/a.py': None, 'docs/b.md': code}, 'code'), ({}, 'full'), ({'docs/a.md': 'b', 'odd/file': 'x'}, 'full')):
            assert pull_request(files) == want, (files, want)
        assert plan('pull_request', 'main', repo / 'missing')['tier'] == 'full', 'the change could not be read'


def check_gate():
    jobs = ('check', 'test', 'package')
    for tier, cells in TIERS.items():
        planned = {'tier': tier, 'why': 'w', **cells}

        def needs(vector, output=json.dumps(planned)):
            return {job: {'result': r, 'outputs': {'plan': output} if job == 'check' else {}} for job, r in zip(jobs, vector) if r != 'missing'}

        good = ('success', *(['skipped'] * 2 if tier == 'docs' else ['success'] * 2))
        for vector in itertools.product(('success', 'failure', 'cancelled', 'skipped', 'missing'), repeat=3):
            assert (not job_errors(needs(vector), planned)) == (vector == good), (tier, vector)
        assert job_errors({**needs(good), 'extra': {'result': 'success'}}, planned)
        other = [json.dumps({'tier': t, 'why': 'w', **c}) for t, c in TIERS.items() if t != tier]
        for output in ('', 'null', *other, json.dumps({**planned, 'tests': planned['tests'][1:] or [cell(LINUX, '3.11')]})):
            assert job_errors(needs(good, output), planned), (tier, output)

        reports = {c['name']: {'m::a': 'ran'} for c in planned['tests']}
        assert not report_errors(reports, planned, set()) and report_errors({**reports, 'extra': {}}, planned, set())
        for name in reports:
            assert report_errors({k: v for k, v in reports.items() if k != name}, planned, set()), (tier, name)

    # Coverage, over every (collected, ran, exempt) on three tests: no error exactly when
    # collected is the disjoint union of ran and exempt.
    subsets = [set(c) for n in range(4) for c in itertools.combinations('abc', n)]
    for collected, ran, exempt in itertools.product(subsets, repeat=3):
        if ran <= collected:  # a test cannot run without being collected
            holds = ran | exempt == collected and not ran & exempt
            assert (not coverage_errors(collected, ran, exempt)) == holds, (collected, ran, exempt)

    # A full-only test may be left out, or not even collected, by a smaller plan. The full plan must run it.
    assert exemptions('# why\na::b\nfull-only: c::d\n') == ({'a::b'}, {'c::d'})
    for collected, ran, small, full in (('c', 'c', True, True), ('c', '', True, False), ('', '', True, False), ('cd', '', False, False)):
        for is_full, holds in ((False, small), (True, full)):
            assert (not coverage_errors(set(collected), set(ran), set(), {'c'}, is_full)) == holds, (collected, ran, is_full)

    # Shards: wrong only if each left the test to the other, or one never saw it. Linux running it does not make up for that.
    for one, two in itertools.product(('ran', 'skipped', 'other shard', None), repeat=2):
        cells = {'w-3-1of2': {'t': one} if one else {}, 'w-3-2of2': {'t': two} if two else {}, 'l-3-1of1': {'t': 'ran'}}
        assert bool(shard_errors(cells)) == (one != two and None in (one, two) or one == two == 'other shard'), (one, two)

    # The report reader keeps the difference between ran, skipped, xfail and left to another shard.
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, 'r.xml').write_text(
            '<testsuites><testsuite><testcase classname="m" name="ok" time="1.5"/><testcase classname="m" name="bad">'
            '<failure/></testcase><testcase classname="m" name="x"><skipped type="pytest.xfail"/></testcase>'
            '<testcase classname="m" name="n"><skipped type="pytest.xfail" message="[NOTRUN] hangs"/></testcase>'
            f'<testcase classname="m" name="o"><skipped type="pytest.skip" message="{OTHER_SHARD}"/></testcase>'
            '<testcase classname="" name="mod"><skipped type="pytest.skip"/></testcase></testsuite></testsuites>', encoding='utf-8')
        cells, seconds = read_reports(tmp)
    assert cells == {'r': {'m::ok': 'ran', 'm::bad': 'ran', 'm::x': 'ran', 'm::n': 'skipped', 'm::o': 'other shard', 'mod': 'skipped'}}
    assert seconds['m::ok', 'r'] == 1.5


def selftest():
    check_plan()
    check_gate()
    # Tests that pytest's own configuration leaves out would be missing from the reports too.
    for name in ('pytest.toml', '.pytest.toml', 'pytest.ini', '.pytest.ini', 'tox.ini', 'setup.cfg'):
        assert not (HERE.parent / name).exists(), f'{name} could leave tests out: configure pytest in pyproject.toml'
    config = tomllib.loads((HERE.parent / 'pyproject.toml').read_text(encoding='utf-8'))['tool'].get('pytest', {})
    assert set(config) <= {'ini_options'} and set(config.get('ini_options', {})) <= {'faulthandler_timeout'}, f'may leave tests out: {config}'
    conftests = git('ls-files', '*conftest.py', cwd=HERE.parent).decode().split()
    assert conftests == ['tests/conftest.py'], f'another conftest.py could leave tests out: {conftests}'
    # Dependabot may change files under .github/ only for github-actions; for others GitHub refuses the pull request.
    assert '/.github' not in (HERE / 'dependabot.yml').read_text(encoding='utf-8'), 'Dependabot cannot update files there'

    texts = {p.name: p.read_text(encoding='utf-8') for p in (HERE / 'workflows').glob('*.y*ml')}
    others = [n for n, text in texts.items() if n != 'tests.yml' and any('ci-ok' in (key, value) for _, key, value in walk(load(text)))]
    assert not others, f'only tests.yml may report a check called ci-ok: {others}'
    for file, errors, mutants in (('tests.yml', tests_errors, TESTS_MUTANTS),
                                  ('release.yml', lambda text: release_errors(text, texts['tests.yml']), RELEASE_MUTANTS)):
        assert not errors(texts[file]), errors(texts[file])
        for old, new in mutants:
            assert old in texts[file], f'mutant no longer applies to {file}: {old!r}'
            try:
                rejected = errors(texts[file].replace(old, new, 1))
            except ValueError as error:
                rejected = [error]
            assert rejected, f'accepted a broken {file}: {old!r} -> {new!r}'
    print(f'selftest: plan, gate and workflow invariants hold; {len(TESTS_MUTANTS) + len(RELEASE_MUTANTS)} broken workflows rejected')


def emit(variable, text):
    """Append to one of the files GitHub names in the environment."""
    if os.environ.get(variable):
        with open(os.environ[variable], 'a', encoding='utf-8') as f:
            f.write(text)


def main(argv):
    command, args = argv[0], argv[1:]
    event, base = os.environ.get('GITHUB_EVENT_NAME', ''), os.environ.get('GITHUB_BASE_REF', '')  # set by GitHub, not by the change
    if command == 'selftest':
        selftest()
        return 0
    if command == 'versions':
        versions = runpy.run_path(str(HERE.parent / 'scripts' / 'release_check.py'))['versions']()
        print(versions)
        return 0 if len(set(versions.values())) == 1 else 1
    if command == 'plan':
        planned = json.dumps(plan(event, base))  # one line, whatever a file is called
        print(planned)
        emit('GITHUB_OUTPUT', f'plan={planned}\n')
        return 0
    if command == 'cells':
        print(json.dumps(FULL))
        return 0
    if command == 'gate':
        needs, planned = json.loads(os.environ['NEEDS']), plan(event, base)
        cells, seconds = read_reports(args[0])
        errors = job_errors(needs, planned) or report_errors(cells, planned, *exemptions(EXEMPT.read_text(encoding='utf-8')))
        text = summary(needs, planned, cells, seconds, errors)
        print(text)
        emit('GITHUB_STEP_SUMMARY', text)
        for error in errors:
            print(f'::error::{error}')
        return 1 if errors else 0
    raise SystemExit(f'unknown command {command}')


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
