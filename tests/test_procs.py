import os
import shlex
import sys
import time

import pytest

from factory import gates, procs
from factory.agents import OpencodeRunner
from factory.config import Config


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def wait_dead(pid: int, timeout: float = 5.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if not alive(pid):
            return True
        time.sleep(0.05)
    return False


def test_background_children_are_stopped_when_the_command_ends(tmp_path):
    result = procs.run("sleep 60 & echo $!", shell=True, cwd=tmp_path, timeout=10)
    assert result.returncode == 0 and not result.timed_out
    assert wait_dead(int(result.stdout.strip()))


def test_timeout_stops_the_whole_group(tmp_path):
    pidfile = tmp_path / "child.pid"
    start = time.monotonic()
    result = procs.run(f"sleep 60 & echo $! > {pidfile}; sleep 60", shell=True, cwd=tmp_path,
                       timeout=0.5)
    assert result.timed_out and result.returncode is None
    assert time.monotonic() - start < 8
    assert wait_dead(int(pidfile.read_text()))


def test_term_is_tried_before_kill(tmp_path):
    marker = tmp_path / "cleaned"
    # A process that tidies up on TERM, like a test runner closing its server.
    script = f"trap 'touch {marker}; exit 0' TERM; sleep 60 & wait"
    procs.run(["sh", "-c", script], cwd=tmp_path, timeout=0.5)
    assert marker.exists()


def test_gate_timeout_leaves_no_test_processes(tmp_path):
    pidfile = tmp_path / "server.pid"
    gate = gates.command_gate("tests", f"sleep 60 & echo $! > {pidfile}; sleep 60", tmp_path, 1)
    assert not gate.passed and "timed out" in gate.detail
    assert wait_dead(int(pidfile.read_text()))


@pytest.fixture
def fake_opencode(tmp_path):
    """Stands in for opencode: starts a 'dev server' and then hangs."""
    script = tmp_path / "fake-opencode"
    pidfile = tmp_path / "agent-child.pid"
    script.write_text(f"#!/bin/sh\nsleep 120 &\necho $! > {shlex.quote(str(pidfile))}\nsleep 120\n")
    script.chmod(0o755)
    return script, pidfile


def test_agent_timeout_stops_what_the_agent_started(tmp_path, fake_opencode, config):
    script, pidfile = fake_opencode
    cfg = Config(opencode_bin=str(script), step_timeout_s=1, runs_dir=config.runs_dir,
                 env_file=str(tmp_path / "none.env"))
    result = OpencodeRunner(cfg).run("implementer", "build it", tmp_path)
    assert not result.ok and "timed out" in result.error
    assert wait_dead(int(pidfile.read_text()))


def test_missing_binary_is_reported(tmp_path, config):
    cfg = Config(opencode_bin=str(tmp_path / "nope"), runs_dir=config.runs_dir,
                 env_file=str(tmp_path / "none.env"))
    result = OpencodeRunner(cfg).run("planner", "plan", tmp_path)
    assert not result.ok and "not found" in result.error


def test_python_used_for_the_tests_is_real():
    assert os.path.exists(sys.executable)


def test_the_child_is_told_its_real_working_directory(tmp_path, monkeypatch):
    """The factory's own PWD used to leak into agents, which then believed they were in the
    factory's repo and wandered (and wrote) outside their workspace."""
    monkeypatch.setenv("PWD", "/somewhere/else/entirely")
    work = tmp_path / "workspace"
    work.mkdir()
    result = procs.run(["/usr/bin/env"], cwd=work, timeout=10)
    assert f"PWD={work}" in result.stdout.splitlines()
    assert "/somewhere/else/entirely" not in result.stdout

    explicit = procs.run(["/usr/bin/env"], cwd=work, timeout=10, env={"PWD": "/stale", "A": "1"})
    assert f"PWD={work}" in explicit.stdout.splitlines() and "A=1" in explicit.stdout.splitlines()


def test_agents_run_with_the_workspace_as_pwd(tmp_path, config, monkeypatch):
    monkeypatch.setenv("PWD", "/the/factory/repo")
    script = tmp_path / "fake-opencode"
    event = '{"type":"text","part":{"type":"text","text":"cwd is ${PWD}"}}'
    script.write_text(f"#!/bin/sh\necho '{event}' | sed \"s#\\${{PWD}}#$PWD#\"\n")
    script.chmod(0o755)
    work = tmp_path / "ws"
    work.mkdir()
    cfg = Config(opencode_bin=str(script), runs_dir=config.runs_dir,
                 env_file=str(tmp_path / "none.env"))
    result = OpencodeRunner(cfg).run("planner", "where am I", work)
    assert result.text == f"cwd is {work}", result.text
