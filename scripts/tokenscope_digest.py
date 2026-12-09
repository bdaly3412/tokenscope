"""Weekly digest: write a dated report and diff it against a pinned baseline. Read-only on Hermes data.

  python scripts/tokenscope_digest.py            # report + diff vs baseline.json (if pinned)
  python scripts/tokenscope_digest.py --pin      # also (re)pin this run as the baseline
"""
import argparse
import datetime
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tokenscope import summary  # noqa: E402
from tokenscope.sources import hermes_home  # noqa: E402

REPORTS = Path('C:/Users/jpdal/Documents/TokenScope-Reports')


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--home', type=Path)
    ap.add_argument('--out', type=Path, default=REPORTS)
    ap.add_argument('--days', type=int, default=7)
    ap.add_argument('--profile', action='append')
    ap.add_argument('--pin', action='store_true', help='write this run as baseline.json')
    a = ap.parse_args(argv)
    now, home = time.time(), hermes_home(a.home)
    cur = summary.digest_metrics(home, a.profile, a.days, now)
    text = summary.render(summary.build(home, a.profile, a.days, now), 'digest')
    base_path = a.out / 'baseline.json'
    lines = ['# TokenScope digest ' + datetime.date.today().isoformat(), '', '```', text, '```', '']
    if base_path.exists():
        base = json.loads(base_path.read_text())
        lines += ['## vs pinned baseline (weighted units/day, proxy, not billing)', '', '```',
                  json.dumps(summary.diff_metrics(base, cur), indent=1), '```']
    else:
        lines.append('No baseline pinned yet (run with --pin).')
    a.out.mkdir(parents=True, exist_ok=True)
    path = a.out / f'TokenScope-digest-{datetime.date.today().isoformat()}.md'
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    if a.pin:
        base_path.write_text(json.dumps(cur, indent=1), encoding='utf-8')
    print(path)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
