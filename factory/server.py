"""HTTP API and the board UI."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, Field

from . import repo
from .agents import AgentRunner, OpencodeRunner
from .config import Config
from .floor import create_reporter
from .logs import LOG_NAME, read_entries
from .pipeline import Pipeline
from .projects import ProjectStore, validate_git_url
from .settings import RuntimeSettings
from .store import Recorder, RunStore
from .worker import Worker

UI_DIR = Path(__file__).resolve().parent.parent / "ui"


class NewRun(BaseModel):
    repo: str = Field(min_length=1, description="Path to a local git repository")
    request: str = Field(min_length=3, description="The feature request")
    project: str | None = None


class NewProject(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    git_url: str = Field(min_length=1, description="https:// clone URL of the repo")
    username: str = ""
    token: str = Field("", description="Access token with read and write access to the repo")
    problem_path: str | None = Field(None, description="Problem statement file, if not standard")
    test_command: str | None = None


class SettingsUpdate(BaseModel):
    model_mode: str = Field(description='"ollama", "opencode", "openrouter" or "therixai"')


class ProjectRun(BaseModel):
    request: str = Field("", description="Leave empty to build the repo's problem statement")
    base: str | None = Field(None, description='Change request base: "latest" (the latest '
                             'shipped factory work), "default" or a branch name')


def create_app(config: Config, runner: AgentRunner | None = None,
               start_worker: bool = True) -> FastAPI:
    store = RunStore(config.runs_dir)
    projects = ProjectStore(config.runs_dir)
    settings = RuntimeSettings(config)
    reporter = create_reporter(config, store.usage_totals)
    runner = runner or OpencodeRunner(config, model_fn=settings.current_model)
    pipeline = Pipeline(store, config, runner, projects, reporter)
    worker = Worker(store, pipeline)
    worker.recover()
    if start_worker:
        worker.start()
        reporter.start()

    app = FastAPI(title="Software Factory")
    app.state.store, app.state.worker, app.state.config = store, worker, config
    app.state.projects, app.state.reporter, app.state.settings = projects, reporter, settings

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(UI_DIR / "index.html")

    @app.get("/api/health")
    def health() -> dict:
        return {"ok": True, "model": settings.current_model(), "model_mode": settings.mode,
                "floor": reporter.status(), "features": ["change_requests", "model_toggle", "resume"]}

    @app.get("/api/settings")
    def get_settings() -> dict:
        return settings.public()

    @app.put("/api/settings")
    def put_settings(body: SettingsUpdate) -> dict:
        try:
            settings.set_mode(body.model_mode)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        return settings.public()

    @app.get("/api/runs")
    def list_runs() -> list[dict]:
        return [r.to_dict() for r in store.list()]

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str) -> dict:
        run = store.load(run_id)
        if not run:
            raise HTTPException(404, f"No run {run_id}")
        return {**run.to_dict(), "events": store.events(run_id)}

    @app.post("/api/runs/{run_id}/resume")
    def resume_run(run_id: str) -> dict:
        """Queue a failed or interrupted run to continue from its workspace."""
        run = store.load(run_id)
        if not run:
            raise HTTPException(404, f"No run {run_id}")
        if run.status != "failed":
            raise HTTPException(409, f"Only a failed or interrupted run can be resumed "
                                     f"({run_id} is {run.status}).")
        if not run.workspace or not (Path(run.workspace) / ".git").exists():
            raise HTTPException(400, "The run's workspace is gone, so there is nothing to resume.")
        if not run.plan:
            raise HTTPException(400, "This run never finished planning. Start a new run instead.")
        run.status, run.stage, run.resume_pending = "queued", "queued", True
        store.save(run)
        Recorder(store, run.id).event("resume_requested", attempt=run.attempt,
                                      previous_error=run.error)
        worker.submit(run.id)
        return run.to_dict()

    @app.get("/api/runs/{run_id}/report", response_class=PlainTextResponse)
    def get_report(run_id: str) -> str:
        path = store.run_dir(run_id) / "report.md"
        if not path.exists():
            raise HTTPException(404, "No report yet")
        return path.read_text()

    def _secrets() -> list[str]:
        values = config.known_secrets() + [p.token for p in projects.list()]
        return [v for v in values if v]

    @app.get("/api/runs/{run_id}/logs")
    def list_logs(run_id: str) -> list[dict]:
        if not store.load(run_id):
            raise HTTPException(404, f"No run {run_id}")
        folder = store.run_dir(run_id) / "logs"
        files = sorted(folder.glob("*.jsonl")) if folder.is_dir() else []
        return [{"name": f.name, "role": f.stem.split("-", 1)[1], "size": f.stat().st_size,
                 "modified": f.stat().st_mtime} for f in files]

    @app.get("/api/runs/{run_id}/logs/{name}")
    def get_log(run_id: str, name: str, after: int = 0, limit: int = 400) -> dict:
        if not LOG_NAME.match(name):
            raise HTTPException(400, "Not a log name.")
        if not store.load(run_id):
            raise HTTPException(404, f"No run {run_id}")
        path = store.run_dir(run_id) / "logs" / name
        if not path.is_file():
            raise HTTPException(404, "No such log (the call may predate live logs).")
        return {"name": name, **read_entries(path, max(after, 0), min(max(limit, 1), 1000),
                                             redact=_secrets())}

    @app.post("/api/runs", status_code=201)
    def create_run(body: NewRun) -> dict:
        repo_path = Path(body.repo).expanduser()
        if not repo.is_git_repo(repo_path):
            raise HTTPException(400, f"Not a git repository: {body.repo}")
        run = store.create(body.request.strip(), str(repo_path), body.project)
        worker.submit(run.id)
        return run.to_dict()

    @app.get("/api/projects")
    def list_projects() -> list[dict]:
        return [p.public() for p in projects.list()]

    @app.post("/api/projects", status_code=201)
    def create_project(body: NewProject) -> dict:
        try:
            url = validate_git_url(body.git_url)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        try:
            repo.check_access(url, repo.askpass_script(projects.root), body.username,
                              body.token, projects.root)
        except repo.RepoError as exc:
            raise HTTPException(400, f"Could not reach the repo with these credentials: {exc}")
        project = projects.create(body.name, url, body.username, body.token,
                                  body.problem_path, body.test_command)
        return project.public()

    @app.delete("/api/projects/{project_id}", status_code=204)
    def delete_project(project_id: str) -> None:
        if not projects.delete(project_id):
            raise HTTPException(404, f"No project {project_id}")

    @app.post("/api/projects/{project_id}/runs", status_code=201)
    def run_project(project_id: str, body: ProjectRun | None = None) -> dict:
        project = projects.get(project_id)
        if not project:
            raise HTTPException(404, f"No project {project_id}")
        request = (body.request if body else "").strip()
        base = (body.base or "").strip() if body else ""
        if base and base not in ("latest", "default") and not repo.BRANCH_NAME.match(base):
            raise HTTPException(400, f"Not a valid branch name: {base}")
        if base and base != "default" and len(request) < 3:
            raise HTTPException(400, "Describe the change request.")
        run = store.create_for_project(project.id, project.name, project.git_url, request,
                                       base or None)
        worker.submit(run.id)
        return run.to_dict()

    return app
