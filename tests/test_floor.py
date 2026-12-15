import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from factory.cli import main as cli_main
from factory.config import apply_env
from factory.floor import STAGES, FloorReporter, create_reporter, parse_test_counts
from factory.server import create_app

from .conftest import (
    FakeRunner,
    implement_nothing,
    implement_ok,
    plan_ok,
    review_pass,
    write_tests,
)

TEAM_TOKEN = "ft_team_test_token"  # stand-in for the organisers' team token


class FakeFloor:
    """Records every POST; replies with `self.code` (202 like the real server)."""

    def __init__(self):
        self.messages: list[dict] = []
        self.agents: list[str] = []
        self.auth: list[str] = []
        self.code = 202
        floor = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                floor.auth.append(self.headers.get("Authorization", ""))
                floor.agents.append(self.headers.get("User-Agent", ""))
                floor.messages.append(json.loads(body))
                reply = {"problems": ["stage 'x' is not in your stages"]} if floor.code == 400 \
                    else {"stage": "ok"}
                data = json.dumps(reply).encode()
                self.send_response(floor.code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1/events"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def types(self) -> list[str]:
        return [m["type"] for m in self.messages]

    def wait_for(self, kind: str, timeout: float = 5.0) -> dict:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            for m in self.messages:
                if m["type"] == kind:
                    return m
            time.sleep(0.02)
        raise AssertionError(f"no {kind!r} message; got {self.types()}")


@pytest.fixture
def floor():
    f = FakeFloor()
    yield f
    f.server.shutdown()


@pytest.fixture
def floor_config(config, floor, monkeypatch):
    monkeypatch.delenv("FACTORY_FLOOR_TOKEN", raising=False)
    config.floor_url, config.floor_token = floor.url, TEAM_TOKEN
    return config


def _run(config, target_repo, **roles):
    runner = FakeRunner(**({"planner": plan_ok, "tester": write_tests,
                            "implementer": implement_ok, "reviewer": review_pass} | roles))
    app = create_app(config, runner=runner, start_worker=False)
    client = TestClient(app)
    run_id = client.post("/api/runs", json={"repo": str(target_repo),
                                            "request": "Add a mul(a, b) function"}).json()["id"]
    app.state.worker.drain()
    return app, client, client.get(f"/api/runs/{run_id}").json()


def test_successful_run_follows_the_reporting_guide(floor_config, floor, target_repo):
    app, client, run = _run(floor_config, target_repo)
    assert run["status"] == "done"
    done = floor.wait_for("done")

    # 1. At the start: the stages, in order, with the current stage.
    first = floor.messages[0]
    assert first["type"] == "pipeline" and first["stages"] == STAGES
    assert first["stage"] == "understand" and first["status"] == "working"
    assert 1 <= len(STAGES) <= 20 and all(len(s) <= 30 for s in STAGES)
    assert len(set(STAGES)) == len(STAGES)

    # Every message is authorised, and every stage is one of our stages.
    assert floor.auth and all(a == f"Bearer {TEAM_TOKEN}" for a in floor.auth)
    assert all(m["stage"] in STAGES for m in floor.messages if "stage" in m)
    assert all(len(m.get("now", "")) <= 200 for m in floor.messages)
    changes = [m["stage"] for m in floor.messages if m["type"] == "stage_change"]
    assert changes == ["understand", "plan", "write_tests", "implement", "gates", "review",
                       "commit"]  # a local repo has no push

    # 3. At the end: done, with an honest summary and running totals.
    assert done["status"] == "done" and done["human_interventions"] == 0
    assert "shipped" in done["message"] and "tests passing" in done["message"]
    assert done["tests"]["failed"] == 0 and done["tests"]["passed"] >= 2
    assert done["agents_active"] == 0
    assert done["usage"]["llm_calls"] == 4
    model = done["usage"]["by_model"][0]
    assert model == {"model": "qwen3.5:9b", "input_tokens": 4000, "output_tokens": 200}
    assert "cost_usd" not in model  # local model: tokens only

    # The board's health shows the reporter, and the token is never logged.
    health = client.get("/api/health").json()["floor"]
    assert health["enabled"] and health["last"]["code"] == 202
    log = (app.state.reporter.log_path).read_text()
    assert TEAM_TOKEN not in log and TEAM_TOKEN not in json.dumps(health)


def test_failed_run_reports_blocked_and_never_done(floor_config, floor, target_repo):
    _, _, run = _run(floor_config, target_repo, implementer=implement_nothing)
    assert run["status"] == "failed"
    time.sleep(0.2)
    assert "done" not in floor.types()
    assert floor.messages[-1]["status"] == "blocked"
    assert "RUN-001 stopped" in floor.messages[-1]["now"]


def test_floor_being_down_never_breaks_the_factory(config, target_repo, monkeypatch):
    monkeypatch.delenv("FACTORY_FLOOR_TOKEN", raising=False)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]  # closed again before use: nothing listens here
    config.floor_url, config.floor_token = f"http://127.0.0.1:{port}/v1/events", TEAM_TOKEN
    config.floor_timeout_s = 0.5
    app, _, run = _run(config, target_repo)
    assert run["status"] == "done"
    app.state.reporter.done_retry_for_s = 0  # stop the background retries
    assert "error" in app.state.reporter.last["detail"]


