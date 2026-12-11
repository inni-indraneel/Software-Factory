"""Git and repository helpers: worktrees, diffs, commits, test command detection."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path


class RepoError(RuntimeError):
    pass


def git(args: list[str], cwd: Path, check: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)
    if check and proc.returncode != 0:
        raise RepoError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc


def is_git_repo(path: Path) -> bool:
    if not path.is_dir():
        return False
    proc = git(["rev-parse", "--is-inside-work-tree"], path, check=False)
    return proc.returncode == 0 and proc.stdout.strip() == "true"


def create_worktree(repo: Path, dest: Path, branch: str) -> Path:
    """Check out a new branch from the repo's HEAD into dest. The repo itself is untouched."""
    if not is_git_repo(repo):
        raise RepoError(f"Not a git repository: {repo}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    git(["worktree", "add", "-b", branch, str(dest), "HEAD"], repo)
    return dest


def repo_map(workdir: Path, max_files: int = 300, readme_lines: int = 60) -> str:
    """A compact view of the codebase for the planner: tracked files plus the README head."""
    files = git(["ls-files"], workdir).stdout.splitlines()
    shown = files[:max_files]
    lines = ["Files:"] + [f"  {f}" for f in shown]
    if len(files) > max_files:
        lines.append(f"  ... and {len(files) - max_files} more")
    for name in ("README.md", "README.rst", "README.txt", "README"):
        readme = workdir / name
        if readme.exists():
            head = readme.read_text(errors="replace").splitlines()[:readme_lines]
            lines += ["", f"{name} (first {readme_lines} lines):", *head]
            break
    return "\n".join(lines)


def detect_test_command(workdir: Path) -> str | None:
    """Best guess at how this repo runs its tests."""
    pkg = workdir / "package.json"
    if pkg.exists():
        try:
            scripts = json.loads(pkg.read_text()).get("scripts", {})
        except json.JSONDecodeError:
            scripts = {}
        if "test" in scripts:
            return "npm test --silent"
    if (workdir / "go.mod").exists():
        return "go test ./..."
    if (workdir / "Cargo.toml").exists():
        return "cargo test"
    python_markers = ("pyproject.toml", "pytest.ini", "setup.cfg", "setup.py", "tox.ini")
    if any((workdir / m).exists() for m in python_markers) or (workdir / "tests").is_dir():
        return "python -m pytest -q"
    makefile = workdir / "Makefile"
    if makefile.exists() and "\ntest:" in "\n" + makefile.read_text(errors="replace"):
        return "make test"
    return None


# Build and cache output that agents and test runs leave behind. Never staged or committed,
# even when the target repo has no .gitignore for them.
JUNK_PATTERNS = [
    "**/__pycache__/**", "**/*.pyc", "**/*.pyo", "**/.pytest_cache/**", "**/.mypy_cache/**",
    "**/.ruff_cache/**", "**/.coverage", "**/.venv/**", "**/node_modules/**", "**/.DS_Store",
]


def stage_all(workdir: Path) -> None:
    excludes = [f":(exclude,glob){p}" for p in JUNK_PATTERNS]
    git(["add", "-A", "--", ".", *excludes], workdir)


def changed_files(workdir: Path) -> list[str]:
    stage_all(workdir)
    out = git(["diff", "--cached", "--name-only"], workdir).stdout
    return [line for line in out.splitlines() if line]


def diff(workdir: Path, max_chars: int = 30000) -> str:
    stage_all(workdir)
    text = git(["diff", "--cached"], workdir).stdout
    if len(text) > max_chars:
        text = text[:max_chars] + f"\n... diff truncated ({len(text)} chars total)"
    return text


def commit(workdir: Path, message: str) -> str | None:
    """Commit everything in the worktree. Returns the sha, or None if nothing changed."""
    stage_all(workdir)
    if not git(["diff", "--cached", "--name-only"], workdir).stdout.strip():
        return None
    identity: list[str] = []
    if not git(["config", "user.email"], workdir, check=False).stdout.strip():
        identity = ["-c", "user.name=Software Factory", "-c", "user.email=factory@localhost"]
    git([*identity, "commit", "-m", message], workdir)
    return git(["rev-parse", "HEAD"], workdir).stdout.strip()
