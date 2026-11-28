import os
import signal
import subprocess
from pathlib import Path

import pytest

from muse_swarm.instance import InstanceLock

ROOT = Path(__file__).resolve().parents[1]


def test_second_acquire_is_rejected(tmp_path):
    first = InstanceLock(tmp_path / "muse.lock")
    first.acquire()
    second = InstanceLock(tmp_path / "muse.lock")
    with pytest.raises(SystemExit, match="muse_swarm"):
        second.acquire()


def test_shell_status_and_stop_ignore_a_foreign_pid(tmp_path):
    proc = subprocess.Popen(["sleep", "30"])
    pidfile = tmp_path / "muse.pid"
    pidfile.write_text(str(proc.pid), encoding="utf-8")
    env = os.environ.copy()
    env["MUSE_PIDFILE"] = str(pidfile)
    try:
        status = subprocess.run(
            ["bash", "scripts/muse.sh", "status"],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert "未运行" in status.stdout
        assert "运行中" not in status.stdout
        stop = subprocess.run(
            ["bash", "scripts/muse.sh", "stop"],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.poll() is None
        assert "未在运行" in stop.stdout
    finally:
        if proc.poll() is None:
            proc.send_signal(signal.SIGTERM)
            proc.wait(timeout=5)
