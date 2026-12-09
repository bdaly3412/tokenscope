"""Weekly digest: write a dated report and diff it against a pinned baseline. Read-only on Hermes data.

  python scripts/tokenscope_digest.py            # report + diff vs baseline.json (if pinned)
  python scripts/tokenscope_digest.py --pin      # also (re)pin this run as the baseline

The summary body is a rolling window using limits.json multipliers; the baseline diff metrics cover the last N *full local days* (today excluded) with default weights and no model multipliers.
"""
import argparse
import datetime
import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tokenscope import summary  # noqa: E402
from tokenscope.sources import hermes_home  # noqa: E402


def _days(text):
    if not text.isdigit() or int(text) < 1:
        raise argparse.ArgumentTypeError('must be an integer >= 1')
    return int(text)


def _write(path, text):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + '.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--home', type=Path)
    ap.add_argument('--out', type=Path, default=Path.home() / 'Documents' / 'TokenScope-Reports')
    ap.add_argument('--days', type=_days, default=7)
    ap.add_argument('--profile', action='append')
    ap.add_argument('--pin', action='store_true', help='write this run as baseline.json')
    a = ap.parse_args(argv)
    now, home = time.time(), hermes_home(a.home)
    cur = summary.digest_metrics(home, a.profile, a.days, now)
    text = summary.render(summary.build(home, a.profile, a.days, now), 'digest')
    base_path = a.out / 'baseline.json'
    lines = ['# TokenScope digest ' + datetime.date.today().isoformat(), '',
             f'## Summary (last {a.days}d rolling incl. today, config multipliers; not the baseline window)', '', '```', text, '```', '']
    if base_path.exists():
        header = '## vs pinned baseline (weighted units/day, proxy, not billing; full local days, no multipliers)'
        try:
            diff = json.dumps(summary.diff_metrics(json.loads(base_path.read_text(encoding='utf-8')), cur), indent=1)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, ZeroDivisionError):
            lines += [header, '', 'baseline unreadable (old schema or corrupt); re-pin with --pin']
        else:
            lines += [header, '', '```', diff, '```']
    else:
        lines.append('No baseline pinned yet (run with --pin).')
    a.out.mkdir(parents=True, exist_ok=True)
    path = a.out / f'TokenScope-digest-{datetime.date.today().isoformat()}.md'
    _write(path, '\n'.join(lines) + '\n')
    if a.pin:
        _write(base_path, json.dumps(cur, indent=1))
    print(path)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
