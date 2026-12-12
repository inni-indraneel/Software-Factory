import json
import shutil

import pytest

from factory import gates
from factory.agents import OpencodeRunner, parse_opencode_events, session_id_from_events
from factory.config import PACKAGE_DIR, Config, load_config
from factory.prompts import extract_json, parse_plan, parse_review
from factory.repo import changed_files, detect_test_command, diff


def test_parse_opencode_events_reads_text_tokens_and_tools():
    lines = [
        {"type": "step_start", "part": {}},
        {"type": "tool_use", "part": {"tool": "write"}},
        {"type": "text", "part": {"text": "PONG"}},
        {"type": "step_finish", "part": {"tokens": {"input": 17186, "output": 38,
                                                     "reasoning": 2}}},
    ]
    out = "\n".join(json.dumps(x) for x in lines) + "\nnot json\n"
    assert parse_opencode_events(out) == ("PONG", 17186, 40, 1)


def test_session_id_and_continue_command():
    out = '\n'.join([
        "garbage",
        json.dumps({"type": "step_start", "sessionID": "ses_abc", "part": {}}),
    ])
    assert session_id_from_events(out) == "ses_abc"
    assert session_id_from_events("nothing") is None
    runner = OpencodeRunner(Config(opencode_bin="oc", model="ollama/m"))
    assert runner.command("hi") == ["oc", "run", "--format", "json", "--pure", "-m", "ollama/m",
                                    "hi"]
    assert runner.command("hi", "ses_abc")[-3:] == ["--session", "ses_abc", "hi"]


def test_opencode_config_denies_instead_of_asking():
    # An "ask" in non-interactive `opencode run` is auto-rejected and ends the agent's turn.
    data = json.loads((PACKAGE_DIR / "opencode.ollama.json").read_text())
    assert data["permission"]["external_directory"] == "deny"
    assert data["permission"]["doom_loop"] == "deny"


def test_extract_json_prefers_last_fenced_block():
    text = 'thinking {"a": 1}\n```json\n{"verdict": "pass"}\n```'
    assert extract_json(text) == {"verdict": "pass"}


@pytest.mark.parametrize("text", [
    '{"verdict":"pass","issues":[]',  # the real RUN-001 reviewer reply
    '```json\n{"verdict": "pass", "issues": [\n```',
    'Verdict below\n{"verdict": "pass", "issues": ["needs a \\"docstring\\""',
])
def test_parse_review_repairs_truncated_json(text):
    assert parse_review(text)["verdict"] == "pass"


def test_parse_plan_falls_back_to_request():
    plan = parse_plan("no json here", "Add X")
    assert plan["summary"] == "Add X" and plan["acceptance_criteria"] == ["Add X"]
    assert plan["parsed"] is False


def test_parse_review_inconclusive_on_garbage():
    assert parse_review("looks fine to me")["verdict"] == "inconclusive"
    assert parse_review('{"verdict": "FAIL", "issues": "x"}') == {"verdict": "fail",
                                                                   "issues": ["x"]}


def test_secrets_gate_only_checks_added_lines():
    diff = "+++ b/a.py\n-key = 'AKIAABCDEFGHIJKLMNOP'\n+x = 1\n"
    assert gates.secrets_gate(diff, [r"AKIA[0-9A-Z]{16}"]).passed
    diff_bad = "+key = 'AKIAABCDEFGHIJKLMNOP'\n"
    assert not gates.secrets_gate(diff_bad, [r"AKIA[0-9A-Z]{16}"]).passed


@pytest.mark.parametrize("path,expected", [
    ("tests/test_api.py", True), ("src/foo_test.go", True), ("web/a.test.ts", True),
    ("pkg/__tests__/x.js", True), ("src/api.py", False), ("README.md", False),
])
def test_is_test_path(path, expected):
    assert gates.is_test_path(path) is expected


def test_scope_gate_is_advisory():
    result = gates.scope_gate(["calc.py", "other.py", "tests/test_x.py"], ["calc.py"])
    assert not result.passed and not result.blocking and "other.py" in result.detail


def test_detect_test_command(tmp_path):
    assert detect_test_command(tmp_path) is None
    (tmp_path / "pyproject.toml").write_text("")
    python = "python" if shutil.which("python") else "python3"
    assert detect_test_command(tmp_path) == f"{python} -m pytest -q"
    (tmp_path / "package.json").write_text('{"scripts": {"test": "jest"}}')
    assert detect_test_command(tmp_path) == "npm test --silent"


def test_changed_files_skips_junk_but_keeps_real_files(target_repo):
    (target_repo / "__pycache__").mkdir()
    (target_repo / "__pycache__" / "calc.cpython-315.pyc").write_bytes(b"\0")
    (target_repo / "tests" / "__pycache__").mkdir()
    (target_repo / "tests" / "__pycache__" / "x.pyc").write_bytes(b"\0")
    (target_repo / ".pytest_cache").mkdir()
    (target_repo / ".pytest_cache" / "README.md").write_text("cache")
    (target_repo / "node_modules" / "pkg").mkdir(parents=True)
    (target_repo / "node_modules" / "pkg" / "index.js").write_text("")
    (target_repo / ".DS_Store").write_bytes(b"\0")
    (target_repo / "coverage" / "lcov-report").mkdir(parents=True)
    (target_repo / "coverage" / "clover.xml").write_text("<coverage/>")
    (target_repo / "coverage" / "lcov-report" / "index.html").write_text("<html/>")
    (target_repo / "htmlcov").mkdir()
    (target_repo / "htmlcov" / "index.html").write_text("<html/>")
    (target_repo / "new_module.py").write_text("X = 1\n")
    (target_repo / "calc.py").write_text("def add(a, b):\n    return b + a\n")

    assert sorted(changed_files(target_repo)) == ["calc.py", "new_module.py"]
    assert "__pycache__" not in diff(target_repo)


def test_load_config_rejects_unknown_keys(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("model: x\nbogus: 1\n")
    with pytest.raises(ValueError, match="bogus"):
        load_config(p)
    p.write_text("max_attempts: 5\n")
    assert load_config(p).max_attempts == 5