def test_rejected_done_is_not_retried_forever(floor_config, floor, target_repo):
    floor.code = 400
    app, _, _ = _run(floor_config, target_repo)
    floor.wait_for("done")
    time.sleep(0.3)
    assert floor.types().count("done") == 1  # 400 means fix the message, not retry it
    assert "not in your stages" in app.state.reporter.last["detail"]


def _reporter(floor, **kw) -> FloorReporter:
    return FloorReporter(floor.url, TEAM_TOKEN, lambda: {"agent_calls": 1}, "m",
                         log_dir=kw.pop("log_dir"), **kw)


def test_rate_limit_stays_under_30_a_minute(floor, tmp_path):
    rep = _reporter(floor, log_dir=tmp_path)
    sent = [rep.send({"type": "heartbeat"}) for _ in range(40)]
    assert sum(code == 202 for code in sent) == 28
    assert rep.send({"type": "done"}, force=True) == 202  # done is never dropped


def test_heartbeats_start_with_the_server_not_with_the_first_run(floor, tmp_path):
    """The screen marks a tile STALLED after 3 minutes of silence; an idle factory is alive."""
    rep = _reporter(floor, log_dir=tmp_path, heartbeat_s=0.05)
    rep.start()
    first = floor.wait_for("pipeline")
    assert first["status"] == "waiting_on_human" and first["stages"] == STAGES
    assert "waiting for a feature request" in first["now"] and first["agents_active"] == 0
    floor.wait_for("heartbeat")
    rep.stop()
    beats = [m for m in floor.messages if m["type"] == "heartbeat"]
    assert beats and all(b["status"] == "waiting_on_human" for b in beats)
    assert "done" not in floor.types()  # idle never claims to be finished


def test_a_restart_never_clears_a_finish_time_or_hides_a_failure(floor, tmp_path):
    rep = _reporter(floor, log_dir=tmp_path, heartbeat_s=60)
    rep.state["status"] = "done"  # an earlier run shipped
    rep.start()
    floor.wait_for("pipeline")
    rep.stop()
    assert all(m["status"] == "done" for m in floor.messages)  # not "working", not "waiting"

    blocked = _reporter(floor, log_dir=tmp_path, heartbeat_s=60)
    blocked.state["status"] = "blocked"
    floor.messages.clear()
    blocked.start()
    floor.wait_for("pipeline")
    blocked.stop()
    assert floor.messages[0]["status"] == "blocked"


def test_a_run_moves_the_idle_factory_to_working(floor, tmp_path):
    from factory.store import Run
    rep = _reporter(floor, log_dir=tmp_path, heartbeat_s=60)
    rep.start()
    floor.wait_for("pipeline")
    rep.run_started(Run(id="RUN-001", request="x", repo="/r", project="p"))
    rep.stop()
    assert [m["status"] for m in floor.messages if m["type"] == "pipeline"] == [
        "waiting_on_human", "working"]


