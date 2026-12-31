"""Runs scripts for a test as `python3 SCRIPT ARGS` would, each in a process of its own, but forked from this one, which has their
imports loaded already. An experiment of 144 attempts otherwise spends most of its time on starting Python. POSIX only.

    python warm_python.py FOLDER MODULE...     imports the modules from FOLDER, then reads one request a line from stdin
                                               ({argv, cwd, env}) and answers each with the exit code of the script
"""
import importlib
import json
import os
import runpy
import signal
import sys
import traceback


def script(argv, cwd, env):
    """In the new process: what the interpreter does with a script."""
    signal.alarm(60)  # one that hangs is killed, and the test sees a failed attempt
    os.setsid()
    os.chdir(cwd)
    os.environ.clear()
    os.environ.update(env)
    null = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1):
        os.dup2(null, fd)
    sys.argv = argv
    try:
        runpy.run_path(argv[0], run_name='__main__')
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else int(e.code is not None)
    except BaseException:  # noqa: BLE001 - as the interpreter: print it and exit 1
        traceback.print_exc()
        return 1
    return 0


if __name__ == '__main__':
    folder, *modules = sys.argv[1:]
    sys.path.insert(0, folder)
    for name in modules:
        importlib.import_module(name)
    for line in sys.stdin:
        request = json.loads(line)
        pid = os.fork()
        if not pid:
            code = 1
            try:
                code = script(request['argv'], request['cwd'], request['env'])
                sys.stderr.flush()
            finally:
                os._exit(code & 0xff)
        print(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), flush=True)
