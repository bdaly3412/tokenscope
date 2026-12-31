"""The check of one attempt: the hidden grader over the folder the last attempt at this task worked in."""
import sys
from pathlib import Path

import tasks

if __name__ == '__main__':
    name = sys.argv[1]
    work = Path((tasks.state_dir() / 'last' / name).read_text(encoding='utf-8'))
    sys.exit(0 if tasks.grade(name, work) else 1)
