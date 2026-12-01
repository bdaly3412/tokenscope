"""Real Hermes dashboard (v0.23.x host), disposable and isolated.

Starts the host's own web server in a subprocess with HERMES_HOME pointing at a throwaway directory,
a loopback port and a fixture session token. The environment is rebuilt from scratch (no inherited
API keys / credentials), nothing under the real Hermes home is read or written, and the process is
killed afterwards. Skipped when no Hermes checkout is found (set HERMES_AGENT_DIR to point at one).
"""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import socket
import subprocess
import time
from pathlib import Path
import urllib.error
import urllib.request

import pytest

from test_dashboard_support import AGENT, DASHBOARD, FIXTURE, FIXTURE_COMPLETE, FIXTURE_EDGE, REPO, make_ledger



def _host_runtime():
    """(python, site-packages) carrying the host's dependencies.

    The managed venv's own python.exe re-runs Hermes' per-data-root bootstrap (it would build a runtime
    inside the throwaway home), so run the venv's *base* interpreter with the venv's site-packages on
    PYTHONPATH instead. HERMES_PYTHON / HERMES_SITE_PACKAGES override the discovery.
    """
    found = []
    for venv in sorted(AGENT.parent.glob("installs/*/environments/*/venv")):
        home = next((ln.split("=", 1)[1].strip() for ln in (venv / "pyvenv.cfg").read_text().splitlines() if ln.startswith("home")), "")
        found.append((str(Path(home) / "python.exe"), str(venv / "Lib" / "site-packages")))
    if os.environ.get("HERMES_PYTHON"):
        found.insert(0, (os.environ["HERMES_PYTHON"], os.environ.get("HERMES_SITE_PACKAGES", "")))
    for py, site in found:
        probe = subprocess.run([py, "-c", "import ruamel.yaml, fastapi, uvicorn"], capture_output=True,
                               env={**os.environ, "PYTHONPATH": site})
        if probe.returncode == 0:
            return py, site
    return None


