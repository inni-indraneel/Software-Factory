import json

import pytest
from fastapi.testclient import TestClient

from factory import gates
from factory.agents import REMOTE_KEY_ENV, AgentResult, OpencodeRunner
from factory.config import DEFAULT_SECRET_PATTERNS, Config, apply_env, read_env_file
from factory.floor import FloorReporter
from factory.pipeline import Pipeline
from factory.server import create_app
from factory.settings import RuntimeSettings
from factory.store import RunStore

from .conftest import FakeRunner, implement_ok, plan_ok, review_pass, write_tests

FAKE_LLM = "llm_" + "a1" * 20  # made-up tokens in the event's formats
FAKE_FT = "ft_" + "b2" * 24


@pytest.fixture
def env_file(tmp_path, monkeypatch):
    for var in ("THERIXAI_API_KEY", "THERIXAI_BASE_URL", "THERIXAI_MODEL"):
        monkeypatch.delenv(var, raising=False)
    path = tmp_path / ".env.txt"
    path.write_text(f"llm_token={FAKE_LLM}\nllm_base_URL=https://llm.example.test/v1\n"
                    "llm_model=coder-x\n\n# comment\nfactoor_floor_token=" + FAKE_FT + "\n")
    return path


@pytest.fixture
def remote_config(config, env_file):
    config.env_file = str(env_file)
    return apply_env(config)


def test_env_file_fills_remote_settings(remote_config, monkeypatch):
    assert remote_config.llm_token == FAKE_LLM
    assert remote_config.llm_base_url == "https://llm.example.test/v1"
    assert remote_config.remote_model() == "therixai/coder-x"
    assert read_env_file("missing.env") == {}
    monkeypatch.setenv("THERIXAI_API_KEY", "llm_" + "c3" * 20)
    assert apply_env(remote_config).llm_token == "llm_" + "c3" * 20  # environment wins


def test_toggle_is_saved_and_validated(remote_config, config):
    s = RuntimeSettings(remote_config)
    assert s.mode == "ollama" and s.current_model() == remote_config.model
    s.set_mode("therixai")
    assert s.current_model() == "therixai/coder-x"
    assert RuntimeSettings(remote_config).mode == "therixai"  # survives a restart
    with pytest.raises(ValueError, match="one of"):
        s.set_mode("gpt")

    no_token = Config(runs_dir=config.runs_dir, env_file="nope.env")
    assert RuntimeSettings(no_token).mode == "ollama"  # saved choice can't be used
    with pytest.raises(ValueError, match="No TherixAI token"):
        RuntimeSettings(no_token).set_mode("therixai")


def test_remote_key_only_reaches_remote_calls(remote_config, monkeypatch):
    monkeypatch.setenv(REMOTE_KEY_ENV, "inherited-from-shell")
    runner = OpencodeRunner(remote_config)
    assert REMOTE_KEY_ENV not in runner.env_for(remote_config.model)
    assert runner.env_for("therixai/coder-x")[REMOTE_KEY_ENV] == FAKE_LLM
    assert runner.command("hi", model="therixai/coder-x")[6] == "therixai/coder-x"

    written = runner.opencode_config.read_text()
    assert FAKE_LLM not in written  # the key is referenced, not stored
    provider = json.loads(written)["provider"]["therixai"]
    assert provider["options"] == {"baseURL": "https://llm.example.test/v1",
                                   "apiKey": "{env:THERIXAI_API_KEY}"}
    assert provider["models"]["coder-x"]["tools"] is True
    assert "ollama" in json.loads(written)["provider"]


def test_settings_api(remote_config):
    client = TestClient(create_app(remote_config, runner=FakeRunner(), start_worker=False))
    got = client.get("/api/settings").json()
    assert got["model_mode"] == "ollama" and got["therixai_ready"] is True
    assert FAKE_LLM not in json.dumps(got)
    put = client.put("/api/settings", json={"model_mode": "therixai"})
    assert put.status_code == 200 and put.json()["current_model"] == "therixai/coder-x"
    assert client.get("/api/health").json()["model"] == "therixai/coder-x"
    assert client.put("/api/settings", json={"model_mode": "x"}).status_code == 400


def test_settings_api_without_token(config, monkeypatch):
    monkeypatch.delenv("THERIXAI_API_KEY", raising=False)
    config.env_file = "nope.env"
    client = TestClient(create_app(config, runner=FakeRunner(), start_worker=False))
    assert client.get("/api/settings").json()["therixai_ready"] is False
    res = client.put("/api/settings", json={"model_mode": "therixai"})
    assert res.status_code == 400 and "No TherixAI token" in res.text


