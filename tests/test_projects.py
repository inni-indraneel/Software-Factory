import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from factory import repo
from factory.projects import ProjectStore, validate_git_url
from factory.server import create_app

from .conftest import FakeRunner, review_pass

TOKEN = "tok_test_9f8e7d6c5b4a"  # stand-in credential; file:// remotes ignore it

PROBLEM = """# Calculator service

Build a small Python module `calc.py` with a function `mul(a, b)` that returns the product.
"""


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout


@pytest.fixture
def remote(tmp_path: Path) -> Path:
    """A bare 'remote' repo that holds only a problem statement, like a fresh project."""
    seed = tmp_path / "seed"
    seed.mkdir()
    (seed / "PROBLEM_STATEMENT.md").write_text(PROBLEM)
    (seed / "conftest.py").write_text("")
    _git(seed, "init", "-q", "-b", "main")
    _git(seed, "add", "-A")
    _git(seed, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-q", "-m", "spec")
    bare = tmp_path / "remote.git"
    _git(tmp_path, "clone", "-q", "--bare", str(seed), str(bare))
    return bare


def plan_mul(workdir, prompt, n):
    return '```json\n{"summary": "calc module", "files": ["calc.py"], ' \
           '"acceptance_criteria": ["mul(3, 4) == 12"], "test_plan": ["tests/test_mul.py"]}\n```'


def write_mul_tests(workdir, prompt, n):
    (workdir / "tests").mkdir(exist_ok=True)
    (workdir / "tests" / "test_mul.py").write_text(
        "from calc import mul\n\n\ndef test_mul():\n    assert mul(3, 4) == 12\n")
    return "ok"


def impl_mul(workdir, prompt, n):
    (workdir / "calc.py").write_text("def mul(a, b):\n    return a * b\n")
    return "ok"


def _client(config, **roles):
    runner = FakeRunner(**({"planner": plan_mul, "tester": write_mul_tests, "implementer": impl_mul,
                            "reviewer": review_pass} | roles))
    app = create_app(config, runner=runner, start_worker=False)
    return app, TestClient(app), runner


def _add_project(client, remote, **extra):
    body = {"name": "Calc Service", "git_url": f"file://{remote}", "username": "builder",
            "token": TOKEN,
            "test_command": f"{shlex.quote(sys.executable)} -m pytest -q -p no:cacheprovider"}
    return client.post("/api/projects", json=body | extra)


def test_project_run_builds_problem_statement_and_pushes(config, remote):
    app, client, runner = _client(config)
    res = _add_project(client, remote)
    assert res.status_code == 201, res.text
    pid = res.json()["id"]
    assert pid == "calc-service"

    run_id = client.post(f"/api/projects/{pid}/runs", json={}).json()["id"]
    app.state.worker.drain()
    run = client.get(f"/api/runs/{run_id}").json()

    assert run["status"] == "done", run["error"]
    assert run["pushed"] is True
    assert run["problem_path"] == "PROBLEM_STATEMENT.md"
    assert run["title"] == "Calculator service"
    planner_prompt = next(p for r, p in runner.calls if r == "planner")
    assert "returns the product" in planner_prompt  # the problem statement reached the agents

    # The branch with the factory's commit is now on the remote; main is untouched.
    assert f"refs/heads/{run['branch']}" in _git(remote, "for-each-ref", "--format=%(refname)")
    files = _git(remote, "show", "--name-only", "--format=%s", run["branch"]).split("\n")
    assert files[0] == "feat: Calculator service"
    assert sorted(f for f in files[1:] if f) == ["calc.py", "tests/test_mul.py"]
    assert _git(remote, "log", "--oneline", "main").count("\n") == 1


def test_token_is_never_exposed(config, remote):
    app, client, _ = _client(config)
    created = _add_project(client, remote).json()
    assert "token" not in created and created["has_token"] is True
    listed = client.get("/api/projects").json()
    assert TOKEN not in str(listed) and "token" not in listed[0]

    store_file = Path(config.runs_dir) / "projects.json"
    assert TOKEN in store_file.read_text()
    assert oct(store_file.stat().st_mode & 0o777) == "0o600"

    run_id = client.post(f"/api/projects/{created['id']}/runs", json={}).json()["id"]
    app.state.worker.drain()
    run = client.get(f"/api/runs/{run_id}").json()
    workspace = Path(run["workspace"])
    assert TOKEN not in (workspace / ".git" / "config").read_text()
    assert TOKEN not in str(run)
    assert TOKEN not in (Path(config.runs_dir) / run_id / "events.jsonl").read_text()


def test_askpass_answers_username_and_token(tmp_path):
    script = repo.askpass_script(tmp_path)
    env = repo.auth_env(script, "builder", TOKEN)
    ask = lambda prompt: subprocess.run([str(script), prompt], env=env, capture_output=True,
                                        text=True, check=True).stdout
    assert ask("Username for 'https://github.com': ") == "builder"
    assert ask("Password for 'https://builder@github.com': ") == TOKEN
    assert os.stat(script).st_mode & 0o777 == 0o700


@pytest.mark.parametrize("url,msg", [
    ("http://github.com/org/repo.git", "https://"),
    ("git@github.com:org/repo.git", "https://"),
    ("https://user:secret@github.com/org/repo.git", "own fields"),
])
def test_rejects_unsafe_urls(url, msg):
    with pytest.raises(ValueError, match=msg):
        validate_git_url(url)


def test_unreachable_repo_is_rejected_without_leaking_token(config, tmp_path):
    _, client, _ = _client(config)
    res = _add_project(client, tmp_path / "missing.git")
    assert res.status_code == 400
    assert "Could not reach the repo" in res.text and TOKEN not in res.text
    assert client.get("/api/projects").json() == []


def test_repo_without_problem_statement_fails_clearly(config, tmp_path):
    seed = tmp_path / "empty-seed"
    seed.mkdir()
    (seed / "app.py").write_text("x = 1\n")
    _git(seed, "init", "-q", "-b", "main")
    _git(seed, "add", "-A")
    _git(seed, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-q", "-m", "x")
    app, client, _ = _client(config)
    pid = _add_project(client, seed).json()["id"]
    run_id = client.post(f"/api/projects/{pid}/runs", json={}).json()["id"]
    app.state.worker.drain()
    run = client.get(f"/api/runs/{run_id}").json()
    assert run["status"] == "failed" and "No problem statement" in run["error"]


def test_push_failure_fails_the_run_but_keeps_the_commit(config, remote):
    def impl_then_lose_remote(workdir, prompt, n):
        shutil.rmtree(remote)  # the remote disappears before the push
        return impl_mul(workdir, prompt, n)

    app, client, _ = _client(config, implementer=impl_then_lose_remote)
    pid = _add_project(client, remote).json()["id"]
    run_id = client.post(f"/api/projects/{pid}/runs", json={}).json()["id"]
    app.state.worker.drain()
    run = client.get(f"/api/runs/{run_id}").json()
    assert run["status"] == "failed" and run["pushed"] is False
    assert "push" in run["error"] and run["commit"]


def test_explicit_request_overrides_problem_statement(config, remote):
    app, client, _ = _client(config)
    pid = _add_project(client, remote).json()["id"]
    run_id = client.post(f"/api/projects/{pid}/runs",
                         json={"request": "Add mul(a, b) only"}).json()["id"]
    app.state.worker.drain()
    run = client.get(f"/api/runs/{run_id}").json()
    assert run["status"] == "done" and run["problem_path"] is None
    assert run["title"] == "Add mul(a, b) only"


def test_delete_project(config, remote):
    _, client, _ = _client(config)
    pid = _add_project(client, remote).json()["id"]
    assert client.delete(f"/api/projects/{pid}").status_code == 204
    assert client.delete(f"/api/projects/{pid}").status_code == 404
    assert ProjectStore(config.runs_dir).list() == []


def test_project_ignores_the_global_test_command(config, remote, monkeypatch):
    """RUN-003's bug: a JS project ran the factory-wide pytest command and never passed."""
    config.test_command = "echo wrong-stack-command && exit 5"

    def impl_with_project_files(workdir, prompt, n):
        (workdir / "pyproject.toml").write_text("[project]\nname = 'calc'\n")
        return impl_mul(workdir, prompt, n)

    detected = f"{shlex.quote(sys.executable)} -m pytest -q -p no:cacheprovider"
    real_detect = repo.detect_test_command
    monkeypatch.setattr(repo, "detect_test_command",
                        lambda w: detected if real_detect(w) else None)
    app, client, _ = _client(config, implementer=impl_with_project_files)
    res = client.post("/api/projects", json={"name": "No command", "git_url": f"file://{remote}"})
    pid = res.json()["id"]
    run_id = client.post(f"/api/projects/{pid}/runs", json={}).json()["id"]
    app.state.worker.drain()
    run = client.get(f"/api/runs/{run_id}").json()

    assert run["status"] == "done", run["error"]
    assert run["test_command"] == detected  # found after the agents created pyproject.toml
    assert any(e["type"] == "test_command" and e["detected"] == "late" for e in run["events"])


# -- Change requests ------------------------------------------------------------------------

def impl_div(workdir, prompt, n):
    calc = workdir / "calc.py"
    assert "def mul" in calc.read_text(), "the change must start from the earlier work"
    calc.write_text(calc.read_text() + "\n\ndef div(a, b):\n    return a / b\n")
    (workdir / "tests" / "test_div.py").write_text(
        "from calc import div\n\n\ndef test_div():\n    assert div(8, 2) == 4\n")
    return "ok"


def _build_then(config, remote, change_body, **roles):
    """Ship a first build from the problem statement, then post a change request."""
    app, client, runner = _client(config)
    pid = _add_project(client, remote).json()["id"]
    first = client.post(f"/api/projects/{pid}/runs", json={}).json()["id"]
    app.state.worker.drain()
    assert client.get(f"/api/runs/{first}").json()["pushed"] is True
    for role, fn in roles.items():
        runner.roles[role] = fn
    res = client.post(f"/api/projects/{pid}/runs", json=change_body)
    return app, client, runner, first, res


def test_change_request_builds_on_the_latest_shipped_work(config, remote):
    app, client, runner, first, res = _build_then(
        config, remote, {"request": "Add div(a, b) that divides", "base": "latest"},
        implementer=impl_div)
    assert res.status_code == 201 and res.json()["kind"] == "change"
    app.state.worker.drain()
    run = client.get(f"/api/runs/{res.json()['id']}").json()

    assert run["status"] == "done", run["error"]
    assert run["base_branch"] == "factory/run-001" and run["pushed"] is True
    assert any(e["type"] == "base" and e["from_run"] == first for e in run["events"])
    prompt = [p for r, p in runner.calls if r == "planner"][-1]
    assert "CHANGE REQUEST" in prompt and "Add div(a, b)" in prompt
    assert "PROBLEM_STATEMENT.md" in prompt  # pointed at the original spec

    # The new branch has the earlier commit plus the change, and main is untouched.
    log = _git(remote, "log", "--format=%s", "factory/run-002").splitlines()
    assert log[:2] == ["feat: Add div(a, b) that divides", "feat: Calculator service"]
    files = _git(remote, "show", "--name-only", "--format=", "factory/run-002").split()
    assert sorted(files) == ["calc.py", "tests/test_div.py"]
    assert _git(remote, "log", "--oneline", "main").count("\n") == 1


def test_change_request_on_a_chosen_branch(config, remote):
    app, client, _, _, res = _build_then(
        config, remote, {"request": "Add div", "base": "factory/run-001"}, implementer=impl_div)
    app.state.worker.drain()
    run = client.get(f"/api/runs/{res.json()['id']}").json()
    assert run["status"] == "done" and run["base_branch"] == "factory/run-001"


def test_latest_falls_back_to_the_default_branch_when_nothing_shipped(config, remote):
    app, client, _ = _client(config)
    pid = _add_project(client, remote).json()["id"]
    run_id = client.post(f"/api/projects/{pid}/runs",
                         json={"request": "Add mul(a, b)", "base": "latest"}).json()["id"]
    app.state.worker.drain()
    run = client.get(f"/api/runs/{run_id}").json()
    assert run["status"] == "done", run["error"]
    assert run["base_branch"] == "main"
    assert any(e["type"] == "base_fallback" for e in run["events"])


def test_missing_base_branch_fails_clearly(config, remote):
    app, client, _ = _client(config)
    pid = _add_project(client, remote).json()["id"]
    run_id = client.post(f"/api/projects/{pid}/runs",
                         json={"request": "Add mul", "base": "factory/run-999"}).json()["id"]
    app.state.worker.drain()
    run = client.get(f"/api/runs/{run_id}").json()
    assert run["status"] == "failed" and "factory/run-999 is not in the repo" in run["error"]


def test_change_request_validation(config, remote):
    _, client, _ = _client(config)
    pid = _add_project(client, remote).json()["id"]
    url = f"/api/projects/{pid}/runs"
    assert client.post(url, json={"base": "latest"}).status_code == 400  # no description
    assert client.post(url, json={"request": "x y z", "base": "-rm"}).status_code == 400
    assert client.post(url, json={"request": "x y z", "base": "a b"}).status_code == 400
    build = client.post(url, json={"base": "default"})  # empty + default = the original build
    assert build.status_code == 201 and build.json()["kind"] == "build"
    assert "change_requests" in client.get("/api/health").json()["features"]
