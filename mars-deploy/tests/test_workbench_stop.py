"""The packaged launcher stops only workbenches from its own installation."""
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

ROOT = Path(__file__).resolve().parents[2]
HTTP = build_opener(ProxyHandler({}))


@contextmanager
def workbench(root):
    deploy = root / "code/mars-deploy"
    runner = deploy / "install/run.py"
    runner.parent.mkdir(parents=True)
    shutil.copyfile(ROOT / "mars-deploy/install/run.py", runner)
    core = root / "code/mars-core/mars"
    core.mkdir(parents=True)
    for name in ("__init__.py", "osutil.py"):
        shutil.copyfile(ROOT / "mars-core/mars" / name, core / name)
    app = root / "code/mars-app/server/mars_app"
    app.mkdir(parents=True)
    shutil.copyfile(ROOT / "mars-app/server/mars_app/__init__.py", app / "__init__.py")
    (app / "main.py").write_text(
        "from fastapi import FastAPI\n"
        "app = FastAPI()\n"
        "@app.get('/')\n"
        "def health(): return 'ready'\n"
    )
    local = deploy / "local"
    local.mkdir()
    (local / "paths.json").write_text(json.dumps({"venv_python": sys.executable, "node": "node", "codingagent_cjs": "stub"}))
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    url = f"http://127.0.0.1:{port}/"
    cmd = [sys.executable, "-X", "utf8", "-I", str(runner)]
    child = subprocess.Popen([*cmd, "app"], env={**os.environ, "MARS_APP_PORT": str(port)}, stdout=subprocess.DEVNULL)
    try:
        for _ in range(150):
            assert child.poll() is None
            try:
                with HTTP.open(url, timeout=0.5) as response:
                    assert json.load(response) == "ready"
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise AssertionError("workbench did not start")
        yield cmd, child, url, local
    finally:
        if child.poll() is None:
            subprocess.run([*cmd, "stop"], timeout=25, check=True)
        child.wait(timeout=5)


def test_stop_releases_only_its_own_server_and_accepts_repeats(tmp_path):
    with workbench(tmp_path / "工作台 A") as (cmd, process, url, local), workbench(tmp_path / "工作台 B") as (_, other, other_url, _):
        (local / "workbench-old.active").touch()  # an interrupted prior launch
        subprocess.run([*cmd, "stop"], timeout=25, check=True)
        assert process.wait(timeout=5) == 0
        assert not list(local.glob("workbench-*.active"))
        with socket.socket() as probe:
            assert probe.connect_ex(("127.0.0.1", int(url.split(":")[-1].strip("/")))) != 0
        subprocess.run([*cmd, "stop"], timeout=5, check=True)
        assert other.poll() is None
        with HTTP.open(other_url, timeout=3) as response:
            assert json.load(response) == "ready"