class SwitchingRunner(FakeRunner):
    """Planner and tester on the local model, the rest on the remote one."""

    def run(self, role, prompt, workdir, session_id=None, log_path=None) -> AgentResult:
        result = super().run(role, prompt, workdir, session_id, log_path)
        result.model = "ollama/m-local" if role in ("planner", "tester") else "therixai/m-remote"
        return result


def test_usage_is_split_per_model_and_reported(config, target_repo, tmp_path):
    store = RunStore(config.runs_dir)
    runner = SwitchingRunner(planner=plan_ok, tester=write_tests, implementer=implement_ok,
                             reviewer=review_pass)
    run = Pipeline(store, config, runner).execute(store.create("Add mul", str(target_repo)))
    assert run.status == "done"
    assert run.usage["by_model"] == {
        "ollama/m-local": {"calls": 2, "tokens_in": 2000, "tokens_out": 100},
        "therixai/m-remote": {"calls": 2, "tokens_in": 2000, "tokens_out": 100},
    }
    reporter = FloorReporter("http://127.0.0.1:9/x", "t", store.usage_totals, "m-local",
                             log_dir=tmp_path)
    assert reporter._usage() == {"llm_calls": 4, "by_model": [
        {"model": "m-local", "input_tokens": 2000, "output_tokens": 100},
        {"model": "m-remote", "input_tokens": 2000, "output_tokens": 100},
    ]}


def test_secrets_gate_catches_event_tokens():
    for token in (FAKE_LLM, FAKE_FT):
        result = gates.secrets_gate(f'+API_KEY = "{token}"\n', DEFAULT_SECRET_PATTERNS)
        assert not result.passed


def test_agent_start_records_the_model(config, target_repo):
    class ToggleRunner(FakeRunner):
        model_fn = staticmethod(lambda: "therixai/m-remote")

    store = RunStore(config.runs_dir)
    runner = ToggleRunner(planner=plan_ok, tester=write_tests, implementer=implement_ok,
                          reviewer=review_pass)
    run = Pipeline(store, config, runner).execute(store.create("Add mul", str(target_repo)))
    starts = [e for e in store.events(run.id) if e["type"] == "agent_start"]
    assert starts and all(e["model"] == "therixai/m-remote" for e in starts)


def test_opencode_free_mode_needs_no_token(config):
    no_token = Config(runs_dir=config.runs_dir, env_file="nope.env")
    s = RuntimeSettings(no_token)
    s.set_mode("opencode")
    assert s.current_model() == no_token.free_model
    assert s.current_model().startswith("opencode/")
    assert s.public()["models"]["opencode"] == no_token.free_model
    assert RuntimeSettings(no_token).mode == "opencode"  # survives a restart

    starts_free = Config(runs_dir=str(config.runs_dir) + "-free", env_file="nope.env",
                         model_mode="opencode")
    assert RuntimeSettings(starts_free).current_model() == starts_free.free_model


def test_opencode_free_agents_never_see_the_remote_key(remote_config):
    runner = OpencodeRunner(remote_config)
    env = runner.env_for(remote_config.free_model)
    assert REMOTE_KEY_ENV not in env


# -- the OpenCode API key ----------------------------------------------------------------------

FAKE_OC = "oc_" + "e5" * 24  # made-up OpenCode key


def test_opencode_key_comes_from_the_env_file_and_the_environment(config, tmp_path, monkeypatch):
    env = tmp_path / ".env.txt"
    env.write_text(f"opencode_apikey={FAKE_OC}\n")
    config.env_file = str(env)
    assert apply_env(config).opencode_api_key == FAKE_OC
    env.write_text(f"opencode_api_key={FAKE_OC}\n")  # the plainer spelling works too
    config.opencode_api_key = None
    assert apply_env(config).opencode_api_key == FAKE_OC
    monkeypatch.setenv("OPENCODE_API_KEY", "from-the-environment")
    assert apply_env(config).opencode_api_key == "from-the-environment"  # the environment wins


def test_the_opencode_key_only_reaches_opencode_calls(config, monkeypatch):
    monkeypatch.setenv("OPENCODE_API_KEY", "stray-copy-from-the-shell")
    config.opencode_api_key, config.llm_token = FAKE_OC, FAKE_LLM
    runner = OpencodeRunner(config)
    assert runner.env_for("opencode/deepseek-v4.1-flash-free")["OPENCODE_API_KEY"] == FAKE_OC
    for other in ("ollama/qwen3.5:9b", "therixai/qwen3-coder-next"):
        assert "OPENCODE_API_KEY" not in runner.env_for(other)  # not even the shell's own copy
    assert "THERIXAI_API_KEY" not in runner.env_for("opencode/deepseek-v4.1-flash-free")
    config.opencode_api_key = None  # no key: the free model still works, with nothing set
    assert "OPENCODE_API_KEY" not in runner.env_for("opencode/deepseek-v4.1-flash-free")


