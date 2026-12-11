import json
import shlex
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from factory.orchestrator import Orchestrator
from factory.questions import expire
from tests.conftest import ScriptedRouter

QUESTION = json.dumps({"question": {
    "question": "Should it accept floats?", "why": "changes the function signature",
    "options": ["yes", "no"], "recommended": "yes", "key": "",
}})
SPEC = json.dumps({"spec": "Add multiply(a, b).", "assumptions": ["integers only"]})


def make(cfg, tmp_path, router=None, dry_run=False):
    return Orchestrator(cfg, runs_dir=tmp_path / "runs", dry_run=dry_run, router=router)


def approve_gate(orch, st, answer="approve"):
    """Answer the approval gate if the run is waiting there, then return the resumed run state."""
    gate = next((q for q in st["questions"] if q.get("gate") and q["status"] == "pending"), None)
    if gate is None:
        return st
    orch.answer(st["run_id"], gate["id"], answer)
    return orch.run(st["run_id"])


def test_dry_run_waits_at_approval_then_completes(cfg, repo, tmp_path):
    orch = make(cfg, tmp_path, dry_run=True)
    st = orch.run(orch.create_run("Add a multiply function", str(repo))["run_id"])
    assert st["status"] == "waiting_for_human"
    assert st["stage"] == "approval"
    st = approve_gate(orch, st)
    assert st["status"] == "completed", st["failure_reason"]
    assert st["merge_ready"] is True
    assert Path(st["report_path"]).exists()
    assert "approved by a human" in Path(st["report_path"]).read_text(encoding="utf-8")
    branches = subprocess.run(["git", "-C", str(repo), "branch", "--list", st["branch"]],
                              capture_output=True, text=True).stdout
    assert st["branch"] in branches
    names = [g["gate"] for g in st["gates"]]
    assert "tests" in names and "lint" in names
    lint = next(g for g in st["gates"] if g["gate"] == "lint")
    assert lint["skipped"] is True
    assert any("lint" in a for a in st["assumptions"])
    events = (orch.run_dir(st["run_id"]) / "events.jsonl").read_text()
    assert '"kind": "gate"' in events
    assert '"kind": "exchange"' in events
    assert '"kind": "approved"' in events
    assert (orch.run_dir(st["run_id"]) / "spec.md").exists()


def test_approval_is_never_decided_by_limit_or_timeout(cfg, repo, tmp_path):
    cfg["human"]["max_questions_per_run"] = 0
    cfg["human"]["timeout_minutes"] = 1
    orch = make(cfg, tmp_path, dry_run=True)
    st = orch.run(orch.create_run("Add multiply", str(repo))["run_id"])
    assert st["status"] == "waiting_for_human"
    gate = st["questions"][-1]
    assert gate["gate"] is True and gate["status"] == "pending"
    assert gate["recommended"] == "reject"
    gate["created_at"] = (datetime.now(UTC) - timedelta(minutes=60)).isoformat()
    orch.save(st)
    assert expire(st, cfg) == []
    assert orch.run(st["run_id"])["status"] == "waiting_for_human"


def test_rejecting_at_the_gate_fails_the_run(cfg, repo, tmp_path):
    orch = make(cfg, tmp_path, dry_run=True)
    st = orch.run(orch.create_run("Add multiply", str(repo))["run_id"])
    st = approve_gate(orch, st, answer="reject")
    assert st["status"] == "failed"
    assert "not approved by a human" in st["failure_reason"]
    assert st["report_path"] == ""


def test_question_pauses_then_resumes_after_restart(cfg, repo, tmp_path):
    router = ScriptedRouter({"planner.spec": [QUESTION, SPEC]})
    orch = make(cfg, tmp_path, router=router, dry_run=True)
    run_id = orch.create_run("Add multiply", str(repo))["run_id"]
    st = orch.run(run_id)
    assert st["status"] == "waiting_for_human"
    question = st["questions"][0]
    assert question["status"] == "pending"

    # A fresh orchestrator, as after a crash or restart, answers and resumes the same run.
    fresh = make(cfg, tmp_path, router=ScriptedRouter({}), dry_run=True)
    fresh.answer(run_id, question["id"], "no")
    st = approve_gate(fresh, fresh.run(run_id))
    assert st["status"] == "completed", st["failure_reason"]
    assert any(a["answer"] == "no" for a in st["answers"])


