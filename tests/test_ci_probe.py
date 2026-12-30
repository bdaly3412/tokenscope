import sys


def test_fails_on_windows_only():
    assert sys.platform != 'win32', 'CI probe: one failing shard must stop ci-ok'
