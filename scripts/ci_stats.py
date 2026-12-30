"""Measure the `tests` workflow from GitHub's own job records, so a CI change can be judged on numbers (standard library only).

    python scripts/ci_stats.py --runs 40                      # the last 40 finished runs
    python scripts/ci_stats.py --runs 40 --event pull_request --since 2026-12-30
    python scripts/ci_stats.py --runs 40 --cache ci-data      # keep the answers, and read them from there next time

One request per run, plus one per 100 runs listed. Without GH_TOKEN GitHub allows 60 an hour; with it, 5000
(`GH_TOKEN=$(gh auth token) python scripts/ci_stats.py`). Times describe the latest attempt of each run.
"""
import argparse
import collections
import json
import os
import statistics
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

API = 'https://api.github.com/repos/{}/actions/{}'


def fetch(repo, path, cache, name):
    saved = Path(cache, name) if cache else None
    if saved and saved.is_file():
        return json.loads(saved.read_text(encoding='utf-8'))
    headers = {'Accept': 'application/vnd.github+json', 'User-Agent': 'ci-stats'}
    if os.environ.get('GH_TOKEN'):
        headers['Authorization'] = f"Bearer {os.environ['GH_TOKEN']}"
    with urllib.request.urlopen(urllib.request.Request(API.format(repo, path), headers=headers), timeout=30) as reply:
        data = json.load(reply)
    if saved:
        saved.parent.mkdir(parents=True, exist_ok=True)
        saved.write_text(json.dumps(data), encoding='utf-8')
    return data


def seconds(start, end):
    if not start or not end:
        return 0.0
    return max(0.0, (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds())


def failure(job, run):
    """Why a job did not succeed, as far as GitHub's records say. A log is needed to tell a wrong test from a flaky one."""
    if not job.get('runner_name'):
        return 'superseded before it started' if run['conclusion'] == 'cancelled' else 'no runner picked it up, or a job before it failed'
    if job['conclusion'] == 'cancelled':
        return 'superseded or cancelled while running'
    step = next((s['name'] for s in job['steps'] if s['conclusion'] not in ('success', 'skipped', None)), 'no failed step (runner lost?)')
    return f'failed: {step[:70]}'


def spread(values, unit='min'):
    values = sorted(values)
    if not values:
        return 'none'
    p95 = f', p95 {values[int(0.95 * (len(values) - 1) + 0.5)]:.1f}' if len(values) >= 20 else ''  # too few runs say nothing about a tail
    return f'median {statistics.median(values):.1f} {unit}{p95}, range {values[0]:.1f} to {values[-1]:.1f} (n={len(values)})'


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--repo', default='bdaly3412/tokenscope')
    parser.add_argument('--workflow', default='tests.yml')
    parser.add_argument('--runs', type=int, default=30)
    parser.add_argument('--event', help='push, pull_request, schedule or workflow_dispatch')
    parser.add_argument('--since', default='', help='only runs created on or after this date (YYYY-MM-DD)')
    parser.add_argument('--cache', help='folder for the raw answers')
    args = parser.parse_args()

    runs, page = [], 1
    while len(runs) < args.runs:
        listed = fetch(args.repo, f'workflows/{args.workflow}/runs?per_page=100&page={page}', args.cache, f'list-{page}.json')['workflow_runs']
        runs += [r for r in listed if r['status'] == 'completed' and r['created_at'] >= args.since and args.event in (None, r['event'])]
        page += 1
        if len(listed) < 100:
            break
    totals, failures, steps = collections.defaultdict(list), collections.Counter(), collections.defaultdict(list)
    for run in runs[:args.runs]:
        jobs = fetch(args.repo, f"runs/{run['id']}/jobs?per_page=100&filter=latest", args.cache, f"{run['id']}.json")['jobs']
        ran = [j for j in jobs if j.get('runner_name')]
        failures.update(failure(j, run) for j in jobs if j['conclusion'] not in ('success', 'skipped') and j['name'] != 'ci-ok')
        if run['conclusion'] != 'success' or not ran or run.get('run_attempt', 1) != 1:  # a partial run or re-run would look cheap
            continue
        totals['wall clock'].append(seconds(min(j['created_at'] for j in jobs), max(j['completed_at'] for j in ran)) / 60)
        totals['runner time'].append(sum(seconds(j['started_at'], j['completed_at']) for j in ran) / 60)
        totals['runners used'].append(len(ran))
        totals['longest wait for a runner'].append(max(seconds(j['created_at'], j['started_at']) for j in ran) / 60)
        tests = packages = 0
        for job in ran:
            testing = sum(seconds(s['started_at'], s['completed_at']) for s in job['steps'] if 'python -m pytest' in s['name'])
            tests += testing
            if job['name'].startswith('package'):
                packages += seconds(job['started_at'], job['completed_at'])
            elif testing:
                totals['set-up and upload, per test job'].append((seconds(job['started_at'], job['completed_at']) - testing) / 60)
                steps[job['name']].append(testing / 60)
        totals['test steps, all jobs'].append(tests / 60)
        totals['package jobs'].append(packages / 60)

    seen = runs[:args.runs]
    print(f"{len(seen)} finished runs: {dict(collections.Counter(r['conclusion'] for r in seen))}")
    print('\nRuns that succeeded at the first attempt:')
    for name, values in totals.items():
        print(f"  {name}: {spread(values, '' if name == 'runners used' else 'min')}")
    print('\nTest step by job:')
    for name, values in sorted(steps.items()):
        print(f'  {name}: {spread(values)}')
    print('\nJobs that did not succeed (without ci-ok):')
    for name, count in failures.most_common():
        print(f'  {count} {name}')
    return 0 if seen else 1


if __name__ == '__main__':
    sys.exit(main())
