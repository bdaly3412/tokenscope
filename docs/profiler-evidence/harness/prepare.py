"""Create throwaway benchmark homes beside this script in a fresh scratch directory."""

import sqlite3
import subprocess
import sys
from pathlib import Path


def build(home, days, count):
    if home.exists():
        raise FileExistsError(home)
    subprocess.run(
        [
            sys.executable,
            "-m",
            "tokenscope",
            "demo",
            "--out",
            str(home),
            "--days",
            str(days),
            "--seed",
            "1",
            "--now",
            "1797856800",
        ],
        check=True,
    )
    # Normalise the oldest synthetic calls to reach an exact cross-profile count.
    delta = count
    for ledger in home.rglob("ledger.sqlite3"):
        with sqlite3.connect(ledger) as db:
            delta -= db.execute("SELECT count(*) FROM requests").fetchone()[0]
    with sqlite3.connect(home / "tokenscope" / "ledger.sqlite3") as db:
        if delta < 0:
            db.execute(
                "DELETE FROM requests WHERE rowid IN (SELECT rowid FROM requests ORDER BY started_at LIMIT ?)",
                (-delta,),
            )
        elif delta:
            rows = db.execute("SELECT * FROM requests ORDER BY started_at LIMIT ?", (delta,)).fetchall()
            assert len(rows) == delta
            for event, request, *fields in rows:
                params = ",".join("?" for _ in range(2 + len(fields)))
                db.execute(f"INSERT INTO requests VALUES ({params})", ["pad" + event, "pad" + request, *fields])


if __name__ == "__main__":
    root = Path(__file__).parent
    for days, count in zip((7, 65, 650, 6500), (1000, 10000, 100000, 1000000)):
        build(root / str(days), days, count)
