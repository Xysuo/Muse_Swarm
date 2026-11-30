"""Every registered CLI command must leave the top-level dispatcher."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from pathlib import Path

from muse_swarm.cli import build_parser, main
from muse_swarm.state import StateStore
from tests.fakes import FakeGraph

TOP_HELP = "单台 Muse VM 的 Teams 频道协同底座"
TEAM = "team-a"
CHANNEL = "chan-a"


def _tokens_for(action: argparse.Action) -> list[str]:
    if isinstance(action, (argparse._StoreTrueAction, argparse._StoreFalseAction)) or action.nargs == 0:
        count = 0
    elif isinstance(action.nargs, int):
        count = action.nargs
    else:
        count = 1
    values = ["value"] * count
    if action.option_strings:
        return [action.option_strings[0], *values]
    return values


def _positional_required(action: argparse.Action) -> bool:
    return action.nargs not in ("?", "*", argparse.REMAINDER)


def registered_leaves(parser: argparse.ArgumentParser) -> list[list[str]]:
    """One complete argv for every command argparse actually registered."""
    found: list[list[str]] = []

    def walk(node: argparse.ArgumentParser, prefix: list[str]) -> None:
        subparsers = None
        taken: set[int] = set()
        tokens: list[str] = []
        for group in node._mutually_exclusive_groups:
            if not group.required:
                continue
            action = group._group_actions[0]
            tokens.extend(_tokens_for(action))
            taken.add(id(action))
        for action in node._actions:
            if isinstance(action, argparse._SubParsersAction):
                subparsers = action
                continue
            if isinstance(action, argparse._HelpAction) or id(action) in taken:
                continue
            if action.option_strings:
                if action.required:
                    tokens.extend(_tokens_for(action))
                continue
            if _positional_required(action):
                tokens.extend(_tokens_for(action))
        if subparsers is None:
            found.append(prefix + tokens)
            return
        for name, child in subparsers.choices.items():
            walk(child, prefix + tokens + [name])

    walk(parser, [])
    return found


def _write_runtime(tmp_path: Path) -> Path:
    config = tmp_path / "config.json"
    config.write_text(
        json.dumps(
            {
                "client_id": "client",
                "tenant_id": "tenant",
                "channels": [{"team_id": TEAM, "channel_id": CHANNEL}],
            }
        ),
        encoding="utf-8",
    )
    data = tmp_path / "var"
    store = StateStore(data / "state" / "state.json")
    store.data["self_id"] = "muse-leader"
    store.data["self_name"] = "组长"
    store.set_role(TEAM, CHANNEL, "leader")
    store.upsert_roster(TEAM, CHANNEL, "muse-leader", "组长", "leader")
    store.upsert_roster(TEAM, CHANNEL, "muse-dev", "开发", "")
    store.save()
    return config


def _use_runtime(monkeypatch, tmp_path: Path) -> FakeGraph:
    config = _write_runtime(tmp_path)
    monkeypatch.setenv("MUSE_CONFIG", str(config))
    monkeypatch.setenv("MUSE_DATA_DIR", str(tmp_path / "var"))
    for name in ("MUSE_TEAM_ID", "MUSE_CHANNEL_ID", "MUSE_CLIENT_ID", "MUSE_TENANT_ID", "MUSE_OWNERS"):
        monkeypatch.delenv(name, raising=False)
    graph = FakeGraph()

    class DummyAuth:
        def __init__(self, settings) -> None:
            self.settings = settings

    monkeypatch.setattr("muse_swarm.cli.Authenticator", DummyAuth)
    monkeypatch.setattr("muse_swarm.cli._graph", lambda settings, auth: graph)

    class Ready:
        lines = ["[通过] 已分发"]
        failures: list[str] = []

    monkeypatch.setattr("muse_swarm.cli.run_checks", lambda: Ready())
    monkeypatch.setattr("muse_swarm.cli.login", lambda: 0)
    monkeypatch.setattr("muse_swarm.cli.list_teams", lambda: 0)
    monkeypatch.setattr("muse_swarm.cli.run_daemon", lambda: 0)
    return graph


def test_every_registered_command_is_dispatched(tmp_path, monkeypatch, capsys):
    graph = _use_runtime(monkeypatch, tmp_path)
    leaves = registered_leaves(build_parser())
    joined = {" ".join(argv) for argv in leaves}
    assert joined == {
        "check",
        "login",
        "teams",
        "run",
        "discord",
        "discord-apply",
        "discord-list",
        "discord-authors",
        "inbox",
        "roster",
        "standup",
        "role list",
        "role assign value value",
        "task show",
        "task split value",
        "task assign value value --to value",
        "task ack value value",
        "task progress value value --text value",
        "task blocked value value --reason value --need value",
        "task request value value --to value --text value",
        "task report value value --text value",
        "task refuse value value --reason value",
        "task review value value --text value",
        "task deliver value --text value",
        "task close value",
        "upload value",
        "send --reply value --text value",
        "resync",
        "debug-message value",
        "channels list",
        "channels add value value",
        "channels remove value value",
    }

    for argv in leaves:
        _write_runtime(tmp_path)
        capsys.readouterr()
        code = main(argv)
        captured = capsys.readouterr()
        combined = captured.out + captured.err
        assert code != 2, argv
        assert TOP_HELP not in combined, argv
        assert "usage: muse-swarm [-h]" not in combined, argv
    assert graph.posts or graph.sent


def test_role_list_and_assign_from_cli_main(tmp_path, monkeypatch, capsys):
    graph = _use_runtime(monkeypatch, tmp_path)
    assert main(["role", "list"]) == 0
    listed = capsys.readouterr().out
    assert "muse-dev" in listed
    assert "role=-" in listed
    assert TOP_HELP not in listed

    code = main(["role", "assign", "开发", "developer", "--specialty", "实现接口"])
    assigned = capsys.readouterr()
    assert code == 0, assigned.err
    assert "已分配 开发 role=developer" in assigned.out
    assert TOP_HELP not in assigned.out
    assert graph.posts
    html = graph.posts[-1]["html"]
    assert "kind=role" in html
    assert "role=developer" in html
    assert "muse-dev" in html
    assert "实现接口" in html

    assert main(["role", "list"]) == 0
    again = capsys.readouterr().out
    assert "muse-dev 开发 role=developer" in again
    assert "专长：实现接口" in again
    store = StateStore(tmp_path / "var" / "state" / "state.json")
    roles = {person["id"]: person.get("role") for person in store.roster_of(TEAM, CHANNEL)}
    assert roles["muse-dev"] == "developer"


def test_muse_sh_role_list_uses_the_role_handler(tmp_path):
    config = _write_runtime(tmp_path)
    env = os.environ.copy()
    env["MUSE_CONFIG"] = str(config)
    env["MUSE_DATA_DIR"] = str(tmp_path / "var")
    for name in ("MUSE_TEAM_ID", "MUSE_CHANNEL_ID", "MUSE_CLIENT_ID", "MUSE_TENANT_ID", "MUSE_OWNERS"):
        env.pop(name, None)
    result = subprocess.run(
        ["bash", "scripts/muse.sh", "role", "list"],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    combined = result.stdout + result.stderr
    assert result.returncode == 0, combined
    assert "muse-dev" in result.stdout
    assert TOP_HELP not in combined
    assert "usage: muse-swarm [-h]" not in combined