HOST = _host_runtime() if (AGENT / "hermes_cli" / "web_server.py").is_file() else None
pytestmark = pytest.mark.skipif(HOST is None, reason="no Hermes checkout / interpreter with host dependencies")
TOKEN = "fixture-session-token-not-a-secret"


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _get(base, path, token: str | None = TOKEN):
    req = urllib.request.Request(base + path, headers={"X-Hermes-Session-Token": token} if token else {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


@contextlib.contextmanager
def launch(root, token=TOKEN, fixture=FIXTURE):
    """One disposable host dashboard: own HERMES_HOME, own token, own loopback port."""
    home = root / "home"
    plug = home / "plugins" / "tokenscope"
    plug.mkdir(parents=True)
    shutil.copytree(DASHBOARD, plug / "dashboard", ignore=shutil.ignore_patterns("__pycache__"))
    (home / "config.yaml").write_text("plugins:\n  enabled:\n    - tokenscope\n", encoding="utf-8")
    make_ledger(home, fixture)
    port = _free_port()
    keep = ("SystemRoot", "SYSTEMROOT", "PATH", "PATHEXT", "COMSPEC", "TEMP", "TMP", "LOCALAPPDATA", "APPDATA")
    env = {k: v for k, v in os.environ.items() if k in keep}
    env.update(HERMES_HOME=str(home), HOME=str(root), USERPROFILE=str(root), HERMES_DASHBOARD_SESSION_TOKEN=token,
               PYTHONPATH=os.pathsep.join([HOST[1], str(AGENT), str(REPO)]), PYTHONIOENCODING="utf-8", HERMES_ENABLE_PROJECT_PLUGINS="0",
               HERMES_DISABLE_LAZY_INSTALLS="1")  # host flag: no relaunch / dependency build in the throwaway home
    # uvicorn on the host's ASGI app directly (routes and plugin mounts exist at import): start_server() would
    # relaunch into a per-home runtime build, and the standalone lifespan imports the CLI bootstrap.
    code = f"import uvicorn, hermes_cli.web_server as w; uvicorn.run(w.app, host='127.0.0.1', port={port}, log_level='warning', lifespan='off')"
    log = open(root / "server.log", "wb")
    proc = subprocess.Popen([HOST[0], "-c", code], cwd=root, env=env, stdout=log, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(120):
            if proc.poll() is not None:
                pytest.fail("dashboard exited early:\n" + (root / "server.log").read_text(errors="replace")[-2000:])
            try:
                if _get(base, "/api/status", None)[0] == 200:
                    break
            except OSError:
                pass
            time.sleep(0.5)
        else:
            pytest.fail("dashboard did not start")
        yield {"base": base, "home": home, "root": root, "port": port, "proc": proc, "env": env, "token": token}
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()


@pytest.fixture(scope="module")
def dashboard(tmp_path_factory):
    with launch(tmp_path_factory.mktemp("hermes-isolated")) as d:
        yield d


@pytest.fixture(scope="module")
def complete_dashboard(tmp_path_factory):
    """Every request reports usage, so the composition bar is legitimately drawn."""
    with launch(tmp_path_factory.mktemp("hermes-complete"), fixture=FIXTURE_COMPLETE) as d:
        yield d


@pytest.fixture(scope="module")
def edge_dashboard(tmp_path_factory):
    with launch(tmp_path_factory.mktemp("hermes-edge"), fixture=FIXTURE_EDGE) as d:
        yield d


def test_manifest_is_discovered_with_the_host_contract(dashboard):
    code, body = _get(dashboard["base"], "/api/dashboard/plugins")
    assert code == 200
    p = next(x for x in json.loads(body) if x["name"] == "tokenscope")
    assert p["has_api"] is True and p["source"] == "user" and p["tab"]["path"] == "/tokenscope"
    assert p["entry"] == "dist/index.js" and p["css"] == "dist/style.css"


def test_assets_are_served(dashboard):
    for path, marker in (("/dashboard-plugins/tokenscope/dist/index.js", b"__HERMES_PLUGIN_SDK__"),
                         ("/dashboard-plugins/tokenscope/dist/style.css", b".ts-page")):
        code, body = _get(dashboard["base"], path, None)
        assert code == 200 and marker in body


def test_summary_requires_authentication(dashboard):
    assert _get(dashboard["base"], "/api/plugins/tokenscope/summary", None)[0] == 401
    assert _get(dashboard["base"], "/api/plugins/tokenscope/summary", "wrong")[0] == 401


def test_authenticated_summary_reads_profile_local_ledger(dashboard):
    code, body = _get(dashboard["base"], "/api/plugins/tokenscope/summary")
    assert code == 200
    data = json.loads(body)
    assert data["status"] == "ok" and data["summary"]["requests"] == 18
    assert str(dashboard["home"]) not in body.decode()  # no filesystem paths in the payload


def test_untrusted_input_cannot_steer_the_ledger(dashboard):
    base = dashboard["base"]
    for suffix in ("?db=C:/Windows/win.ini", "?path=../../x", "?profile=../../elsewhere", "?task_id=../../x"):
        code, body = _get(base, "/api/plugins/tokenscope/summary" + suffix)
        assert code in (200, 400, 404, 422), suffix
        if code == 200:
            assert json.loads(body)["ledger"] == "tokenscope/ledger.sqlite3"
    for method in ("POST", "PUT", "DELETE"):
        req = urllib.request.Request(base + "/api/plugins/tokenscope/summary", method=method, data=b"{}",
                                     headers={"X-Hermes-Session-Token": TOKEN})
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=10)
        assert e.value.code in (404, 405)


def test_missing_ledger_is_reported_and_not_created(dashboard):
    ledger_dir = dashboard["home"] / "tokenscope"
    hold = dashboard["home"] / "tokenscope.held"
    ledger_dir.rename(hold)
    try:
        code, body = _get(dashboard["base"], "/api/plugins/tokenscope/summary")
        assert code == 200 and json.loads(body)["status"] == "missing"
        assert not ledger_dir.exists()
    finally:
        hold.rename(ledger_dir)


def _ledger_bytes(home):
    return (home / "tokenscope" / "ledger.sqlite3").read_bytes()


def test_two_simultaneous_dashboards_stay_isolated(tmp_path):
    """Two live hosts, two profiles, two tokens: each answers only from its own HERMES_HOME, and no request
    value (``profile``, ``home``, the other profile's path or name) moves a read to the other ledger."""
    with launch(tmp_path / "a", "token-a-not-a-secret", FIXTURE) as a, launch(tmp_path / "b", "token-b-not-a-secret", FIXTURE_EDGE) as b:
        assert a["port"] != b["port"] and a["home"] != b["home"]
        want = {"a": 18, "b": 8}
        before = {n: _ledger_bytes(d["home"]) for n, d in (("a", a), ("b", b))}
        for _ in range(2):  # interleaved, so a shared cache or global would show
            for name, d, other in (("a", a, b), ("b", b, a)):
                code, body = _get(d["base"], "/api/plugins/tokenscope/summary", d["token"])
                data = json.loads(body)
                assert code == 200 and data["status"] == "ok" and data["summary"]["requests"] == want[name], name
                assert {t.get("task_id") for t in data["summary"]["tasks"]} & {"billing-refactor", "all-zero"} == \
                    ({"billing-refactor"} if name == "a" else {"all-zero"})
                # the other dashboard's token is not valid here
                assert _get(d["base"], "/api/plugins/tokenscope/summary", other["token"])[0] == 401
                assert _get(d["base"], "/api/plugins/tokenscope/summary", None)[0] == 401
        # injected selectors, aimed at the other profile, change nothing
        for name, d, other in (("a", a, b), ("b", b, a)):
            for q in (f"?profile={other['home'].parent.name}", f"?profile={other['home']}", f"?home={other['home']}",
                      f"?db={other['home']}/tokenscope/ledger.sqlite3", "?profile=default&profile=../x"):
                code, body = _get(d["base"], "/api/plugins/tokenscope/summary" + q, d["token"])
                assert code in (200, 400, 404, 422), q
                if code == 200:
                    data = json.loads(body)
                    assert data["summary"]["requests"] == want[name] and data["ledger"] == "tokenscope/ledger.sqlite3", q
                    assert str(other["home"]) not in body.decode()
        # the ledgers themselves were not written to by any of this (WAL sidecars aside)
        assert {n: _ledger_bytes(d["home"]) for n, d in (("a", a), ("b", b))} == before


def test_read_sidecars_are_bounded_and_do_not_weaken_reads(dashboard):
    """Measures what a GET leaves next to the ledger: only the SQLite WAL sidecars, stable across repeated reads."""
    d = dashboard["home"] / "tokenscope"
    for _ in range(3):
        assert json.loads(_get(dashboard["base"], "/api/plugins/tokenscope/summary")[1])["status"] == "ok"
    first = {p.name: p.stat().st_size for p in d.iterdir()}
    for _ in range(3):
        _get(dashboard["base"], "/api/plugins/tokenscope/summary")
    assert {p.name: p.stat().st_size for p in d.iterdir()} == first
    assert set(first) <= {"ledger.sqlite3", "ledger.sqlite3-shm", "ledger.sqlite3-wal"}
    print("sidecar sizes after repeated GETs:", first)
