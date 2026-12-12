import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from factory.agents import AgentResult
from factory.config import Config


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def target_repo(tmp_path: Path) -> Path:
    """A tiny Python project with one passing test."""
    repo = tmp_path / "calc"
    (repo / "tests").mkdir(parents=True)
    (repo / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    (repo / "tests" / "test_calc.py").write_text(
        "from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n"
    )
    (repo / "conftest.py").write_text("")  # puts the repo root on sys.path for pytest
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.com",
         "commit", "-q", "-m", "init")
    return repo


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return Config(
        runs_dir=str(tmp_path / "runs"),
        env_file=str(tmp_path / "no-env-file"),  # tests must never read the real .env.txt
        max_attempts=2,
        test_command=f"{shlex.quote(sys.executable)} -m pytest -q -p no:cacheprovider",
    )


PLAN_JSON = {
    "summary": "Add a multiply function.",
    "files": ["calc.py"],
    "acceptance_criteria": ["mul(3, 4) returns 12"],
    "test_plan": ["tests/test_mul.py"],
}


class FakeRunner:
    """Scripted agents. Each role maps to a function(workdir, prompt, call_no) -> text."""

    def __init__(self, **roles):
        self.roles = roles
        self.calls: list[tuple[str, str]] = []
        self.sessions: list[str | None] = []  # session_id passed on each call

    def run(self, role: str, prompt: str, workdir: Path,
            session_id: str | None = None, log_path: Path | None = None) -> AgentResult:
        self.calls.append((role, prompt))
        if log_path:  # like the real runner: events written while the agent works
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with log_path.open("a") as fh:
                for event in (
                    {"type": "tool_use", "timestamp": 1797062138477, "part": {
                        "type": "tool", "tool": "bash", "state": {
                            "status": "completed", "input": {"command": "ls"}, "output": "calc.py\n",
                            "time": {"start": 1797062138477, "end": 1797062138512}}}},
                    {"type": "text", "part": {"type": "text", "text": f"{role} working"}},
                ):
                    fh.write(json.dumps(event) + "\n")
        self.sessions.append(session_id)
        n = sum(1 for r, _ in self.calls if r == role)
        text = self.roles[role](workdir, prompt, n) if role in self.roles else ""
        return AgentResult(role, text or "", True, 0, 0.5, tokens_in=1000, tokens_out=50,
                           tool_calls=1, session_id=session_id or f"ses-{role}-{n}")


def plan_ok(workdir, prompt, n):
    return "Here is the plan:\n```json\n" + json.dumps(PLAN_JSON) + "\n```"


def write_tests(workdir, prompt, n):
    (workdir / "tests" / "test_mul.py").write_text(
        "from calc import mul\n\n\ndef test_mul():\n    assert mul(3, 4) == 12\n"
    )
    return "Tests written."


def implement_ok(workdir, prompt, n):
    path = workdir / "calc.py"
    path.write_text(path.read_text() + "\n\ndef mul(a, b):\n    return a * b\n")
    return "Implemented."


def implement_nothing(workdir, prompt, n):
    return "I could not do it."


def review_pass(workdir, prompt, n):
    return '```json\n{"verdict": "pass", "issues": []}\n```'


@pytest.fixture(autouse=True)
def isolate_from_real_env(tmp_path_factory, monkeypatch):
    """Run every test in a scratch directory so a relative ".env.txt" is never the real one,
    and never inherits real tokens from the shell."""
    monkeypatch.chdir(tmp_path_factory.mktemp("cwd"))
    for var in ("FACTORY_FLOOR_TOKEN", "FACTORY_FLOOR_URL", "THERIXAI_API_KEY", "OPENCODE_API_KEY", "OPENROUTER_API_KEY", "OPENROUTER_MODEL",
                "THERIXAI_BASE_URL", "THERIXAI_MODEL"):
        monkeypatch.delenv(var, raising=False)
