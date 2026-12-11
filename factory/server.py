"""Dashboard: FastAPI JSON API plus the single-page frontend."""

from __future__ import annotations

import os
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel

from .config import DEFAULT_CONFIG_PATH, load_config, save_config
from .llm import ModelRouter
from .orchestrator import STAGES, TERMINAL, Orchestrator
from .recorder import Recorder
from .tools import Workspace, list_processes

WEB_DIR = Path(__file__).parent / "web"
AGENT_ROLES = [
    {"agent": "planner", "role": "coder"},
    {"agent": "implementer", "role": "coder"},
    {"agent": "tester", "role": "coder"},
    {"agent": "reviewer", "role": "reviewer"},
]


class NewRun(BaseModel):
    request: str
    repo: str | None = None
    dry_run: bool | None = None


class AnswerIn(BaseModel):
    answer: str


class ConfigIn(BaseModel):
    config: dict


def _summary(st):
    keys = ("run_id", "request", "repo", "status", "stage", "stage_index", "dry_run", "branch",
            "failure_reason", "created_at", "updated_at", "metrics", "merge_ready", "report_path")
    out = {k: st.get(k) for k in keys}
    out["pending_questions"] = sum(1 for q in st.get("questions", []) if q["status"] == "pending")
    return out


def create_app(config_path=None, dry_run=False, start_ticker=True):
    cfg_path = Path(config_path) if config_path else DEFAULT_CONFIG_PATH
    orch = Orchestrator(load_config(cfg_path), dry_run=dry_run)
    orch.recover()
    app = FastAPI(title="Software Factory")
    app.state.orch = orch

    if start_ticker:
        def ticker():
            while True:
                try:
                    orch.tick()
                except Exception:
                    pass
                time.sleep(30)

        threading.Thread(target=ticker, daemon=True, name="timeouts").start()

    def load_or_404(run_id):
        try:
            return orch.load(run_id)
        except KeyError:
            raise HTTPException(404, f"unknown run {run_id}")

    @app.get("/")
    def index():
        return FileResponse(WEB_DIR / "index.html")

    @app.get("/api/overview")
    def overview():
        runs = orch.list_runs()
        today = datetime.now(UTC).strftime("%Y-%m-%d")
        tokens_today = 0
        cost_today = 0.0
        for st in runs:
            if st["updated_at"][:10] == today:
                tokens_today += st["metrics"]["prompt_tokens"] + st["metrics"]["completion_tokens"]
                cost_today += st["metrics"]["cost"]
        completed = sum(1 for st in runs if st["status"] == "completed")
        failed = sum(1 for st in runs if st["status"] == "failed")
        return {
            "status": "busy" if any(st["status"] == "running" for st in runs) else "idle",
            "active_runs": [st["run_id"] for st in runs if st["status"] == "running"],
            "queue_length": sum(1 for st in runs if st["status"] == "queued"),
            "pending_questions": len(orch.pending_questions()),
            "tokens_today": tokens_today,
            "cost_today": round(cost_today, 6),
            "success_rate": (completed / (completed + failed)) if (completed + failed) else None,
            "total_runs": len(runs),
        }

    @app.get("/api/runs")
    def runs():
        return [_summary(st) for st in orch.list_runs()]

    @app.post("/api/runs")
    def new_run(body: NewRun):
        try:
            st = orch.create_run(body.request, body.repo, body.dry_run)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        orch.start(st["run_id"])
        return _summary(st)

    @app.get("/api/runs/{run_id}")
    def run_detail(run_id: str):
        st = load_or_404(run_id)
        return {**st, "events": Recorder(orch.run_dir(run_id)).read_events(200), "stages": STAGES}

    @app.get("/api/runs/{run_id}/report")
    def run_report(run_id: str):
        load_or_404(run_id)
        path = orch.run_dir(run_id) / "report.md"
        return PlainTextResponse(path.read_text(encoding="utf-8") if path.exists() else "Report not written yet.")

    @app.get("/api/runs/{run_id}/diff")
    def run_diff(run_id: str):
        st = load_or_404(run_id)
        if not st["workspace"] or not Path(st["workspace"]).is_dir():
            return PlainTextResponse("No workspace yet.")
        ws = Workspace(st["workspace"], run_id=run_id)
        return PlainTextResponse(ws.git_diff(st["base_commit"]) or "No changes yet.")

    @app.post("/api/runs/{run_id}/stop")
    def stop_run(run_id: str):
        load_or_404(run_id)
        return _summary(orch.stop(run_id))

    @app.post("/api/runs/{run_id}/resume")
    def resume_run(run_id: str):
        st = load_or_404(run_id)
        if orch.is_active(run_id):
            raise HTTPException(409, "run is already active")
        if st["status"] in TERMINAL and st["status"] != "failed" and st["status"] != "stopped":
            raise HTTPException(409, f"run is {st['status']}")
        orch.start(run_id)
        return _summary(st)

    @app.get("/api/questions")
    def questions():
        answered = []
        for st in orch.list_runs():
            for q in st["questions"]:
                if q["status"] != "pending":
                    answered.append({**q, "run_id": st["run_id"], "request": st["request"][:160]})
        return {"pending": orch.pending_questions(), "answered": answered[:50]}

    @app.post("/api/questions/{qid}/answer")
    def answer(qid: str, body: AnswerIn):
        if not body.answer.strip():
            raise HTTPException(400, "answer is empty")
        run_id = orch.find_question_run(qid)
        if not run_id:
            raise HTTPException(404, f"unknown question {qid}")
        try:
            orch.answer(run_id, qid, body.answer.strip())
        except (KeyError, ValueError) as exc:
            raise HTTPException(409, str(exc))
        orch.start(run_id)
        return {"run_id": run_id, "resumed": True}

    @app.get("/api/agents")
    def agents():
        live = {}
        for entry in orch.agent_statuses():
            live[entry["agent"]] = entry
        out = []
        for item in AGENT_ROLES:
            cur = live.get(item["agent"], {})
            out.append({
                **item,
                "model": orch.cfg["models"][item["role"]]["model"],
                "status": cur.get("status", "idle"),
                "task": cur.get("task", ""),
                "run_id": cur.get("run_id", ""),
            })
        return out

    @app.get("/api/workers")
    def workers():
        worktrees = []
        for st in orch.list_runs()[:50]:
            if st.get("workspace"):
                worktrees.append({
                    "run_id": st["run_id"], "status": st["status"], "branch": st["branch"],
                    "workspace": st["workspace"], "stage": st["stage"],
                })
        return {"processes": list_processes(), "worktrees": worktrees}

    @app.post("/api/workers/{run_id}/stop")
    def stop_worker(run_id: str):
        load_or_404(run_id)
        return _summary(orch.stop(run_id))

    @app.get("/api/models")
    def models():
        out = {}
        for role, spec in orch.cfg["models"].items():
            key_env = spec.get("api_key_env") or ""
            out[role] = {**spec, "api_key_set": bool(key_env and os.environ.get(key_env))}
        return out

    @app.post("/api/models/{role}/test")
    def test_model(role: str):
        if role not in orch.cfg["models"]:
            raise HTTPException(404, f"unknown role {role}")
        try:
            return ModelRouter(orch.cfg, dry_run=False).get(role).ping()
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    @app.get("/api/config")
    def get_config():
        return orch.cfg

    @app.put("/api/config")
    def put_config(body: ConfigIn):
        try:
            save_config(body.config, cfg_path)
            orch.cfg = load_config(cfg_path)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        return orch.cfg

    @app.get("/api/logs")
    def logs(run_id: str | None = None, limit: int = 300):
        runs_to_read = [load_or_404(run_id)] if run_id else orch.list_runs()[:20]
        events = []
        for st in runs_to_read:
            for ev in Recorder(orch.run_dir(st["run_id"])).read_events(limit):
                events.append({**ev, "run_id": st["run_id"]})
        events.sort(key=lambda e: e.get("ts", ""))
        return events[-limit:]

    return app