def test_known_secrets_cover_every_key_the_factory_holds(config):
    config.opencode_api_key, config.llm_token, config.floor_token = FAKE_OC, FAKE_LLM, FAKE_FT
    assert set(config.known_secrets()) == {FAKE_OC, FAKE_LLM, FAKE_FT}
    config.opencode_api_key = "short"  # too short to be a real key: never used for redaction
    assert "short" not in config.known_secrets()


def test_the_settings_api_says_whether_a_key_is_set_but_never_shows_it(config):
    config.opencode_api_key = FAKE_OC
    client = TestClient(create_app(config, runner=FakeRunner(), start_worker=False))
    got = client.get("/api/settings").json()
    assert got["opencode_key"] is True and FAKE_OC not in json.dumps(got)
    config.opencode_api_key = None
    client = TestClient(create_app(config, runner=FakeRunner(), start_worker=False))
    assert client.get("/api/settings").json()["opencode_key"] is False


def test_the_log_api_redacts_the_opencode_key(config, target_repo):
    config.opencode_api_key = FAKE_OC
    app = create_app(config, runner=FakeRunner(), start_worker=False)
    client = TestClient(app)
    run_id = client.post("/api/runs", json={"repo": str(target_repo), "request": "Add mul"}).json()["id"]
    folder = app.state.store.run_dir(run_id) / "logs"
    folder.mkdir()
    (folder / "01-planner.jsonl").write_text(
        json.dumps({"type": "text", "part": {"text": f"OPENCODE_API_KEY={FAKE_OC}"}}) + "\n")
    body = client.get(f"/api/runs/{run_id}/logs/01-planner.jsonl").text
    assert FAKE_OC not in body and "REDACTED" in body


def test_an_agent_that_writes_a_known_key_into_the_code_fails_the_run(config, target_repo):
    config.opencode_api_key = FAKE_OC  # a format no pattern knows: caught as a literal value

    def implement_leaking_the_key(workdir, prompt, n):
        implement_ok(workdir, prompt, n)
        calc = workdir / "calc.py"
        calc.write_text(calc.read_text() + f'\nAPI_KEY = "{FAKE_OC}"\n')
        return "ok"

    store = RunStore(config.runs_dir)
    runner = FakeRunner(planner=plan_ok, tester=write_tests, implementer=implement_leaking_the_key,
                        reviewer=review_pass)
    run = Pipeline(store, config, runner).execute(store.create("Add mul", str(target_repo)))
    assert run.status == "failed" and run.commit is None
    gate = next(g for g in run.gates if g["name"] == "no-secrets")
    assert not gate["passed"] and "Possible secrets added" in gate["detail"]


# -- OpenRouter ------------------------------------------------------------------------------------

FAKE_OR = "sk-or-v1-" + "9f" * 32  # made-up OpenRouter key
OR_MODEL = "meta/muse-ember-1.1:free"  # a model id with a slash and a colon, like the real one


@pytest.fixture
def or_config(config, tmp_path):
    env = tmp_path / ".env.txt"
    env.write_text(f"openrouter_apikey={FAKE_OR}\nopenrouter_model={OR_MODEL}\n")
    config.env_file = str(env)
    return apply_env(config)


def test_openrouter_settings_come_from_the_env_file(or_config, config, tmp_path, monkeypatch):
    assert or_config.openrouter_ready()
    assert or_config.openrouter_api_key == FAKE_OR and or_config.openrouter_model == OR_MODEL
    assert or_config.openrouter_full_model() == f"openrouter/{OR_MODEL}"
    assert FAKE_OR in or_config.known_secrets()

    env = tmp_path / "other.env"  # the plainer spelling, and a model id that already has the prefix
    env.write_text(f"openrouter_api_key={FAKE_OR}\nopenrouter_model=openrouter/{OR_MODEL}\n")
    config.env_file, config.openrouter_api_key, config.openrouter_model = str(env), None, None
    assert apply_env(config).openrouter_model == OR_MODEL
    monkeypatch.setenv("OPENROUTER_MODEL", "vendor/other:free")
    assert apply_env(config).openrouter_model == "vendor/other:free"  # the environment wins


def test_openrouter_needs_both_a_key_and_a_model(config):
    assert not config.openrouter_ready()
    config.openrouter_api_key = FAKE_OR
    assert not config.openrouter_ready()
    config.openrouter_model = OR_MODEL
    assert config.openrouter_ready()


