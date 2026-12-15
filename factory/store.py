"""Run state on disk: runs/<id>/run.json plus an append-only events.jsonl per run."""

from __future__ import annotations

import json
import threading
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# status: queued | running | done | failed
# stage:  queued | understand | plan | write_tests | implement | gates | review | commit
#         | done | failed
@dataclass
class Run:
    id: str
    request: str
    repo: str
    project: str
    project_id: str | None = None  # set for runs on a remote git project
    kind: str = "build"  # "build" (problem statement or a feature) or "change" (change request)
    base: str | None = None  # requested base: "latest", "default" or a branch name
    base_branch: str | None = None  # the branch the run actually started from
    title: str = ""
    problem_path: str | None = None
    pushed: bool = False
    failed_at: str | None = None  # the stage a failed run stopped in (stage itself becomes "failed")
    resume_pending: bool = False  # set by the API; the worker resumes instead of starting over
    resumes: int = 0  # how many times this run has been resumed
    status: str = "queued"
    stage: str = "queued"
    attempt: int = 0
    branch: str = ""
    workspace: str = ""
    commit: str | None = None
    test_command: str | None = None
    error: str | None = None
    plan: dict | None = None
    gates: list[dict] = field(default_factory=list)
    review: dict | None = None
    usage: dict = field(default_factory=lambda: {
        "agent_calls": 0, "tokens_in": 0, "tokens_out": 0, "agent_seconds": 0.0,
    })
    created_at: str = field(default_factory=now_iso)
    updated_at: str = field(default_factory=now_iso)
    finished_at: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


class RunStore:
    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def run_dir(self, run_id: str) -> Path:
        return self.root / run_id

    def _next_id(self) -> str:
        with self._lock:
            numbers = [
                int(p.name.split("-")[1]) for p in self.root.glob("RUN-*")
                if p.name.split("-")[1].isdigit()
            ]
            run_id = f"RUN-{(max(numbers, default=0) + 1):03d}"
            self.run_dir(run_id).mkdir(parents=True)
        return run_id

    def create(self, request: str, repo: str, project: str | None = None) -> Run:
        """A run on a local git repository."""
        run_id = self._next_id()
        repo_path = str(Path(repo).resolve())
        run = Run(
            id=run_id, request=request, repo=repo_path, title=request.splitlines()[0][:120],
            project=project or Path(repo_path).name, branch=f"factory/{run_id.lower()}",
        )
        self.save(run)
        return run

    def create_for_project(self, project_id: str, project_name: str, git_url: str,
                           request: str = "", base: str | None = None) -> Run:
        """A run on a remote project. An empty request means: build the repo's problem
        statement (found after cloning). A request with a base other than the default branch
        is a change request on top of earlier work; the base is resolved when the run starts,
        so a change queued behind a running build builds on that build if it ships."""
        run_id = self._next_id()
        request = request.strip()
        is_change = bool(request) and base not in (None, "default")
        run = Run(
            id=run_id, request=request, repo=git_url, project=project_name,
            project_id=project_id, branch=f"factory/{run_id.lower()}",
            kind="change" if is_change else "build", base=base,
            title=request.splitlines()[0][:120] if request else "Build from the problem statement",
        )
        self.save(run)
        return run

    def latest_shipped(self, project_id: str, before: str) -> Run | None:
        """The project's most recent run that shipped and pushed, created before `before`."""
        shipped = [r for r in self.list()
                   if r.project_id == project_id and r.status == "done" and r.pushed
                   and r.created_at <= before and r.branch]
        return max(shipped, key=lambda r: (r.created_at, r.id), default=None)

    def save(self, run: Run) -> None:
        run.updated_at = now_iso()
        path = self.run_dir(run.id) / "run.json"
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(run.to_dict(), indent=2))
        tmp.replace(path)

    def load(self, run_id: str) -> Run | None:
        path = self.run_dir(run_id) / "run.json"
        if not path.exists():
            return None
        return Run(**json.loads(path.read_text()))

    def list(self) -> list[Run]:
        runs = [self.load(p.name) for p in sorted(self.root.glob("RUN-*"))]
        return sorted((r for r in runs if r), key=lambda r: r.created_at, reverse=True)

    def usage_totals(self) -> dict:
        """Running totals over every run in this store (what Factory Floor wants)."""
        totals = {"agent_calls": 0, "tokens_in": 0, "tokens_out": 0, "agent_seconds": 0.0}
        by_model: dict[str, dict] = {}
        for run in self.list():
            for key in totals:
                totals[key] += run.usage.get(key, 0)
            for model, per in (run.usage.get("by_model") or {}).items():
                agg = by_model.setdefault(model, {"calls": 0, "tokens_in": 0, "tokens_out": 0})
                for key in agg:
                    agg[key] += per.get(key, 0)
        totals["by_model"] = by_model
        return totals

    def events(self, run_id: str, limit: int = 500) -> list[dict]:
        path = self.run_dir(run_id) / "events.jsonl"
        if not path.exists():
            return []
        lines = path.read_text().splitlines()[-limit:]
        return [json.loads(line) for line in lines if line.strip()]


class Recorder:
    """Appends one JSON line per event. The judges' run recorder can read the same file."""

    def __init__(self, store: RunStore, run_id: str):
        self.path = store.run_dir(run_id) / "events.jsonl"

    def event(self, kind: str, **data) -> None:
        record = {"ts": now_iso(), "type": kind, **data}
        with self.path.open("a") as fh:
            fh.write(json.dumps(record, default=str) + "\n")
