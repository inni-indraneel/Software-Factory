"""Agents must work in the run's workspace, never in the folder the factory runs from."""

import json
import os
import stat
from pathlib import Path

from factory.agents import OpencodeRunner
from factory.config import Config
from factory.pipeline import Pipeline
from factory.store import RunStore

from .conftest import FakeRunner, _git, implement_ok, plan_ok, review_pass, write_tests

# Stands in for `opencode run`: reports $PWD, its real working directory and its --dir value.
FAKE_OPENCODE = """#!/bin/sh
dir=""
while [ $# -gt 0 ]; do
  if [ "$1" = "--dir" ]; then dir="$2"; fi
  shift
done
printf '{"type":"text","sessionID":"ses_x","part":{"text":"PWD=%s CWD=%s DIR=%s"}}\\n' \
  "$PWD" "$(pwd -P)" "$dir"
"""


def test_opencode_runs_in_the_workspace_even_when_pwd_points_elsewhere(tmp_path, monkeypatch):
    fake = tmp_path / "opencode"
    fake.write_text(FAKE_OPENCODE)
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    factory_dir = tmp_path / "factory"
    workspace = tmp_path / "runs" / "RUN-001" / "workspace"
    factory_dir.mkdir()
    workspace.mkdir(parents=True)
    # The bug: the factory's own $PWD leaked into the agent, and opencode followed $PWD.
    monkeypatch.setenv("PWD", str(factory_dir))

    runner = OpencodeRunner(Config(opencode_bin=str(fake), runs_dir=str(tmp_path / "runs"),
                                   env_file=str(tmp_path / "no-env")))
    result = runner.run("implementer", "build it", workspace)

    ws = str(workspace.resolve())
    assert result.ok, result.error
    assert result.text == f"PWD={ws} CWD={ws} DIR={ws}"


def test_command_and_env_name_the_workspace(tmp_path):
    runner = OpencodeRunner(Config(opencode_bin="oc", model="ollama/m",
                                   env_file=str(tmp_path / "no-env")))
    ws = tmp_path / "ws"
    assert runner.command("hi", workdir=ws)[-3:] == ["--dir", str(ws.resolve()), "hi"]
    assert runner.env_for("ollama/m", ws)["PWD"] == str(ws.resolve())
    assert "--dir" not in runner.command("hi")  # old callers are unchanged


def test_agent_writing_outside_the_workspace_is_reported(config, target_repo, tmp_path):
    factory_dir = tmp_path / "factory-checkout"
    factory_dir.mkdir()
    _git(factory_dir, "init", "-q")

    def implement_in_wrong_place(workdir, prompt, n):
        (factory_dir / "stray.js").write_text("// written in the wrong folder\n")
        return implement_ok(workdir, prompt, n)

    store = RunStore(config.runs_dir)
    runner = FakeRunner(planner=plan_ok, tester=write_tests,
                        implementer=implement_in_wrong_place, reviewer=review_pass)
    run = Pipeline(store, config, runner, guard_dirs=[factory_dir]).execute(
        store.create("Add mul", str(target_repo)))

    gate = next(g for g in run.gates if g["name"] == "outside-workspace")
    assert not gate["passed"] and not gate["blocking"]
    assert "stray.js" in gate["detail"]
    events = [json.loads(line) for line in
              (Path(config.runs_dir) / run.id / "events.jsonl").read_text().splitlines()]
    assert any(e["type"] == "outside_workspace" and e["role"] == "implementer" for e in events)
    assert run.status == "done"  # a warning, not a block: the workspace work itself is fine


def test_no_warning_when_agents_stay_in_the_workspace(config, target_repo, tmp_path):
    factory_dir = tmp_path / "factory-checkout"
    factory_dir.mkdir()
    _git(factory_dir, "init", "-q")
    store = RunStore(config.runs_dir)
    runner = FakeRunner(planner=plan_ok, tester=write_tests, implementer=implement_ok,
                        reviewer=review_pass)
    run = Pipeline(store, config, runner, guard_dirs=[factory_dir]).execute(
        store.create("Add mul", str(target_repo)))
    assert run.status == "done"
    assert all(g["name"] != "outside-workspace" for g in run.gates)
    assert os.listdir(factory_dir) == [".git"]