def test_the_openrouter_key_only_reaches_openrouter_calls(or_config, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "stray-copy-from-the-shell")
    runner = OpencodeRunner(or_config)
    assert runner.env_for(f"openrouter/{OR_MODEL}")["OPENROUTER_API_KEY"] == FAKE_OR
    for other in ("ollama/m", "opencode/deepseek-v4.1-flash-free", "therixai/x"):
        assert "OPENROUTER_API_KEY" not in runner.env_for(other)
    assert "OPENROUTER_API_KEY" not in runner.env_for("opencode/x")  # nor the shell's own copy
    assert FAKE_OR not in json.dumps({k: v for k, v in runner.env_for("ollama/m").items()})


def test_the_runtime_config_defines_openrouter_without_the_key(or_config):
    """Works with OpenRouter alone: no TherixAI token is needed for the provider to exist."""
    or_config.llm_token = None
    path = OpencodeRunner(or_config).opencode_config
    text = path.read_text()
    assert FAKE_OR not in text
    provider = json.loads(text)["provider"]["openrouter"]
    assert provider["options"] == {"baseURL": "https://openrouter.ai/api/v1",
                                   "apiKey": "{env:OPENROUTER_API_KEY}"}
    assert provider["models"][OR_MODEL]["tools"] is True
    assert "therixai" not in json.loads(text)["provider"]


def test_selecting_openrouter_through_the_settings_api(or_config):
    client = TestClient(create_app(or_config, runner=FakeRunner(), start_worker=False))
    got = client.get("/api/settings").json()
    assert got["openrouter_ready"] is True and got["models"]["openrouter"] == f"openrouter/{OR_MODEL}"
    assert FAKE_OR not in json.dumps(got)
    put = client.put("/api/settings", json={"model_mode": "openrouter"})
    assert put.status_code == 200 and put.json()["current_model"] == f"openrouter/{OR_MODEL}"
    assert client.get("/api/health").json()["model"] == f"openrouter/{OR_MODEL}"


def test_openrouter_cannot_be_selected_without_setup_and_a_lost_key_falls_back(config, or_config):
    from factory.config import Config
    bare = Config(runs_dir=config.runs_dir + "-bare", env_file="nope.env")  # nothing set up
    client = TestClient(create_app(bare, runner=FakeRunner(), start_worker=False))
    res = client.put("/api/settings", json={"model_mode": "openrouter"})
    assert res.status_code == 400 and "OpenRouter is not set up" in res.text
    assert client.get("/api/settings").json()["openrouter_ready"] is False

    RuntimeSettings(or_config).set_mode("openrouter")  # saved while the key existed...
    or_config.openrouter_api_key = None  # ...and later removed
    assert RuntimeSettings(or_config).mode == "ollama"


def test_the_log_api_and_the_secrets_gate_cover_the_openrouter_key(or_config, target_repo):
    app = create_app(or_config, runner=FakeRunner(), start_worker=False)
    client = TestClient(app)
    run_id = client.post("/api/runs", json={"repo": str(target_repo), "request": "Add mul"}).json()["id"]
    folder = app.state.store.run_dir(run_id) / "logs"
    folder.mkdir()
    (folder / "01-planner.jsonl").write_text(
        json.dumps({"type": "text", "part": {"text": f"key {FAKE_OR}"}}) + "\n")
    body = client.get(f"/api/runs/{run_id}/logs/01-planner.jsonl").text
    assert FAKE_OR not in body and "REDACTED" in body

    def implement_leaking_the_key(workdir, prompt, n):
        implement_ok(workdir, prompt, n)
        calc = workdir / "calc.py"
        calc.write_text(calc.read_text() + f'\nKEY = "{FAKE_OR}"\n')
        return "ok"

    store = RunStore(or_config.runs_dir)
    runner = FakeRunner(planner=plan_ok, tester=write_tests, implementer=implement_leaking_the_key,
                        reviewer=review_pass)
    run = Pipeline(store, or_config, runner).execute(store.create("Add mul", str(target_repo)))
    assert run.status == "failed" and not next(g for g in run.gates if g["name"] == "no-secrets")["passed"]


def test_floor_reports_the_model_name_without_only_the_provider_prefix(tmp_path):
    from factory.floor import FloorReporter
    usage = lambda: {"agent_calls": 1, "tokens_in": 10, "tokens_out": 2,
                     "by_model": {f"openrouter/{OR_MODEL}": {"calls": 1, "tokens_in": 10, "tokens_out": 2}}}
    reporter = FloorReporter("http://127.0.0.1:9/x", "t", usage, "m", log_dir=tmp_path)
    assert reporter._usage()["by_model"][0]["model"] == OR_MODEL  # the "meta/" part is kept
