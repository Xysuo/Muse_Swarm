"""Muse hook watch script, using a fake HATCH_HOOK_RUNTIME."""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

from muse_swarm.config import ChannelRef, Settings
from muse_swarm.selfcheck import run_checks

ROOT = Path(__file__).resolve().parents[1]
WATCH = ROOT / "scripts" / "hooks" / "muse-swarm-watch.sh"
WARM = ROOT / "scripts" / "hooks" / "muse-swarm-warm-wait.sh"
RUNTIME = """# Fake Muse hook runtime.
log() { printf 'LOG %s\\n' "$*" >> "$TRACE_CALLS"; }
silent() { printf 'SILENT %s\\n' "$*" >> "$TRACE_CALLS"; }
wake() { printf 'WAKE %s %s\\n' "$1" "$2" >> "$TRACE_CALLS"; }
"""


def _write_event(inbox: Path, event_id: str, kind: str, text: str = "hi") -> None:
    folder = inbox / "team-a" / "chan-a" / "task"
    folder.mkdir(parents=True, exist_ok=True)
    payload = {
        "id": event_id,
        "kind": kind,
        "team_id": "team-a",
        "channel_id": "chan-a",
        "task_id": "task",
        "text": text,
        "acked": False,
    }
    (folder / f"{event_id}.json").write_text(json.dumps(payload), encoding="utf-8")


def _prepare(tmp_path: Path) -> tuple[dict[str, str], Path]:
    data = tmp_path / "var"
    state = tmp_path / "state"
    data.mkdir()
    state.mkdir()
    (data / "daemon-heartbeat").touch()
    calls = tmp_path / "calls.log"
    calls.write_text("", encoding="utf-8")
    runtime = tmp_path / "runtime.sh"
    runtime.write_text(RUNTIME, encoding="utf-8")
    env = os.environ.copy()
    env.update(
        {
            "MUSE_DATA_DIR": str(data),
            "MUSE_HOOK_STATE_DIR": str(state),
            "MUSE_HOOK_STATE": str(state),
            "HATCH_HOOK_RUNTIME": str(runtime),
            "HATCH_HOOK_DRY_RUN": "0",
            "TRACE_CALLS": str(calls),
            "MUSE_DAEMON_STALE_SECONDS": "90",
            "MUSE_CLAIM_STALE_SECONDS": "600",
            "MUSE_DAEMON_START": "false",
        }
    )
    return env, calls


