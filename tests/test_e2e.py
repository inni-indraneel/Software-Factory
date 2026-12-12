import json
import os
import stat
import subprocess

import pytest
from fastapi.testclient import TestClient

from factory import e2e, gates, prompts
from factory.agents import OpencodeRunner
from factory.floor import NOW, STAGES
from factory.pipeline import Pipeline
from factory.server import create_app
from factory.store import RunStore

from .conftest import FakeRunner, implement_ok, plan_ok, review_pass, write_tests
from .test_floor import TEAM_TOKEN, FakeFloor


def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def web_repo(target_repo):
    """The python fixture project plus an index.html, so it counts as a web app."""
    (target_repo / "index.html").write_text("<html><body>calc</body></html>")
    _git(target_repo, "add", "-A")
    _git(target_repo, "-c", "user.name=T", "-c", "user.email=t@e.com", "commit", "-q", "-m", "ui")
    return target_repo


def browser_tester_ok(workdir, prompt, n):
    (workdir / "playwright.config.js").write_text("module.exports = {};\n")
    (workdir / "e2e").mkdir(exist_ok=True)
    (workdir / "e2e" / "calc.spec.js").write_text("// browser test\n")
    return "Wrote the browser tests."


def roles(**extra):
    base = {"planner": plan_ok, "tester": write_tests, "implementer": implement_ok,
            "browser_tester": browser_tester_ok, "reviewer": review_pass}
    return {**base, **extra}


def run_pipeline(config, repo, **extra_roles):
    store = RunStore(config.runs_dir)
    runner = FakeRunner(**roles(**extra_roles))
    run = Pipeline(store, config, runner).execute(store.create("Add a mul(a, b) function", str(repo)))
    return store, runner, run


def called(runner):
    return [r for r, _ in runner.calls]


# -- detection --------------------------------------------------------------------------------

def pkg(folder, deps=(), dev=()):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "package.json").write_text(json.dumps({
        "dependencies": {d: "1" for d in deps}, "devDependencies": {d: "1" for d in dev}}))


def test_web_app_detection(tmp_path):
    assert not e2e.looks_like_web_app(tmp_path)
    pkg(tmp_path / "backend", deps=["express", "cors"])  # an API alone has no browser UI
    assert not e2e.looks_like_web_app(tmp_path)
    pkg(tmp_path / "frontend", deps=["react", "react-dom"])  # RUN-005's layout
    assert e2e.looks_like_web_app(tmp_path)


@pytest.mark.parametrize("entry", ["index.html", "public/index.html"])
def test_html_entry_points_count(tmp_path, entry):
    path = tmp_path / entry
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("<html></html>")
    assert e2e.looks_like_web_app(tmp_path)


def test_ui_dependencies_in_junk_folders_are_ignored(tmp_path):
    pkg(tmp_path / "node_modules" / "react", deps=["react"])
    assert not e2e.looks_like_web_app(tmp_path)


def test_find_playwright_setup(tmp_path):
    assert e2e.find_playwright_setup(tmp_path) is None
    (tmp_path / "frontend").mkdir()
    (tmp_path / "frontend" / "playwright.config.ts").write_text("export default {};")
    assert e2e.find_playwright_setup(tmp_path) == tmp_path / "frontend"
    (tmp_path / "playwright.config.js").write_text("module.exports = {};")
    assert e2e.find_playwright_setup(tmp_path) == tmp_path  # the root wins


def test_browser_setup_uses_an_installed_browser_and_never_downloads(tmp_path, monkeypatch):
    fake = tmp_path / "chrome"
    fake.write_text("#!/bin/sh\n")
    fake.chmod(0o755)
    setup = e2e.browser_setup(str(fake))
    assert setup.ok and setup.path == str(fake)
    assert setup.env["PLAYWRIGHT_CHROME_EXECUTABLE"] == str(fake)
    assert setup.env["PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD"] == "1"

    monkeypatch.setattr(e2e, "system_browser", lambda configured=None: None)
    monkeypatch.setattr(e2e, "has_cached_playwright_browser", lambda: False)
    none = e2e.browser_setup()
    assert not none.ok and "PLAYWRIGHT_CHROME_EXECUTABLE" not in none.env
    assert "never does it on its own" in none.hint and "150 MB" in none.hint

    monkeypatch.setattr(e2e, "has_cached_playwright_browser", lambda: True)
    assert e2e.browser_setup().ok  # a Playwright browser downloaded earlier is fine


