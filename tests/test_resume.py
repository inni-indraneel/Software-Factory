import os
import shutil
import stat
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from factory import procs
from factory.pipeline import Pipeline
from factory.server import create_app
from factory.store import RunStore

from .conftest import (
    FakeRunner,
    implement_nothing,
    implement_ok,
    plan_ok,
    review_pass,
    write_tests,
)
from .test_projects import _add_project, _git, impl_mul, plan_mul, remote, write_mul_tests  # noqa: F401


def boom(workdir, prompt, n):
    raise RuntimeError("the factory stopped here")


def roles(**extra):
    return {"planner": plan_ok, "tester": write_tests, "implementer": implement_ok,
            "reviewer": review_pass, **extra}


def first_run(config, repo, **extra):
    store = RunStore(config.runs_dir)
    runner = FakeRunner(**roles(**extra))
    run = Pipeline(store, config, runner).execute(store.create("Add a mul(a, b) function", str(repo)))
    return store, run


def resume(config, store, run, **extra):
    runner = FakeRunner(**roles(**extra))
    run = Pipeline(store, config, runner).resume(store.load(run.id))
    return runner, run


def called(runner):
    return [r for r, _ in runner.calls]


def test_a_workspace_that_already_passes_ships_without_asking_an_agent_for_more(config, target_repo):
    store, run = first_run(config, target_repo, reviewer=boom)  # work done, then it stopped
    assert run.status == "failed" and run.attempt == 1 and run.commit is None

    runner, run = resume(config, store, run)
    assert run.status == "done", run.error
    assert called(runner) == ["reviewer"]  # no planner, test writer or implementer again
    assert run.attempt == 1 and run.commit and run.resumes == 1 and not run.resume_pending
    events = store.events(run.id)
    marker = next(e for e in events if e["type"] == "resume")
    assert marker["from_stage"] == "review" and marker["attempt"] == 1  # where it had stopped
    assert store.load(run.id).failed_at == "review"
    assert events[-1]["type"] == "run_done"
    assert "mul" in subprocess.run(["git", "show", run.branch], cwd=target_repo, capture_output=True,
                                   text=True, check=True).stdout


def test_a_failed_workspace_gets_feedback_and_a_fresh_attempt_budget(config, target_repo):
    store, run = first_run(config, target_repo, implementer=implement_nothing)
    assert run.status == "failed" and run.attempt == config.max_attempts == 2

    runner, run = resume(config, store, run)
    assert run.status == "done", run.error
    assert called(runner) == ["implementer", "reviewer"]  # planner and tests are kept
    assert run.attempt == 3  # numbering continues
    prompt = next(p for r, p in runner.calls if r == "implementer")
    assert "[tests]" in prompt and "attempt 3" in prompt  # told why the workspace failed


def test_a_resume_that_keeps_failing_stops_after_its_own_budget(config, target_repo):
    store, run = first_run(config, target_repo, implementer=implement_nothing)
    runner, run = resume(config, store, run, implementer=implement_nothing)
    assert run.status == "failed" and run.attempt == 4
    assert called(runner).count("implementer") == config.max_attempts  # two more, not unlimited
    assert "more attempts since the resume" in run.error and run.commit is None


def test_resuming_before_any_code_was_written_starts_at_the_implementer(config, target_repo):
    store, run = first_run(config, target_repo, tester=boom)  # died while writing tests
    assert run.attempt == 0 and run.plan

    runner, run = resume(config, store, run)
    assert run.status == "done", run.error
    assert called(runner) == ["tester", "implementer", "reviewer"]  # tests first, no new plan
    assert run.attempt == 1


def test_resume_stops_an_agent_left_running_in_the_workspace(config, target_repo, tmp_path):
    store, run = first_run(config, target_repo, reviewer=boom)
    stale = fake_agent(tmp_path, ["run", "--dir", str(Path(run.workspace).resolve())])
    other = fake_agent(tmp_path, ["run", "--dir", str(tmp_path / "somewhere-else")])
    try:
        assert alive(stale) and alive(other)
        _, run = resume(config, store, run)
        assert run.status == "done", run.error
        assert wait_dead(stale)
        assert alive(other)  # another run's agent is never touched
        assert next(e for e in store.events(run.id) if e["type"] == "resume")["stopped_agents"] == 1
    finally:
        for proc in (stale, other):
            proc.kill()


def test_a_missing_workspace_fails_clearly(config, target_repo):
    store, run = first_run(config, target_repo, reviewer=boom)
    shutil.rmtree(run.workspace)
    runner, run = resume(config, store, run)
    assert run.status == "failed" and "nothing to resume" in run.error and not runner.calls


def test_a_project_run_resumes_and_pushes(config, remote):  # noqa: F811
    app = create_app(config, runner=FakeRunner(planner=plan_mul, tester=write_mul_tests,
                                               implementer=impl_mul, reviewer=boom),
                     start_worker=False)
    client = TestClient(app)
    pid = _add_project(client, remote).json()["id"]
    run_id = client.post(f"/api/projects/{pid}/runs", json={}).json()["id"]
    app.state.worker.drain()
    assert client.get(f"/api/runs/{run_id}").json()["status"] == "failed"

    app.state.worker.pipeline.runner = FakeRunner(planner=plan_mul, tester=write_mul_tests,
                                                  implementer=impl_mul, reviewer=review_pass)
    assert client.post(f"/api/runs/{run_id}/resume").status_code == 200
    app.state.worker.drain()
    run = client.get(f"/api/runs/{run_id}").json()
    assert run["status"] == "done" and run["pushed"] is True, run["error"]
    branches = _git(remote, "for-each-ref", "--format=%(refname)")
    assert f"refs/heads/{run['branch']}" in branches