def _run(env: dict[str, str]) -> str:
    result = subprocess.run(
        ["bash", str(WATCH)],
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    return Path(env["TRACE_CALLS"]).read_text(encoding="utf-8")


def _write_warm(state: Path, *, age: int = 0, until: int = 1800) -> None:
    now = int(time.time())
    payload = {
        "since": now - 30,
        "activity": now,
        "heartbeat": now - age,
        "until": now + until,
    }
    (state / "muse-swarm-warm.json").write_text(json.dumps(payload), encoding="utf-8")


def test_unacked_event_wakes_without_token(tmp_path):
    env, _calls = _prepare(tmp_path)
    secret = "https://hooks.example/wake-secret-token"
    _write_event(tmp_path / "var" / "inbox", "e1", "mention", text=f"Bearer {secret}")
    trace = _run(env)
    assert "WAKE muse_swarm_inbox " in trace
    payload = json.loads(trace.split("WAKE muse_swarm_inbox ", 1)[1].strip())
    assert payload["count"] == 1
    assert payload["kinds"] == {"mention": 1}
    assert payload["channels"] == ["team-a/chan-a"]
    pending = json.loads((tmp_path / "state" / "muse-swarm-pending.json").read_text(encoding="utf-8"))
    assert pending["events"][0]["id"] == "e1"
    assert secret not in trace
    assert secret not in json.dumps(pending)


def test_no_events_is_silent(tmp_path):
    env, _calls = _prepare(tmp_path)
    trace = _run(env)
    assert trace.startswith("SILENT ")
    assert "WAKE" not in trace
    assert not (tmp_path / "state" / "muse-swarm-pending.json").exists()


def test_warm_worker_suppresses_wake_and_stale_marker_rearms(tmp_path):
    env, calls = _prepare(tmp_path)
    _write_event(tmp_path / "var" / "inbox", "e1", "assign_roles")
    _write_warm(tmp_path / "state")
    trace = _run(env)
    assert "WAKE" not in trace
    assert "warm worker on duty" in trace
    assert (tmp_path / "state" / "muse-swarm-pending.json").is_file()

    calls.write_text("", encoding="utf-8")
    _write_warm(tmp_path / "state", age=120)
    trace = _run(env)
    assert "WAKE muse_swarm_inbox " in trace


def test_overlapping_run_does_nothing(tmp_path):
    import fcntl

    env, _calls = _prepare(tmp_path)
    _write_event(tmp_path / "var" / "inbox", "e1", "mention")
    lock_path = tmp_path / "state" / "muse-swarm-watch.lock"
    with lock_path.open("w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        trace = _run(env)
    assert trace.strip() == ""
    assert not (tmp_path / "state" / "muse-swarm-pending.json").exists()


def test_stale_claim_returns_to_pending_unless_a_batch_is_waiting(tmp_path):
    env, calls = _prepare(tmp_path)
    env["MUSE_CLAIM_STALE_SECONDS"] = "0"
    state = tmp_path / "state"
    processing = {
        "events": [
            {"id": "old", "kind": "timeout", "team_id": "team-a", "channel_id": "chan-a", "task_id": "task"}
        ]
    }
    (state / "muse-swarm-processing.json").write_text(json.dumps(processing), encoding="utf-8")
    trace = _run(env)
    assert "WAKE muse_swarm_inbox " in trace
    assert not (state / "muse-swarm-processing.json").exists()
    pending = json.loads((state / "muse-swarm-pending.json").read_text(encoding="utf-8"))
    assert pending["events"][0]["id"] == "old"

    calls.write_text("", encoding="utf-8")
    (state / "muse-swarm-processing.json").write_text(json.dumps(processing), encoding="utf-8")
    waiting = {
        "events": [
            {"id": "new", "kind": "mention", "team_id": "team-a", "channel_id": "chan-a", "task_id": "task"}
        ]
    }
    (state / "muse-swarm-pending.json").write_text(json.dumps(waiting), encoding="utf-8")
    trace = _run(env)
    assert "WAKE muse_swarm_inbox " in trace
    assert json.loads(trace.split("WAKE muse_swarm_inbox ", 1)[1])["kinds"] == {"mention": 1}
    assert (state / "muse-swarm-processing.json").is_file()
    kept = json.loads((state / "muse-swarm-pending.json").read_text(encoding="utf-8"))
    assert kept["events"][0]["id"] == "new"


def test_daemon_down_alerts_once_and_recovery_alerts_once(tmp_path):
    env, calls = _prepare(tmp_path)
    (tmp_path / "var" / "daemon-heartbeat").unlink()
    trace = _run(env)
    assert trace.strip() == "WAKE muse_swarm_daemon_down {}"
    calls.write_text("", encoding="utf-8")
    trace = _run(env)
    assert "muse_swarm_daemon_down" not in trace
    assert "WAKE" not in trace
    (tmp_path / "var" / "daemon-heartbeat").touch()
    calls.write_text("", encoding="utf-8")
    trace = _run(env)
    assert trace.strip() == "WAKE muse_swarm_daemon_recovered {}"


def test_warm_wait_reports_new_messages_and_idle(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    env = os.environ.copy()
    env.update(
        {
            "MUSE_HOOK_STATE_DIR": str(state),
            "MUSE_WARM_IDLE": "1",
            "MUSE_WARM_TOTAL": "30",
            "MUSE_WARM_POLL": "1",
        }
    )
    idle = subprocess.run(
        ["bash", str(WARM)],
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=10,
    )
    assert idle.returncode == 0, idle.stderr
    assert idle.stdout.strip() == "IDLE_TIMEOUT"
    assert not (state / "muse-swarm-warm.json").exists()

    env["MUSE_WARM_IDLE"] = "30"
    proc = subprocess.Popen(
        ["bash", str(WARM)],
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    time.sleep(0.4)
    (state / "muse-swarm-pending.json").write_text(
        json.dumps({"events": [{"id": "e2", "kind": "mention", "team_id": "t", "channel_id": "c", "task_id": "task"}]}),
        encoding="utf-8",
    )
    stdout, stderr = proc.communicate(timeout=10)
    assert proc.returncode == 0, stderr
    assert stdout.strip() == "NEW_MESSAGES"
    assert (state / "muse-swarm-warm.json").is_file()


def test_watch_records_a_recent_run(tmp_path):
    env, _calls = _prepare(tmp_path)
    _run(env)
    marker = tmp_path / "state" / "muse-swarm-watch-heartbeat"
    assert marker.is_file()
    assert time.time() - marker.stat().st_mtime < 60


def test_hook_restarts_before_alarm_and_stops_after_the_limit(tmp_path):
    env, calls = _prepare(tmp_path)
    marker = tmp_path / "started"
    env["MUSE_DAEMON_START"] = f"touch {marker}"
    env["MUSE_RESTART_MAX"] = "3"
    env["MUSE_RESTART_WINDOW"] = "300"
    (tmp_path / "var" / "daemon-heartbeat").unlink()
    for _ in range(3):
        marker.unlink(missing_ok=True)
        calls.write_text("", encoding="utf-8")
        trace = _run(env)
        assert "muse_swarm_daemon_down" not in trace
        assert marker.is_file()
    marker.unlink()
    calls.write_text("", encoding="utf-8")
    trace = _run(env)
    assert trace.strip() == "WAKE muse_swarm_daemon_down {}"
    assert not marker.exists()


def test_missing_wake_command_warns_without_failing(tmp_path, monkeypatch):
    class Session:
        def get(self, url, timeout=10):
            class Response:
                status_code = 200

            return Response()

    monkeypatch.setenv("MUSE_HOOK_STATE_DIR", str(tmp_path / "hooks"))
    settings = Settings(
        client_id="client",
        tenant_id="tenant",
        channels=[ChannelRef("team", "channel")],
        data_dir=tmp_path / "var",
        wake_command="",
    )
    result = run_checks(settings, session=Session())
    assert result.failures == []
    warning = next(line for line in result.lines if line.startswith("[警告]"))
    assert "wake_command" in warning
    assert "MUSE_WAKE_COMMAND" in warning
    assert "muse-swarm-watch.sh" in warning

    marker = tmp_path / "hooks" / "muse-swarm-watch-heartbeat"
    marker.parent.mkdir()
    marker.touch()
    fresh = run_checks(settings, session=Session())
    assert fresh.failures == []
    assert any("hook 最近运行过" in line for line in fresh.lines)
    assert not any(line.startswith("[警告]") for line in fresh.lines)

    stale_at = time.time() - 120
    os.utime(marker, (stale_at, stale_at))
    stale = run_checks(settings, session=Session())
    assert any(line.startswith("[警告]") and "wake_command" in line and "hook" in line for line in stale.lines)

    settings.wake_command = "true"
    again = run_checks(settings, session=Session())
    assert again.failures == []
    assert any("已配置 wake_command" in line for line in again.lines)
    assert not any("true" in line for line in again.lines)
    assert not any(line.startswith("[警告]") for line in again.lines)
