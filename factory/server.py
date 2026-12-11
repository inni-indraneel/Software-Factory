"""HTTP API and the board UI."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, Field

from . import repo
from .agents import AgentRunner, OpencodeRunner
from .config import Config
from .pipeline import Pipeline
from .store import RunStore
from .worker import Worker

UI_DIR = Path(__file__).resolve().parent.parent / "ui"


class NewRun(BaseModel):
    repo: str = Field(min_length=1, description="Path to a local git repository")
    request: str = Field(min_length=3, description="The feature request")
    project: str | None = None


def create_app(config: Config, runner: AgentRunner | None = None,
               start_worker: bool = True) -> FastAPI:
    store = RunStore(config.runs_dir)
    pipeline = Pipeline(store, config, runner or OpencodeRunner(config))
    worker = Worker(store, pipeline)
    worker.recover()
    if start_worker:
        worker.start()

    app = FastAPI(title="Software Factory")
    app.state.store, app.state.worker, app.state.config = store, worker, config

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(UI_DIR / "index.html")

    @app.get("/api/health")
    def health() -> dict:
        return {"ok": True, "model": config.model}

    @app.get("/api/runs")
    def list_runs() -> list[dict]:
        return [r.to_dict() for r in store.list()]

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str) -> dict:
        run = store.load(run_id)
        if not run:
            raise HTTPException(404, f"No run {run_id}")
        return {**run.to_dict(), "events": store.events(run_id)}

    @app.get("/api/runs/{run_id}/report", response_class=PlainTextResponse)
    def get_report(run_id: str) -> str:
        path = store.run_dir(run_id) / "report.md"
        if not path.exists():
            raise HTTPException(404, "No report yet")
        return path.read_text()

    @app.post("/api/runs", status_code=201)
    def create_run(body: NewRun) -> dict:
        repo_path = Path(body.repo).expanduser()
        if not repo.is_git_repo(repo_path):
            raise HTTPException(400, f"Not a git repository: {body.repo}")
        run = store.create(body.request.strip(), str(repo_path), body.project)
        worker.submit(run.id)
        return run.to_dict()

    return app