@pytest.mark.parametrize("output,expected", [
    ("=== 41 passed, 3 failed in 1.2s ===", {"passed": 41, "failed": 3}),
    ("2 passed in 0.10s", {"passed": 2, "failed": 0}),
    ("1 failed, 1 passed, 1 error", {"passed": 1, "failed": 2}),
    ("Tests:       1 failed, 41 passed, 42 total", {"passed": 41, "failed": 1}),
    ("  41 passing (2s)\n  3 failing", {"passed": 41, "failed": 3}),
    ("--- PASS: TestA\n--- FAIL: TestB\nok  \tpkg\t0.1s", {"passed": 2, "failed": 1}),
    ("no tests ran", None),
])
def test_parse_test_counts(output, expected):
    assert parse_test_counts(output) == expected


def test_reporting_is_off_without_url_or_token(config, monkeypatch):
    monkeypatch.delenv("FACTORY_FLOOR_TOKEN", raising=False)
    client = TestClient(create_app(config, runner=FakeRunner(), start_worker=False))
    assert client.get("/api/health").json()["floor"] == {"enabled": False}


def test_env_token_wins_and_floor_check_sends_the_stages(config, floor, tmp_path, monkeypatch,
                                                         capsys):
    monkeypatch.setenv("FACTORY_FLOOR_TOKEN", TEAM_TOKEN)
    cfg = tmp_path / "c.yaml"
    cfg.write_text(f"runs_dir: {tmp_path / 'runs'}\nfloor_url: {floor.url}\n"
                   f"floor_token: wrong-token\nenv_file: {tmp_path / 'no-env-file'}\n")
    assert cli_main(["--config", str(cfg), "floor-check"]) == 0
    msg = floor.messages[0]
    assert floor.auth == [f"Bearer {TEAM_TOKEN}"]
    assert msg["type"] == "pipeline" and msg["stages"] == STAGES
    assert msg["status"] == "waiting_on_human"
    assert "-> 202" in capsys.readouterr().out


@pytest.mark.parametrize("spelling", ["factoor_floor", "factory_floor"])
def test_floor_settings_come_from_the_env_file(config, tmp_path, monkeypatch, spelling):
    monkeypatch.delenv("FACTORY_FLOOR_TOKEN", raising=False)
    monkeypatch.delenv("FACTORY_FLOOR_URL", raising=False)
    env = tmp_path / ".env.txt"
    env.write_text(f"{spelling}_token={TEAM_TOKEN}\n"
                   f"{spelling}_endpoint=https://floor.example.test/v1/events\n"
                   f"{spelling}_header=Authorization: Bearer {TEAM_TOKEN}\n")
    config.env_file = str(env)
    config.floor_url = config.floor_token = None
    cfg = apply_env(config)
    assert cfg.floor_url == "https://floor.example.test/v1/events"
    assert cfg.floor_team_token() == TEAM_TOKEN
    assert create_reporter(cfg, dict).enabled is True

    monkeypatch.setenv("FACTORY_FLOOR_TOKEN", "from-the-environment")  # env var wins
    assert apply_env(cfg).floor_team_token() == "from-the-environment"


def test_yaml_beats_the_env_file(config, tmp_path):
    """A URL in config.yaml must not be replaced by the env file (that once sent a test's
    message to the real Floor endpoint)."""
    env = tmp_path / ".env.txt"
    env.write_text("factoor_floor_endpoint=https://real.example.test/v1/events\n"
                   "factoor_floor_token=ft_from_file\n")
    config.env_file = str(env)
    config.floor_url, config.floor_token = "http://127.0.0.1:1/v1/events", "ft_from_yaml"
    cfg = apply_env(config)
    assert cfg.floor_url == "http://127.0.0.1:1/v1/events"
    assert cfg.floor_team_token() == "ft_from_yaml"


def test_requests_send_an_identifying_user_agent(floor, tmp_path):
    """The real Floor server is behind Cloudflare, which blocks Python's default agent (1010)."""
    rep = _reporter(floor, log_dir=tmp_path)
    assert rep.send({"type": "heartbeat"}) == 202
    assert floor.agents == ["software-factory/0.2.0"]