def test_question_limit_decides_and_continues(cfg, repo, tmp_path):
    cfg["human"]["max_questions_per_run"] = 1
    router = ScriptedRouter({"planner.spec": [QUESTION, QUESTION, SPEC]})
    orch = make(cfg, tmp_path, router=router, dry_run=True)
    run_id = orch.create_run("Add multiply", str(repo))["run_id"]
    st = orch.run(run_id)
    assert st["status"] == "waiting_for_human"
    orch.answer(run_id, st["questions"][0]["id"], "yes")
    st = approve_gate(orch, orch.run(run_id))
    assert st["status"] == "completed", st["failure_reason"]
    assert any(d["decided_by"] == "limit" for d in st["auto_decided"])


def test_timeout_resumes_with_recommended_option(cfg, repo, tmp_path):
    cfg["human"]["timeout_minutes"] = 1
    router = ScriptedRouter({"planner.spec": [QUESTION, SPEC]})
    orch = make(cfg, tmp_path, router=router, dry_run=True)
    run_id = orch.create_run("Add multiply", str(repo))["run_id"]
    st = orch.run(run_id)
    assert st["status"] == "waiting_for_human"
    st["questions"][0]["created_at"] = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    orch.save(st)
    expire(st, cfg)  # what tick() does before it resumes the run
    orch.save(st)
    st = approve_gate(orch, orch.run(run_id))
    assert st["status"] == "completed", st["failure_reason"]
    assert st["auto_decided"][0]["decided_by"] == "timeout"
    assert st["auto_decided"][0]["answer"] == "yes"


def test_implement_retry_limit_fails_the_run(cfg, repo, tmp_path):
    cfg["retries"]["implement"] = 2
    router = ScriptedRouter({"implementer": [json.dumps({"actions": [], "done": False})] * 200})
    orch = make(cfg, tmp_path, router=router, dry_run=True)
    st = orch.run(orch.create_run("Add multiply", str(repo))["run_id"])
    assert st["status"] == "failed"
    assert "implement" in st["failure_reason"]


def test_test_command_not_allowlisted_fails_fast(cfg, repo, tmp_path):
    cfg["targets"]["test_command"] = "rm -rf ."
    orch = make(cfg, tmp_path, dry_run=True)
    st = orch.run(orch.create_run("Add multiply", str(repo))["run_id"])
    assert st["status"] == "failed"
    assert "not allowlisted" in st["failure_reason"]


def test_missing_test_command_asks_a_question(cfg, repo, tmp_path):
    cfg["targets"]["test_command"] = ""
    orch = make(cfg, tmp_path, dry_run=True)
    st = orch.run(orch.create_run("Add multiply", str(repo))["run_id"])
    assert st["status"] == "waiting_for_human"
    question = st["questions"][0]
    assert question["key"] == "test_command"
    command = f"{shlex.quote(sys.executable)} -m pytest -q"
    orch.answer(st["run_id"], question["id"], command)
    st = approve_gate(orch, orch.run(st["run_id"]))
    assert st["overrides"]["test_command"] == command
    assert st["status"] == "completed", st["failure_reason"]


def test_stop_on_waiting_run_marks_it_stopped(cfg, repo, tmp_path):
    router = ScriptedRouter({"planner.spec": [QUESTION]})
    orch = make(cfg, tmp_path, router=router, dry_run=True)
    run_id = orch.create_run("Add multiply", str(repo))["run_id"]
    orch.run(run_id)
    st = orch.stop(run_id)
    assert st["status"] == "stopped"
    assert orch.run(run_id)["status"] == "stopped"
