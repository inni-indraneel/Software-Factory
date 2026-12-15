import json
import shutil

import pytest

from factory import gates, prompts
from factory.agents import OpencodeRunner
from factory.config import Config
from factory.repo import NPM_TEST, detect_test_command

needs_npm = pytest.mark.skipif(not shutil.which("npm"), reason="npm is not installed")


def pkg(folder, test=None):
    folder.mkdir(parents=True, exist_ok=True)
    scripts = {"test": test} if test is not None else {}
    (folder / "package.json").write_text(json.dumps({"name": folder.name, "scripts": scripts}))


def test_root_project_wins_over_subfolders(tmp_path):
    pkg(tmp_path, "jest")
    pkg(tmp_path / "backend", "jest")
    assert detect_test_command(tmp_path) == NPM_TEST


def test_monorepo_combines_every_suite_in_order(tmp_path):
    """RUN-005: backend/ and frontend/ each had tests, the root had none."""
    pkg(tmp_path / "frontend", "react-scripts test")
    pkg(tmp_path / "backend", "jest")
    assert detect_test_command(tmp_path) == (
        f"(cd backend && {NPM_TEST}) && (cd frontend && {NPM_TEST})")


def test_single_subfolder_and_mixed_stacks(tmp_path):
    (tmp_path / "service").mkdir()
    (tmp_path / "service" / "go.mod").write_text("module x\n")
    pkg(tmp_path / "web", "vitest run")
    assert detect_test_command(tmp_path) == f"(cd service && go test ./...) && (cd web && {NPM_TEST})"


def test_default_npm_test_script_and_junk_folders_are_ignored(tmp_path):
    pkg(tmp_path / "app", 'echo "Error: no test specified" && exit 1')  # what `npm init` writes
    pkg(tmp_path / "node_modules" / "dep", "jest")
    pkg(tmp_path / ".cache", "jest")
    pkg(tmp_path / "docs", "jest")
    pkg(tmp_path / "lib")  # no test script
    assert detect_test_command(tmp_path) is None


def test_names_with_spaces_are_quoted(tmp_path):
    pkg(tmp_path / "my app", "jest")
    assert detect_test_command(tmp_path) == f"(cd 'my app' && {NPM_TEST})"


@needs_npm
def test_the_combined_command_really_runs_every_suite_with_ci_set(tmp_path):
    for name in ("backend", "frontend"):
        pkg(tmp_path / name, f"echo ran-{name} CI=$CI")
        (tmp_path / name / "node_modules").mkdir()  # so no install is attempted
    command = detect_test_command(tmp_path)
    result = gates.command_gate("tests", command, tmp_path, 120)
    assert result.passed, result.detail
    assert "ran-backend CI=true" in result.detail and "ran-frontend CI=true" in result.detail

    (tmp_path / "frontend" / "package.json").write_text(
        json.dumps({"scripts": {"test": "echo broken && exit 3"}}))
    broken = gates.command_gate("tests", command, tmp_path, 120)
    assert not broken.passed and "broken" in broken.detail


def test_missing_command_explains_how_to_fix_it(tmp_path):
    result = gates.command_gate("tests", None, tmp_path, 5)
    assert not result.passed
    for hint in ("package.json", "one folder down", "backend/ and frontend/", "root test script"):
        assert hint in result.detail


def test_agents_run_their_own_tests_non_interactively(tmp_path):
    runner = OpencodeRunner(Config(runs_dir=str(tmp_path / "runs"), env_file=str(tmp_path / "x")))
    assert runner.env_for("ollama/m")["CI"] == "true"


def test_tester_prompt_forbids_application_code_and_implementer_hint_covers_no_command():
    tester = prompts.tester("Build a chat app", {"summary": "x"}, None)
    assert "Write ONLY tests" in tester and "Do NOT write application code" in tester
    assert "create the test script" in tester and "then stop" in tester
    without = prompts.implementer("Build it", {"summary": "x"}, None, "", 1)
    assert "cannot find a test command" in without and "backend/" in without
    with_cmd = prompts.implementer("Build it", {"summary": "x"}, "npm test", "", 1)
    assert "Run `npm test` yourself" in with_cmd


# -- package managers, and test output that must never be silenced (found on RUN-011) -----------

def test_the_test_run_is_never_silent_but_installs_only_show_errors():
    from factory.repo import PNPM_TEST, YARN_TEST
    for command in (NPM_TEST, PNPM_TEST, YARN_TEST):
        assert "test --silent" not in command and "test -s" not in command
    assert "npm install --no-audit --no-fund --loglevel=error" in NPM_TEST  # errors still show
    assert NPM_TEST.endswith("&& npm test")
    for command in (NPM_TEST, PNPM_TEST, YARN_TEST):  # always install: never skipped by a
        assert "-d node_modules" not in command  # root node_modules that hides a missing package


def test_pnpm_and_yarn_projects_use_their_own_manager(tmp_path):
    """RUN-011's repo: a pnpm workspace whose root `test` is `pnpm -r test`."""
    from factory.repo import PNPM_TEST, YARN_TEST
    pkg(tmp_path, "pnpm -r test")
    (tmp_path / "pnpm-workspace.yaml").write_text("packages:\n  - apps/*\n")
    assert detect_test_command(tmp_path) == PNPM_TEST

    other = tmp_path / "other"
    pkg(other, "vitest run")
    (other / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n")
    only = tmp_path / "solo"
    pkg(only, "jest")
    (only / "yarn.lock").write_text("# yarn lockfile v1\n")
    assert detect_test_command(only) == YARN_TEST
    assert detect_test_command(other) == PNPM_TEST


def test_a_monorepo_of_pnpm_packages_combines_with_pnpm(tmp_path):
    from factory.repo import PNPM_TEST
    for name in ("api", "web"):
        pkg(tmp_path / name, "vitest run")
        (tmp_path / name / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n")
    assert detect_test_command(tmp_path) == f"(cd api && {PNPM_TEST}) && (cd web && {PNPM_TEST})"


@needs_npm
def test_failing_test_output_reaches_the_implementer_through_a_pnpm_style_script(tmp_path, monkeypatch):
    """A child that honours npm_config_loglevel=silent (as pnpm does) used to print nothing."""
    pkg(tmp_path, 'sh -c \'if [ "$npm_config_loglevel" = "silent" ]; then exit 1; fi; echo 2 tests failed; exit 1\'')
    (tmp_path / "node_modules").mkdir()
    result = gates.command_gate("tests", detect_test_command(tmp_path), tmp_path, 60)
    assert not result.passed and "2 tests failed" in result.detail
