"""The code map in docs/map must still match the source: links, cited symbols, module ownership, indexes."""
import subprocess
import sys
from pathlib import Path

import pytest

CHECK = Path(__file__).resolve().parents[1] / 'docs' / 'map' / '_tools' / 'check.py'


@pytest.mark.docs
def test_code_map_matches_source():
    result = subprocess.run([sys.executable, str(CHECK)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
