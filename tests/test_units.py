from datetime import UTC, datetime, timedelta

import pytest

from factory.llm import parse_json
from factory.questions import answer_question, ask, expire, pending
from factory.tools import ToolBox, ToolError, Workspace, is_allowed

# --- JSON parsing from open-model replies

def test_parse_json_handles_fences():
    assert parse_json('```json\n{"a": 1}\n```') == {"a": 1}


def test_parse_json_handles_prose_around_object():
    assert parse_json('Sure! {"verdict": "approve", "reasons": []} thanks') == {"verdict": "approve", "reasons": []}


def test_parse_json_handles_braces_inside_strings():
    assert parse_json('{"spec": "use {x} here"}') == {"spec": "use {x} here"}


def test_parse_json_rejects_text_without_object():
    with pytest.raises(ValueError):
        parse_json("no json here")


# --- sandbox and allowlist

def test_paths_cannot_escape_workspace(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    ws = Workspace(root)
    for bad in ("../outside.txt", "/etc/passwd", ".git/config"):
        with pytest.raises(ToolError):
            ws.resolve(bad)


def test_symlink_escape_is_blocked(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("nope")
    (root / "link").symlink_to(outside)
    with pytest.raises(ToolError):
        Workspace(root).resolve("link/secret.txt")


def test_write_then_read_inside_workspace(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    box = ToolBox(Workspace(root))
    box.execute("write_file", {"path": "a/b.txt", "content": "hi"})
    assert box.execute("read_file", {"path": "a/b.txt"}) == "hi"


def test_sandbox_errors_come_back_as_text(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    box = ToolBox(Workspace(root))
    assert box.execute("read_file", {"path": "../x"}).startswith("ERROR")


def test_allowlist_matching():
    assert is_allowed("pytest -q", ["pytest"])
    assert not is_allowed("rm -rf .", ["pytest"])
    assert not is_allowed("python -c 'import os'", ["python -m pytest"])
    assert is_allowed("/usr/bin/python3.15 -m pytest -q", ["python -m pytest"])
    assert not is_allowed("", ["pytest"])


def test_run_command_rejects_unlisted(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    with pytest.raises(ToolError):
        Workspace(root, allowed_commands=["pytest"]).run_command("ls")


# --- questions

def _state():
    return {"run_id": "r1", "questions": [], "answers": [], "assumptions": [], "auto_decided": []}


def test_question_limit_forces_decision(cfg):
    cfg["human"]["max_questions_per_run"] = 1
    state = _state()
    q1, wait1 = ask(state, cfg, "spec", {"question": "A?", "options": ["x", "y"], "recommended": "x"})
    q2, wait2 = ask(state, cfg, "spec", {"question": "B?", "options": ["x", "y"], "recommended": "y"})
    assert wait1 is True
    assert wait2 is False
    assert q2["decided_by"] == "limit" and q2["answer"] == "y"
    assert any("limit" in a for a in state["assumptions"])


def test_answer_then_cannot_answer_twice(cfg):
    state = _state()
    q, _ = ask(state, cfg, "spec", {"question": "A?", "options": ["x"], "recommended": "x"})
    answer_question(state, q["id"], "x")
    with pytest.raises(ValueError):
        answer_question(state, q["id"], "again")


def test_timeout_takes_recommended(cfg):
    cfg["human"]["timeout_minutes"] = 1
    state = _state()
    q, _ = ask(state, cfg, "spec", {"question": "A?", "options": ["x", "y"], "recommended": "y", "key": "k"})
    q["created_at"] = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    decided = expire(state, cfg)
    assert decided and decided[0]["answer"] == "y"
    assert decided[0]["decided_by"] == "timeout"
    assert pending(state) == []


def test_no_timeout_when_disabled(cfg):
    cfg["human"]["timeout_minutes"] = 0
    state = _state()
    q, _ = ask(state, cfg, "spec", {"question": "A?"})
    q["created_at"] = (datetime.now(UTC) - timedelta(days=3)).isoformat()
    assert expire(state, cfg) == []


def test_config_validation_requires_sections_and_roles():
    from factory.config import validate
    with pytest.raises(ValueError):
        validate({"models": {"coder": {}, "reviewer": {}}})
    with pytest.raises(ValueError):
        validate({"retries": {}, "targets": {}, "tools": {}, "human": {}, "dashboard": {}, "models": {"coder": {}}})


def test_parse_json_ignores_reasoning_block_with_braces():
    from factory.llm import parse_json
    reply = '<think>maybe {"verdict": "x"} or { not json</think>{"verdict": "approve", "reasons": []}'
    assert parse_json(reply) == {"verdict": "approve", "reasons": []}