def test_unusable_browser_path_is_not_used(tmp_path):
    not_executable = tmp_path / "chrome"
    not_executable.write_text("x")
    assert e2e.system_browser(str(not_executable)) != str(not_executable)


# -- the command, run against fake npm / npx ----------------------------------------------------

@pytest.fixture
def fake_node(tmp_path):
    """npm and npx that only record how they were called."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls.log"
    for name in ("npm", "npx"):
        script = bin_dir / name
        script.write_text(f'#!/bin/sh\necho "{name} $* | CI=$CI chrome=$PLAYWRIGHT_CHROME_EXECUTABLE '
                          f'cwd=$(basename $PWD)" >> "{log}"\n')
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "PLAYWRIGHT_CHROME_EXECUTABLE": "/x/chrome"}, log


def test_command_installs_playwright_once_then_runs_headless(tmp_path, fake_node):
    env, log = fake_node
    (tmp_path / "frontend").mkdir()
    command = e2e.run_command(tmp_path, tmp_path / "frontend")
    first = gates.command_gate("e2e", command, tmp_path, 30, extra_env=env)
    assert first.passed, first.detail
    calls = log.read_text().splitlines()
    assert "npm install --no-audit --no-fund --silent --save-dev @playwright/test" in calls[0]
    assert calls[1].startswith("npx playwright test --reporter=line")
    assert "CI=true" in calls[1] and "chrome=/x/chrome" in calls[1] and "cwd=frontend" in calls[1]

    log.unlink()
    (tmp_path / "frontend" / "node_modules" / "@playwright" / "test").mkdir(parents=True)
    gates.command_gate("e2e", command, tmp_path, 30, extra_env=env)
    assert [c.split(" ")[0] for c in log.read_text().splitlines()] == ["npx"]  # no reinstall


def test_command_for_a_root_setup_has_no_cd(tmp_path):
    assert not e2e.run_command(tmp_path, tmp_path).startswith("cd ")
    assert e2e.run_command(tmp_path, tmp_path).endswith("npx playwright test --reporter=line")


# -- the stage in the pipeline -------------------------------------------------------------------

def test_a_ui_project_gets_a_browser_test_stage_between_gates_and_review(config, web_repo):
    config.e2e_command = "test -f e2e/calc.spec.js && echo browser-ok"
    store, runner, run = run_pipeline(config, web_repo)

    assert run.status == "done", run.error
    assert called(runner) == ["planner", "tester", "implementer", "browser_tester", "reviewer"]
    stages = [e["stage"] for e in store.events(run.id) if e["type"] == "stage"]
    assert stages[stages.index("gates"):stages.index("review") + 1] == ["gates", "e2e", "review"]
    gate = next(g for g in run.gates if g["name"] == "e2e")
    assert gate["passed"] and gate["blocking"] and "browser-ok" in gate["detail"]

    prompt = next(p for r, p in runner.calls if r == "browser_tester")
    assert "BROWSER TESTER" in prompt and "Do NOT change application code" in prompt
    assert "PLAYWRIGHT_CHROME_EXECUTABLE" in prompt and "never run `npx playwright install`" in prompt
    assert "webServer" in prompt and "Add a mul(a, b) function" in prompt
    log = store.run_dir(run.id) / "logs" / "04-browser_tester.jsonl"
    assert log.exists()  # the live-log file name works for the new role


def test_a_failing_browser_test_goes_back_to_the_implementer(config, web_repo):
    config.e2e_command = "test -f app-fixed.flag"

    def implement_then_fix(workdir, prompt, n):
        implement_ok(workdir, prompt, n)
        if n >= 2:
            (workdir / "app-fixed.flag").write_text("fixed")
        return "ok"

    store, runner, run = run_pipeline(config, web_repo, implementer=implement_then_fix)
    assert run.status == "done" and run.attempt == 2, run.error
    implementer_prompts = [p for r, p in runner.calls if r == "implementer"]
    assert len(implementer_prompts) == 2
    assert "[e2e]" in implementer_prompts[1]
    assert "Browser tests (Playwright) failed against the running app" in implementer_prompts[1]
    assert called(runner).count("browser_tester") == 1  # the tests are written once, then reused
    assert any(e["type"] == "attempt_failed" and e["reason"] == "e2e" for e in store.events(run.id))


def test_a_project_that_keeps_failing_browser_tests_fails_the_run(config, web_repo):
    config.e2e_command = "echo 'expected Room list to be visible' && exit 1"
    _, _, run = run_pipeline(config, web_repo)
    assert run.status == "failed" and run.attempt == config.max_attempts
    gate = next(g for g in run.gates if g["name"] == "e2e")
    assert not gate["passed"] and "Room list" in gate["detail"] and run.commit is None


def test_projects_without_a_ui_skip_the_stage(config, target_repo):
    config.e2e_command = "exit 1"  # would fail the run if it were ever run
    store, runner, run = run_pipeline(config, target_repo)
    assert run.status == "done"
    assert "browser_tester" not in called(runner)
    events = store.events(run.id)
    assert not any(e.get("stage") == "e2e" for e in events)
    assert any(e["type"] == "e2e_skipped" and "no browser UI" in e["reason"] for e in events)
    assert all(g["name"] != "e2e" for g in run.gates)


def test_e2e_can_be_switched_off_or_forced_on(config, web_repo, target_repo):
    config.e2e, config.e2e_command = "off", "exit 1"
    _, runner, run = run_pipeline(config, web_repo)
    assert run.status == "done" and "browser_tester" not in called(runner)

    config.e2e, config.e2e_command = "on", "test -f e2e/calc.spec.js"
    _, runner, run = run_pipeline(config, target_repo)  # no UI, but forced on
    assert run.status == "done" and "browser_tester" in called(runner)
    assert any(g["name"] == "e2e" and g["passed"] for g in run.gates)


def test_without_a_browser_the_stage_warns_but_does_not_fail_the_run(config, web_repo,
                                                                     monkeypatch):
    monkeypatch.setattr(e2e, "system_browser", lambda configured=None: None)
    monkeypatch.setattr(e2e, "has_cached_playwright_browser", lambda: False)
    _, runner, run = run_pipeline(config, web_repo)
    assert run.status == "done", run.error  # unit gates and review still decide
    assert "browser_tester" not in called(runner)
    gate = next(g for g in run.gates if g["name"] == "e2e")
    assert not gate["passed"] and not gate["blocking"]
    assert "No browser is available" in gate["detail"] and "npx playwright install" in gate["detail"]


def test_a_browser_tester_that_makes_no_setup_warns_but_does_not_fail(config, web_repo):
    config.e2e_command = "exit 1"
    _, _, run = run_pipeline(config, web_repo, browser_tester=lambda w, p, n: "I could not.")
    assert run.status == "done", run.error
    gate = next(g for g in run.gates if g["name"] == "e2e")
    assert not gate["blocking"] and "did not create a Playwright setup" in gate["detail"]


def test_an_existing_playwright_setup_is_reused_without_calling_the_agent(config, web_repo):
    config.e2e_command = "test -f playwright.config.js"

    def implement_with_setup(workdir, prompt, n):
        implement_ok(workdir, prompt, n)
        browser_tester_ok(workdir, prompt, n)  # the project already ships a setup
        return "ok"

    _, runner, run = run_pipeline(config, web_repo, implementer=implement_with_setup)
    assert run.status == "done" and "browser_tester" not in called(runner)


def test_playwright_output_is_never_committed(config, web_repo):
    config.e2e_command = "mkdir -p test-results playwright-report && touch test-results/a.png playwright-report/i.html"
    _, _, run = run_pipeline(config, web_repo)
    assert run.status == "done", run.error
    shown = subprocess.run(["git", "show", "--name-only", "--format=", run.branch], cwd=web_repo,
                           capture_output=True, text=True, check=True).stdout
    assert "test-results" not in shown and "playwright-report" not in shown
    assert "e2e/calc.spec.js" in shown  # the tests themselves are committed


# -- agents, floor and api ------------------------------------------------------------------------

def test_agents_get_the_browser_environment_unless_e2e_is_off(config, tmp_path, monkeypatch):
    monkeypatch.setattr(e2e, "system_browser", lambda configured=None: "/x/chrome")
    config.e2e = "auto"
    env = OpencodeRunner(config).env_for("ollama/m")
    assert env["PLAYWRIGHT_CHROME_EXECUTABLE"] == "/x/chrome"
    assert env["PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD"] == "1"
    config.e2e = "off"
    assert "PLAYWRIGHT_CHROME_EXECUTABLE" not in OpencodeRunner(config).env_for("ollama/m")


def test_floor_sees_the_e2e_stage(config, web_repo, tmp_path, monkeypatch):
    floor = FakeFloor()
    try:
        monkeypatch.delenv("FACTORY_FLOOR_TOKEN", raising=False)
        config.floor_url, config.floor_token = floor.url, TEAM_TOKEN
        config.e2e_command = "test -f e2e/calc.spec.js"
        app = create_app(config, runner=FakeRunner(**roles()), start_worker=False)
        client = TestClient(app)
        client.post("/api/runs", json={"repo": str(web_repo), "request": "Add a mul(a, b)"})
        app.state.worker.drain()
        floor.wait_for("done")
        assert "e2e" in STAGES and STAGES.index("gates") < STAGES.index("e2e") < STAGES.index("review")
        assert floor.messages[0]["stages"] == STAGES and all(len(s) <= 30 for s in STAGES)
        changes = [m["stage"] for m in floor.messages if m["type"] == "stage_change"]
        assert changes[changes.index("gates"):changes.index("review") + 1] == ["gates", "e2e", "review"]
        assert "headless browser" in NOW["e2e"]
    finally:
        floor.server.shutdown()


def test_prompt_for_an_existing_setup_and_without_a_known_browser():
    text = prompts.browser_tester("Build it", {"summary": "x"}, None, True, "EXAMPLE")
    assert "A Playwright setup already exists" in text and "Playwright's own Chromium" in text
    assert "EXAMPLE" in text
    fresh = prompts.browser_tester("Build it", {"summary": "x"}, "/x/chrome", False, "EXAMPLE")
    assert "There is no Playwright setup yet" in fresh and "installed at /x/chrome" in fresh


# -- free ports and visible server failures (found while verifying on the real chat app) ---------

def test_browser_setup_picks_free_ports_every_time(monkeypatch):
    first = e2e.browser_setup().env
    web, api = int(first["E2E_WEB_PORT"]), int(first["E2E_API_PORT"])
    assert web != api and 1024 < web < 65536 and 1024 < api < 65536
    second = e2e.browser_setup().env
    assert (first["E2E_WEB_PORT"], first["E2E_API_PORT"]) != (second["E2E_WEB_PORT"],
                                                              second["E2E_API_PORT"])
    import socket
    with socket.socket() as s:  # the chosen port really is free to bind
        s.bind(("127.0.0.1", int(e2e.free_port())))


def test_the_gate_and_the_agents_both_get_the_ports(config, web_repo, monkeypatch):
    config.e2e_command = 'echo "ports web=$E2E_WEB_PORT api=$E2E_API_PORT skip=$PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD"'
    _, _, run = run_pipeline(config, web_repo)
    gate = next(g for g in run.gates if g["name"] == "e2e")
    assert gate["passed"] and "web=" in gate["detail"]
    detail = gate["detail"]
    assert "web=" in detail and "web= " not in detail and "api= " not in detail  # both are set
    assert "skip=1" in detail  # npm installs in the project never fetch a browser

    env = OpencodeRunner(config).env_for("ollama/m")
    assert env["E2E_WEB_PORT"].isdigit() and env["E2E_API_PORT"].isdigit()


def test_the_prompt_and_example_forbid_hardcoded_ports_and_show_server_output():
    prompt = prompts.browser_tester("Build it", {"summary": "x"}, None, False, e2e.CONFIG_EXAMPLE)
    for phrase in ("NEVER hardcode ports", "E2E_WEB_PORT", "E2E_API_PORT", "AirPlay"):
        assert phrase in prompt
    example = e2e.CONFIG_EXAMPLE
    assert "process.env.E2E_WEB_PORT" in example and "process.env.E2E_API_PORT" in example
    assert example.count("stdout: 'pipe'") == 2 and example.count("stderr: 'pipe'") == 2
    assert example.count("reuseExistingServer: false") == 2
    assert "port: 5000" not in example and "port: 3000" not in example  # no hardcoded ports
