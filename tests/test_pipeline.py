import json
import subprocess
from pathlib import Path

from factory.pipeline import Pipeline
from factory.store import RunStore

from .conftest import (
    FakeRunner,
    implement_nothing,
    implement_ok,
    plan_ok,
    review_pass,
    write_tests,
)


def _run(config, target_repo, runner):
    store = RunStore(config.runs_dir)
    run = store.create("Add a mul(a, b) function", str(target_repo))
    return store, Pipeline(store, config, runner).execute(run)


def implement_ok_leaving_junk(workdir, prompt, n):
    # Agents running tests leave caches behind, like the real RUN-001 did.
    (workdir / "__pycache__").mkdir(exist_ok=True)
    (workdir / "__pycache__" / "calc.cpython-315.pyc").write_bytes(b"\0")
    (workdir / ".pytest_cache").mkdir(exist_ok=True)
    (workdir / ".pytest_cache" / "README.md").write_text("cache")
    return implement_ok(workdir, prompt, n)


def test_happy_path_commits_on_branch_and_leaves_repo_untouched(config, target_repo):
    runner = FakeRunner(planner=plan_ok, tester=write_tests, implementer=implement_ok_leaving_junk,
                        reviewer=review_pass)
    store, run = _run(config, target_repo, runner)

    assert run.status == "done", run.error
    assert [r for r, _ in runner.calls] == ["planner", "tester", "implementer", "reviewer"]
    assert run.commit
    assert all(g["passed"] for g in run.gates if g["blocking"])
    assert run.review["verdict"] == "pass"
    assert run.usage["agent_calls"] == 4 and run.usage["tokens_in"] == 4000

    # The commit is on the factory branch; the user's checkout is unchanged.
    log = subprocess.run(["git", "log", "--oneline", run.branch], cwd=target_repo,
                         capture_output=True, text=True, check=True).stdout
    assert "feat: Add a mul(a, b) function" in log
    assert "mul" not in (target_repo / "calc.py").read_text()

    # Cache files are left in the worktree but must not be committed or counted as changes.
    assert (Path(run.workspace) / "__pycache__").is_dir()
    committed = subprocess.run(["git", "show", "--name-only", "--format=", run.branch],
                               cwd=target_repo, capture_output=True, text=True,
                               check=True).stdout.split()
    assert sorted(committed) == ["calc.py", "tests/test_mul.py"]

    events = [e["type"] for e in store.events(run.id)]
    assert events[0] == "run_start" and events[-1] == "run_done"
    assert (store.run_dir(run.id) / "report.md").read_text().startswith(f"# {run.id}")


def test_failing_tests_retry_with_feedback_then_fail(config, target_repo):
    runner = FakeRunner(planner=plan_ok, tester=write_tests, implementer=implement_nothing,
                        reviewer=review_pass)
    _, run = _run(config, target_repo, runner)

    assert run.status == "failed"
    assert run.attempt == config.max_attempts
    implementer_prompts = [p for r, p in runner.calls if r == "implementer"]
    assert len(implementer_prompts) == config.max_attempts
    assert "[tests]" in implementer_prompts[1]  # second attempt sees the test failure
    assert "reviewer" not in [r for r, _ in runner.calls]
    assert run.commit is None
    failed = {g["name"] for g in run.gates if not g["passed"]}
    assert "tests" in failed


def test_review_failure_triggers_another_attempt(config, target_repo):
    def review_fail_then_pass(workdir, prompt, n):
        if n == 1:
            return json.dumps({"verdict": "fail", "issues": ["mul needs a docstring"]})
        return review_pass(workdir, prompt, n)

    runner = FakeRunner(planner=plan_ok, tester=write_tests, implementer=implement_ok,
                        reviewer=review_fail_then_pass)
    _, run = _run(config, target_repo, runner)

    assert run.status == "done", run.error
    implementer_prompts = [p for r, p in runner.calls if r == "implementer"]
    assert len(implementer_prompts) == 2
    assert "mul needs a docstring" in implementer_prompts[1]


def test_planner_without_json_gets_a_followup_in_the_same_session(config, target_repo):
    # Mirrors the real failure: the planner's turn ended on a refused tool call, no text.
    def planner_silent_then_json(workdir, prompt, n):
        return "" if n == 1 else plan_ok(workdir, prompt, n)

    runner = FakeRunner(planner=planner_silent_then_json, tester=write_tests,
                        implementer=implement_ok, reviewer=review_pass)
    store, run = _run(config, target_repo, runner)

    assert run.status == "done", run.error
    planner_calls = [i for i, (r, _) in enumerate(runner.calls) if r == "planner"]
    assert len(planner_calls) == 2
    assert runner.sessions[planner_calls[0]] is None
    assert runner.sessions[planner_calls[1]] == "ses-planner-1"  # continued, not restarted
    assert "ONLY the plan" in runner.calls[planner_calls[1]][1]
    assert run.plan["parsed"] is True and run.plan["files"] == ["calc.py"]
    assert any(e["type"] == "followup" and e["role"] == "planner" for e in store.events(run.id))


def test_inconclusive_review_gets_a_followup(config, target_repo):
    def review_rambles_then_passes(workdir, prompt, n):
        return "The code looks reasonable overall." if n == 1 else review_pass(workdir, prompt, n)

    runner = FakeRunner(planner=plan_ok, tester=write_tests, implementer=implement_ok,
                        reviewer=review_rambles_then_passes)
    _, run = _run(config, target_repo, runner)

    assert run.status == "done", run.error
    assert [r for r, _ in runner.calls].count("reviewer") == 2
    assert run.review["verdict"] == "pass"


def test_bad_repo_fails_cleanly(config, tmp_path):
    store = RunStore(config.runs_dir)
    not_repo = tmp_path / "plain"
    not_repo.mkdir()
    run = store.create("anything", str(not_repo))
    run = Pipeline(store, config, FakeRunner()).execute(run)
    assert run.status == "failed"
    assert "Not a git repository" in run.error


def test_test_fixtures_with_fake_secrets_do_not_fail_a_run(config, target_repo):
    """RUN-011 lost an attempt to `jwtSecret: "test-secret"` in the agent's own test files."""
    def implement_with_fixture(workdir, prompt, n):
        implement_ok(workdir, prompt, n)
        (workdir / "tests" / "test_auth_fixture.py").write_text(
            'JWT_SECRET = "test-secret-for-fixtures"\nPASSWORD = "correct-horse-battery"\n\n\n'
            "def test_fixture_values():\n    assert JWT_SECRET and PASSWORD\n")
        return "ok"

    runner = FakeRunner(planner=plan_ok, tester=write_tests, implementer=implement_with_fixture,
                        reviewer=review_pass)
    _, run = _run(config, target_repo, runner)
    assert run.status == "done", run.error
    assert run.attempt == 1  # no wasted attempt
    assert next(g for g in run.gates if g["name"] == "no-secrets")["passed"]
