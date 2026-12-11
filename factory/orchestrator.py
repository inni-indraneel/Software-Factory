"""Deterministic state machine. Code controls the stage order; models only work inside a stage.

Stages: intake -> spec -> plan -> implement -> test -> review -> merge_gate -> approval -> report.
Approval is a human gate: the run waits until a person approves or rejects it. Nothing is merged by the factory.
State is saved after every step, so a crashed run resumes from its last saved point.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import uuid
from datetime import datetime
from pathlib import Path

from .agents import (
    Implementer,
    Planner,
    Reviewer,
    RunContext,
    StageFailed,
    StopRequested,
    Tester,
)
from .config import resolve_runs_dir
from .gates import command_gate, skipped_gate
from .llm import ModelRouter
from .questions import answer_question, ask, expire, find_question, pending
from .recorder import Recorder, now_iso
from .tools import ToolBox, Workspace, kill_run_processes

STAGES = ["intake", "spec", "plan", "implement", "test", "review", "merge_gate", "approval", "report"]
TERMINAL = {"completed", "failed", "stopped"}
MAX_AUTO_RERUNS = 10


class NeedsHuman(Exception):
    """Raised inside a stage when a human decision is needed. The orchestrator turns it into a question."""

    def __init__(self, data):
        super().__init__(data.get("question", "decision needed"))
        self.data = data


class Orchestrator:
    def __init__(self, cfg, runs_dir=None, dry_run=False, router=None):
        self.cfg = cfg
        self.dry_run = dry_run
        self.runs_dir = Path(runs_dir) if runs_dir else resolve_runs_dir(cfg)
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self._router = router
        self._locks = {}
        self._stop = set()
        self._agents = {}
        self._agents_lock = threading.Lock()

    # ------------------------------------------------------------------ persistence

    def run_dir(self, run_id):
        return self.runs_dir / run_id

    def load(self, run_id):
        path = self.run_dir(run_id) / "state.json"
        if not path.exists():
            raise KeyError(run_id)
        return json.loads(path.read_text(encoding="utf-8"))

    def save(self, state):
        state["updated_at"] = now_iso()
        path = self.run_dir(state["run_id"]) / "state.json"
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, indent=2, default=str), encoding="utf-8")
        os.replace(tmp, path)

    def list_runs(self):
        runs = []
        for path in sorted(self.runs_dir.glob("*/state.json"), reverse=True):
            try:
                runs.append(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
        return runs

    def is_active(self, run_id):
        lock = self._locks.get(run_id)
        return bool(lock and lock.locked())

    def recover(self):
        """After a crash or restart, runs left 'running' become 'queued' so they can be resumed."""
        for st in self.list_runs():
            if st["status"] == "running" and not self.is_active(st["run_id"]):
                st["status"] = "queued"
                self.save(st)

    # ------------------------------------------------------------------ lifecycle

    def create_run(self, request, repo=None, dry_run=None):
        request = (request or "").strip()
        if not request:
            raise ValueError("feature request is empty")
        repo = (repo or self.cfg["targets"].get("default_repo") or "").strip()
        if not repo:
            raise ValueError("no target repository: pass one or set targets.default_repo")
        run_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
        created = now_iso()
        state = {
            "run_id": run_id,
            "request": request,
            "repo": repo,
            "dry_run": self.dry_run if dry_run is None else bool(dry_run),
            "status": "queued",
            "stage": STAGES[0],
            "stage_index": 0,
            "branch": "",
            "workspace": "",
            "base_commit": "",
            "spec": "",
            "tasks": [],
            "completed_tasks": [],
            "gates": [],
            "reviews": [],
            "questions": [],
            "answers": [],
            "assumptions": [],
            "auto_decided": [],
            "overrides": {},
            "auto_reruns": 0,
            "merge_ready": False,
            "report_path": "",
            "failure_reason": "",
            "metrics": {"llm_calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "latency_ms": 0, "cost": 0.0},
            "created_at": created,
            "updated_at": created,
        }
        Recorder(self.run_dir(run_id)).write_json(
            "request.json", {"request": request, "repo": repo, "created_at": created}
        )
        self.save(state)
        return state

    def start(self, run_id):
        thread = threading.Thread(target=self.run, args=(run_id,), daemon=True, name=f"run-{run_id}")
        thread.start()
        return thread

    def run(self, run_id):
        """Execute or resume a run in the calling thread. Returns the final state."""
        lock = self._locks.setdefault(run_id, threading.Lock())
        if not lock.acquire(blocking=False):
            return self.load(run_id)
        try:
            return self._execute(run_id)
        finally:
            lock.release()

    def stop(self, run_id):
        st = self.load(run_id)
        if st["status"] in TERMINAL:
            return st
        if st["status"] == "running":
            self._stop.add(run_id)
            kill_run_processes(run_id)
        else:
            st["status"] = "stopped"
            st["failure_reason"] = "stopped by user"
            self.save(st)
        return st

    def answer(self, run_id, question_id, text):
        st = self.load(run_id)
        question = answer_question(st, question_id, text)
        if question["key"]:
            st["overrides"][question["key"]] = text
        st["status"] = "queued"
        self.save(st)
        Recorder(self.run_dir(run_id)).event("answer", question_id=question_id, answer=text)
        return st

    def find_question_run(self, question_id):
        for st in self.list_runs():
            if find_question(st, question_id):
                return st["run_id"]
        return None

    def pending_questions(self):
        out = []
        for st in self.list_runs():
            for question in pending(st):
                out.append({**question, "run_id": st["run_id"], "request": st["request"][:160]})
        return out

    def tick(self):
        """Apply timeouts to waiting questions and resume any run whose question timed out."""
        resumed = []
        for st in self.list_runs():
            if st["status"] != "waiting_for_human":
                continue
            expired = expire(st, self.cfg)
            if not expired:
                continue
            for question in expired:
                if question["key"]:
                    st["overrides"][question["key"]] = question["answer"]
            st["status"] = "queued"
            self.save(st)
            self.start(st["run_id"])
            resumed.append(st["run_id"])
        return resumed

    def agent_statuses(self):
        with self._agents_lock:
            return list(self._agents.values())

    def _set_agent_status(self, agent, entry):
        with self._agents_lock:
            self._agents[f"{entry['run_id']}:{agent}"] = entry

    # ------------------------------------------------------------------ execution

    def _execute(self, run_id):
        state = self.load(run_id)
        if state["status"] in TERMINAL:
            return state
        run_dir = self.run_dir(run_id)
        rec = Recorder(run_dir)
        router = self._router or ModelRouter(self.cfg, dry_run=state["dry_run"])
        ctx = RunContext(run_id, state, rec, router, self.cfg, run_dir,
                         stop_check=lambda: run_id in self._stop,
                         set_status=self._set_agent_status)
        self._attach_toolbox(ctx)
        state["status"] = "running"
        self.save(state)
        rec.event("run_status", status="running")
        waiting = False
        try:
            while state["stage_index"] < len(STAGES) and not waiting:
                stage = STAGES[state["stage_index"]]
                state["stage"] = stage
                self.save(state)
                try:
                    getattr(self, f"_stage_{stage}")(ctx)
                except NeedsHuman as nh:
                    state["auto_reruns"] += 1
                    if state["auto_reruns"] > MAX_AUTO_RERUNS:
                        raise StageFailed(f"{stage} kept asking questions")
                    question, must_wait = ask(state, self.cfg, stage, nh.data)
                    rec.event("question", **question)
                    self.save(state)
                    if must_wait:
                        waiting = True
                    continue
                state["stage_index"] += 1
                self.save(state)
            state["status"] = "waiting_for_human" if waiting else "completed"
        except StageFailed as exc:
            state["status"] = "failed"
            state["failure_reason"] = f"{state.get('stage')}: {exc}"
        except StopRequested:
            state["status"] = "stopped"
            state["failure_reason"] = "stopped by user"
        except Exception as exc:  # keep the run inspectable instead of crashing the worker thread
            state["status"] = "failed"
            state["failure_reason"] = f"{type(exc).__name__}: {exc}"
            rec.event("error", error=state["failure_reason"])
        self.save(state)
        rec.event("run_status", status=state["status"])
        self._stop.discard(run_id)
        return state

    def _attach_toolbox(self, ctx):
        ws = ctx.state.get("workspace")
        if ws and Path(ws).is_dir():
            workspace = Workspace(
                ws, run_id=ctx.run_id,
                allowed_commands=self.cfg["tools"]["allowed_commands"],
                timeout=self.cfg["tools"]["command_timeout_seconds"],
            )
            ctx.toolbox = ToolBox(workspace, ctx.recorder, max_output_chars=self.cfg["max_tool_output_chars"])

    def _test_command(self, st):
        return st["overrides"].get("test_command") or self.cfg["targets"].get("test_command") or ""

    def _lint_command(self, st):
        return st["overrides"].get("lint_command") or self.cfg["targets"].get("lint_command") or ""

    def _assume(self, st, text):
        if text not in st["assumptions"]:
            st["assumptions"].append(text)

    def _git(self, repo, *args, check=True):
        proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, errors="replace")
        if check and proc.returncode != 0:
            detail = (proc.stderr or proc.stdout).strip()[:500]
            raise StageFailed(f"git {' '.join(args[:2])} failed: {detail}")
        return proc

    def _commit(self, ctx, message):
        result = ctx.toolbox.execute("git_commit", {"message": message})
        ctx.recorder.event("commit", message=message, result=result)
        return result

    # ------------------------------------------------------------------ stages

    def _stage_intake(self, ctx):
        st = ctx.state
        repo = Path(st["repo"]).expanduser()
        if not repo.is_dir() or self._git(repo, "rev-parse", "--is-inside-work-tree", check=False).returncode != 0:
            raise StageFailed(f"target is not a git repository: {repo}")
        if not self._test_command(st):
            raise NeedsHuman({
                "key": "test_command",
                "question": "Which command runs the test suite for this repository?",
                "why": "The test and merge gates cannot run without it, so no change can be verified.",
                "options": ["pytest -q", "python -m pytest -q"],
                "recommended": "pytest -q",
            })
        if not st["workspace"]:
            base = self._git(repo, "rev-parse", "HEAD").stdout.strip()
            workspace = ctx.run_dir / "workspace"
            branch = f"factory/{ctx.run_id}"
            self._git(repo, "worktree", "add", "-b", branch, str(workspace), base)
            st.update(base_commit=base, branch=branch, workspace=str(workspace), repo=str(repo))
        self._attach_toolbox(ctx)
        if self.cfg["models"]["coder"]["model"] == self.cfg["models"]["reviewer"]["model"]:
            self._assume(st, "Coder and reviewer use the same model, so the review is not independent.")
        self.save(st)

    def _stage_spec(self, ctx):
        st = ctx.state
        res = Planner(ctx).run(mode="spec", request=st["request"], answers=st["answers"])
        if "question" in res:
            raise NeedsHuman(res["question"])
        st["spec"] = res["spec"]
        for item in res.get("assumptions", []):
            self._assume(st, item)
        ctx.recorder.write_text("spec.md", res["spec"])

    def _stage_plan(self, ctx):
        st = ctx.state
        res = Planner(ctx).run(mode="plan", request=st["request"], spec=st["spec"], answers=st["answers"])
        if "question" in res:
            raise NeedsHuman(res["question"])
        st["tasks"] = res["tasks"]
        st["completed_tasks"] = []
        ctx.recorder.write_json("tasks.json", res["tasks"])

    def _stage_implement(self, ctx):
        st = ctx.state
        impl = Implementer(ctx)
        max_attempts = int(self.cfg["retries"]["implement"])
        for task in st["tasks"]:
            if task["id"] in st["completed_tasks"]:
                continue
            for attempt in range(1, max_attempts + 1):
                res = impl.run(task=task, spec=st["spec"], answers=st["answers"],
                               test_command=self._test_command(st))
                if "question" in res:
                    raise NeedsHuman(res["question"])
                if res["ok"]:
                    break
                if attempt == max_attempts:
                    raise StageFailed(f"task {task['id']} did not complete after {max_attempts} attempts: {res['summary']}")
            self._commit(ctx, f"{task['id']}: {task['title']}")
            st["completed_tasks"].append(task["id"])
            self.save(st)

    def _stage_test(self, ctx):
        st = ctx.state
        test_cmd = self._test_command(st)
        res = Tester(ctx).run(spec=st["spec"], request=st["request"], test_command=test_cmd, answers=st["answers"])
        if "question" in res:
            raise NeedsHuman(res["question"])
        if not res["ok"]:
            raise StageFailed(f"tester did not finish: {res['summary']}")
        self._commit(ctx, "tests: cover the spec")
        impl = Implementer(ctx)
        fix_limit = int(self.cfg["retries"]["fix_loop"])
        for attempt in range(fix_limit + 1):
            gate = command_gate(st, ctx.recorder, ctx.toolbox.workspace, "tests", test_cmd)
            if gate["passed"]:
                return
            if gate["exit_code"] == -1:
                raise StageFailed(f"test command cannot run: {gate['output']}")
            if attempt == fix_limit:
                raise StageFailed(f"tests still failing after {fix_limit} fix attempts")
            fix = impl.run(
                task={"id": f"fix-tests-{attempt + 1}", "title": "Fix the failing tests",
                      "description": f"Failing test output:\n{gate['output'][-3000:]}"},
                spec=st["spec"], answers=st["answers"], test_command=test_cmd,
            )
            if "question" in fix:
                raise NeedsHuman(fix["question"])
            self._commit(ctx, f"fix tests (attempt {attempt + 1})")

    def _stage_review(self, ctx):
        st = ctx.state
        reviewer = Reviewer(ctx)
        impl = Implementer(ctx)
        fix_limit = int(self.cfg["retries"]["fix_loop"])
        for attempt in range(fix_limit + 1):
            diff = ctx.toolbox.workspace.git_diff(st["base_commit"])
            res = reviewer.run(diff=diff, spec=st["spec"])
            st["reviews"].append({"attempt": attempt + 1, **res})
            ctx.recorder.event("review", attempt=attempt + 1, **res)
            self.save(st)
            if res["verdict"] == "approve":
                return
            if attempt == fix_limit:
                raise StageFailed(f"reviewer did not approve after {fix_limit} fix attempts: {'; '.join(res['reasons'])[:500]}")
            fix = impl.run(
                task={"id": f"review-fix-{attempt + 1}", "title": "Address review feedback",
                      "description": "\n".join(res["reasons"]) or "Reviewer asked for changes."},
                spec=st["spec"], answers=st["answers"], test_command=self._test_command(st),
            )
            if "question" in fix:
                raise NeedsHuman(fix["question"])
            self._commit(ctx, f"address review (attempt {attempt + 1})")

    def _stage_merge_gate(self, ctx):
        st = ctx.state
        workspace = ctx.toolbox.workspace
        test_cmd = self._test_command(st)
        lint_cmd = self._lint_command(st)
        if not lint_cmd:
            skipped_gate(st, ctx.recorder, "lint", "no lint command configured")
            self._assume(st, "No lint command configured, so the lint gate was skipped.")
        if not st["reviews"] or st["reviews"][-1]["verdict"] != "approve":
            raise StageFailed("merge gate: no approving review")
        impl = Implementer(ctx)
        fix_limit = int(self.cfg["retries"]["fix_loop"])
        for attempt in range(fix_limit + 1):
            failing = None
            tests = command_gate(st, ctx.recorder, workspace, "tests", test_cmd)
            if tests["exit_code"] == -1:
                raise StageFailed(f"merge gate: test command cannot run: {tests['output']}")
            if not tests["passed"]:
                failing = ("tests", tests["output"])
            elif lint_cmd:
                lint = command_gate(st, ctx.recorder, workspace, "lint", lint_cmd)
                if lint["exit_code"] == -1:
                    raise StageFailed(f"merge gate: lint command cannot run: {lint['output']}")
                if not lint["passed"]:
                    failing = ("lint", lint["output"])
            if failing is None:
                st["merge_ready"] = True
                return
            if attempt == fix_limit:
                raise StageFailed(f"merge gate: {failing[0]} still failing after {fix_limit} fix attempts")
            fix = impl.run(
                task={"id": f"gate-fix-{attempt + 1}", "title": f"Fix the failing {failing[0]} gate",
                      "description": f"Gate output:\n{failing[1][-3000:]}"},
                spec=st["spec"], answers=st["answers"], test_command=test_cmd,
            )
            if "question" in fix:
                raise NeedsHuman(fix["question"])
            self._commit(ctx, f"fix {failing[0]} gate (attempt {attempt + 1})")

    def _stage_approval(self, ctx):
        """Human gate. Waits for an answer; only an explicit 'approve' lets the run continue."""
        st = ctx.state
        decision = st["overrides"].get("merge_approval")
        if decision is None:
            raise NeedsHuman({
                "key": "merge_approval",
                "gate": True,
                "question": "Approve this run's branch for merge? The factory will not merge it for you.",
                "why": "The gates and review passed, but no person has read the diff yet.",
                "options": ["approve", "reject"],
                "recommended": "reject",
            })
        if decision.strip().lower() != "approve":
            raise StageFailed(f"not approved by a human (answer: {decision})")
        ctx.recorder.event("approved", by="human", answer=decision)

    def _stage_report(self, ctx):
        st = ctx.state
        m = st["metrics"]
        approved = st["overrides"].get("merge_approval", "").strip().lower() == "approve"
        gate_rows = []
        for g in st["gates"]:
            result = "skipped" if g["skipped"] else ("pass" if g["passed"] else "FAIL")
            gate_rows.append(f"| {g['gate']} | {result} | `{g['command'] or '-'}` |")
        review_rows = []
        for r in st["reviews"]:
            reasons = f" - {'; '.join(r['reasons'])}" if r["reasons"] else ""
            review_rows.append(f"- attempt {r['attempt']}: **{r['verdict']}**{reasons}")
        auto_rows = [f"- {d['question']} -> **{d['answer']}** ({d['decided_by']})" for d in st["auto_decided"]]
        assumption_rows = [f"- {a}" for a in st["assumptions"]]
        task_rows = [f"- [{'x' if t['id'] in st['completed_tasks'] else ' '}] {t['id']}: {t['title']}" for t in st["tasks"]]
        question_rows = [f"- {q['id']} ({q['status']}): {q['question']} -> {q['answer']}" for q in st["questions"]]
        text = "\n".join([
            f"# Run {st['run_id']}",
            "",
            "**Outcome:** approved by a human. Nothing was pushed to main; merge it yourself." if approved
            else "**Outcome:** ready for human review. Nothing was pushed to main.",
            "",
            f"**Request:** {st['request']}",
            "",
            f"**Branch:** `{st['branch']}` in `{st['repo']}`",
            f"To merge after review: `git -C \"{st['repo']}\" merge {st['branch']}`",
            "",
            "## Decisions made without a human (read first)",
            *(auto_rows or ["- none"]),
            "",
            "## Assumptions",
            *(assumption_rows or ["- none"]),
            "",
            "## Spec",
            st["spec"],
            "",
            "## Tasks",
            *(task_rows or ["- none"]),
            "",
            "## Gates",
            "| Gate | Result | Command |",
            "|---|---|---|",
            *(gate_rows or ["| none | | |"]),
            "",
            "## Reviews",
            *(review_rows or ["- none"]),
            "",
            "## Questions",
            *(question_rows or ["- none"]),
            "",
            "## Usage",
            f"- LLM calls: {m['llm_calls']}",
            f"- Tokens in / out: {m['prompt_tokens']} / {m['completion_tokens']}",
            f"- Latency: {m['latency_ms']} ms",
            f"- Cost estimate: {m['cost']:.4f}",
            "",
        ])
        ctx.recorder.write_text("report.md", text)
        st["report_path"] = str(ctx.run_dir / "report.md")