def test_the_resume_api(config, target_repo):
    runner = FakeRunner(**roles(reviewer=boom))
    app = create_app(config, runner=runner, start_worker=False)
    client = TestClient(app)
    assert "resume" in client.get("/api/health").json()["features"]
    run_id = client.post("/api/runs", json={"repo": str(target_repo),
                                            "request": "Add a mul(a, b) function"}).json()["id"]
    assert client.post(f"/api/runs/{run_id}/resume").status_code == 409  # queued, not failed
    app.state.worker.drain()
    assert client.get(f"/api/runs/{run_id}").json()["status"] == "failed"

    app.state.worker.pipeline.runner = FakeRunner(**roles())
    queued = client.post(f"/api/runs/{run_id}/resume")
    assert queued.status_code == 200 and queued.json()["status"] == "queued"
    assert queued.json()["resume_pending"] is True
    assert client.post(f"/api/runs/{run_id}/resume").status_code == 409  # already queued
    app.state.worker.drain()
    done = client.get(f"/api/runs/{run_id}").json()
    assert done["status"] == "done" and done["resumes"] == 1 and done["resume_pending"] is False
    assert any(e["type"] == "resume_requested" for e in done["events"])
    assert client.post(f"/api/runs/{run_id}/resume").status_code == 409  # done: nothing to resume

    assert client.post("/api/runs/RUN-999/resume").status_code == 404


def test_the_resume_api_refuses_runs_with_nothing_to_resume(config, target_repo):
    app = create_app(config, runner=FakeRunner(**roles(planner=boom)), start_worker=False)
    client = TestClient(app)
    run_id = client.post("/api/runs", json={"repo": str(target_repo), "request": "Add mul"}).json()["id"]
    app.state.worker.drain()  # died while planning: no plan
    res = client.post(f"/api/runs/{run_id}/resume")
    assert res.status_code == 400 and "never finished planning" in res.text

    run = app.state.store.load(run_id)
    run.plan = {"summary": "x"}
    shutil.rmtree(run.workspace)
    app.state.store.save(run)
    res = client.post(f"/api/runs/{run_id}/resume")
    assert res.status_code == 400 and "workspace is gone" in res.text


def test_a_queued_resume_survives_a_restart(config, target_repo):
    app = create_app(config, runner=FakeRunner(**roles(reviewer=boom)), start_worker=False)
    client = TestClient(app)
    run_id = client.post("/api/runs", json={"repo": str(target_repo), "request": "Add mul"}).json()["id"]
    app.state.worker.drain()
    client.post(f"/api/runs/{run_id}/resume")  # queued, then the factory restarts before it runs

    again = create_app(config, runner=FakeRunner(**roles()), start_worker=False)
    again.state.worker.drain()  # recover() re-queued it, and it resumes instead of starting over
    run = TestClient(again).get(f"/api/runs/{run_id}").json()
    assert run["status"] == "done" and run["resumes"] == 1 and run["attempt"] == 1


# -- stop_agents_in -------------------------------------------------------------------------------

def fake_agent(tmp_path: Path, args: list[str], cwd: Path | None = None) -> subprocess.Popen:
    """A process that looks like `opencode run ...` and just sleeps."""
    script = tmp_path / "bin" / "opencode"
    if not script.exists():
        script.parent.mkdir(exist_ok=True)
        script.write_text("#!/bin/sh\nsleep 60\n")
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return subprocess.Popen([str(script), *args], cwd=cwd, start_new_session=True)


def alive(proc: subprocess.Popen) -> bool:
    return proc.poll() is None


def wait_dead(proc: subprocess.Popen, timeout: float = 8.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if proc.poll() is not None:
            return True
        time.sleep(0.05)
    return False


def test_stop_agents_in_only_touches_opencode_processes_for_that_directory(tmp_path):
    ws, elsewhere = tmp_path / "ws", tmp_path / "elsewhere"
    ws.mkdir()
    elsewhere.mkdir()
    mine = fake_agent(tmp_path, ["run", "--dir", str(ws.resolve())])
    other = fake_agent(tmp_path, ["run", "--dir", str(elsewhere.resolve())])
    not_an_agent = subprocess.Popen(["sh", "-c", "sleep 60", "--dir", str(ws.resolve())],
                                    start_new_session=True)
    try:
        assert procs.stop_agents_in(ws) == 1
        assert wait_dead(mine)
        assert alive(other) and alive(not_an_agent)
        assert procs.stop_agents_in(ws) == 0  # nothing left to stop
    finally:
        for proc in (mine, other, not_an_agent):
            proc.kill()


@pytest.mark.skipif(not shutil.which("lsof"), reason="lsof is not installed")
def test_an_agent_without_a_dir_flag_is_found_by_its_working_directory(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    agent = fake_agent(tmp_path, ["run"], cwd=ws)  # older agents had no --dir
    try:
        time.sleep(0.3)
        assert procs.stop_agents_in(ws) == 1 and wait_dead(agent)
    finally:
        agent.kill()


def test_stopping_agents_never_touches_the_calling_process_group(tmp_path):
    assert procs.stop_agents_in(tmp_path) == 0
    assert os.getpgrp() > 0  # still here


def test_resume_detects_the_test_command_again_if_the_saved_one_is_stale(config, target_repo):
    """RUN-011's saved command (`npm test --silent`) hid every failure; a resume must not keep it."""
    store, run = first_run(config, target_repo, reviewer=boom)
    stale = store.load(run.id)
    stale.test_command = "echo old-silent-command"
    store.save(stale)
    real = config.test_command  # what detection says today

    _, run = resume(config, store, run)
    assert run.status == "done", run.error
    assert run.test_command == real and run.test_command != "echo old-silent-command"
    assert any(e["type"] == "test_command" and e["detected"] == "resume"
               for e in store.events(run.id))
