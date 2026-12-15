"""Git and repository helpers: worktrees, diffs, commits, test command detection."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import stat
import subprocess
from pathlib import Path


class RepoError(RuntimeError):
    pass


def git(args: list[str], cwd: Path, check: bool = True,
        env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False,
                          env=env)
    if check and proc.returncode != 0:
        raise RepoError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc


def is_git_repo(path: Path) -> bool:
    if not path.is_dir():
        return False
    proc = git(["rev-parse", "--is-inside-work-tree"], path, check=False)
    return proc.returncode == 0 and proc.stdout.strip() == "true"


def status_entries(path: Path) -> set[str]:
    """`git status --porcelain` lines for a repo (empty if it isn't one). Used to notice an
    agent changing files outside its workspace."""
    if not is_git_repo(path):
        return set()
    return set(git(["status", "--porcelain"], path, check=False).stdout.splitlines())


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


# Never `--silent` on the test run: npm exports npm_config_loglevel=silent to the script, and
# pnpm/yarn honour it, so a workspace's `pnpm -r test` printed nothing and the implementer only
# ever heard "exited 1". Installs show errors only (`--loglevel=error`), not progress.
#
# Install every time, not only when the root node_modules is missing: a pnpm workspace keeps one
# per package (RUN-011's apps/web had none while the root did, so `vitest: command not found`),
# and agents add dependencies as they go. When nothing changed it takes a second or two.
NPM_TEST = "npm install --no-audit --no-fund --loglevel=error && npm test"
PNPM_TEST = "pnpm install --loglevel=error && pnpm test"
YARN_TEST = "yarn install --silent && yarn test"
NPM_DEFAULT_TEST = "no test specified"  # what `npm init` puts in package.json
SKIP_DIRS = {"node_modules", "venv", "env", "dist", "build", "coverage", "target", "vendor",
             "docs", "site-packages", "__pycache__", "htmlcov"}


def _has_node_tests(folder: Path) -> bool:
    try:
        scripts = json.loads((folder / "package.json").read_text()).get("scripts", {})
    except (OSError, json.JSONDecodeError):
        return False
    test = scripts.get("test")
    return bool(test) and NPM_DEFAULT_TEST not in test


def _node_test_command(folder: Path) -> str:
    """Install and test with the package manager the project uses (its lockfile says which): a
    pnpm workspace cannot be installed with npm because of its `workspace:` dependencies."""
    if (folder / "pnpm-lock.yaml").exists() or (folder / "pnpm-workspace.yaml").exists():
        return PNPM_TEST
    if (folder / "yarn.lock").exists():
        return YARN_TEST
    return NPM_TEST


def _detect_in(folder: Path) -> str | None:
    """How to run the tests of the project that lives in `folder`."""
    if _has_node_tests(folder):
        return _node_test_command(folder)
    if (folder / "go.mod").exists():
        return "go test ./..."
    if (folder / "Cargo.toml").exists():
        return "cargo test"
    python_markers = ("pyproject.toml", "pytest.ini", "setup.cfg", "setup.py", "tox.ini")
    if any((folder / m).exists() for m in python_markers) or (folder / "tests").is_dir():
        python = "python" if shutil.which("python") else "python3"  # macOS has no `python`
        return f"{python} -m pytest -q"
    makefile = folder / "Makefile"
    if makefile.exists() and "\ntest:" in "\n" + makefile.read_text(errors="replace"):
        return "make test"
    return None


def detect_test_command(workdir: Path) -> str | None:
    """Best guess at how this repo runs its tests: the repo root first, then one folder down
    (a monorepo with backend/ and frontend/, say), where every suite found must pass."""
    root = _detect_in(workdir)
    if root:
        return root
    parts = []
    for sub in sorted(p for p in workdir.iterdir() if p.is_dir()):
        if sub.name.startswith(".") or sub.name in SKIP_DIRS:
            continue
        command = _detect_in(sub)
        if command:
            parts.append(f"(cd {shlex.quote(sub.name)} && {command})")
    return " && ".join(parts) or None


# Build and cache output that agents and test runs leave behind. Never staged or committed,
# even when the target repo has no .gitignore for them.
JUNK_PATTERNS = [
    "**/__pycache__/**", "**/*.pyc", "**/*.pyo", "**/.pytest_cache/**", "**/.mypy_cache/**",
    "**/.ruff_cache/**", "**/.coverage", "**/.venv/**", "**/node_modules/**", "**/.DS_Store",
    "**/coverage/**", "**/htmlcov/**", "**/.nyc_output/**", "**/*.lcov",  # test coverage output
    "**/playwright-report/**", "**/test-results/**", "**/blob-report/**",  # Playwright output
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


# -- Remote repos with credentials ----------------------------------------------------------

_ASKPASS = """#!/bin/sh
# Answers git's credential prompts from the environment; nothing is stored on disk.
case "$1" in
  *sername*) printf '%s' "$FACTORY_GIT_USERNAME" ;;
  *) printf '%s' "$FACTORY_GIT_TOKEN" ;;
esac
"""

# Ignore the user's own credential helpers (e.g. the macOS keychain) so only the project's
# credentials are used, and never prompt on a terminal.
_NO_HELPER = ["-c", "credential.helper="]


def askpass_script(directory: Path) -> Path:
    path = directory / "git-askpass.sh"
    if not path.exists() or path.read_text() != _ASKPASS:
        directory.mkdir(parents=True, exist_ok=True)
        path.write_text(_ASKPASS)
        path.chmod(stat.S_IRWXU)
    return path


def auth_env(askpass: Path, username: str, token: str) -> dict[str, str]:
    env = dict(os.environ)
    env.update({
        "GIT_ASKPASS": str(askpass),
        "GIT_TERMINAL_PROMPT": "0",
        "FACTORY_GIT_USERNAME": username or "x-access-token",
        "FACTORY_GIT_TOKEN": token,
    })
    return env


def _clean_error(exc: RepoError, token: str) -> RepoError:
    message = str(exc).replace(token, "[REDACTED]") if token else str(exc)
    return RepoError(message)


def check_access(url: str, askpass: Path, username: str, token: str, cwd: Path) -> None:
    """Raise RepoError if the repo can't be reached with these credentials."""
    try:
        git([*_NO_HELPER, "ls-remote", "--heads", url], cwd,
            env=auth_env(askpass, username, token))
    except RepoError as exc:
        raise _clean_error(exc, token) from None


BRANCH_NAME = re.compile(r"^(?!-)[A-Za-z0-9._/-]{1,200}$")


def clone_branch(url: str, dest: Path, branch: str, askpass: Path, username: str,
                 token: str, base: str | None = None) -> str:
    """Clone the repo into dest and start `branch` from `base` (a branch on the remote),
    or from the default branch. Works for an empty repo too. Returns the base used."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        git([*_NO_HELPER, "clone", "--quiet", url, str(dest)], dest.parent,
            env=auth_env(askpass, username, token))
    except RepoError as exc:
        raise _clean_error(exc, token) from None
    if base:
        if not BRANCH_NAME.match(base) or git(
                ["rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{base}"], dest,
                check=False).returncode != 0:
            raise RepoError(f"Branch {base} is not in the repo.")
        git(["checkout", "-q", "-b", branch, f"origin/{base}"], dest)
        return base
    default = git(["symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"], dest,
                  check=False).stdout.strip().removeprefix("origin/")
    git(["checkout", "-q", "-b", branch], dest)
    return default or "default branch"


def push_branch(workdir: Path, branch: str, askpass: Path, username: str, token: str) -> None:
    try:
        git([*_NO_HELPER, "push", "--quiet", "-u", "origin", branch], workdir,
            env=auth_env(askpass, username, token))
    except RepoError as exc:
        raise _clean_error(exc, token) from None


class ProblemStatementError(RepoError):
    """The repo's problem statement is missing, ambiguous or unreadable."""


# Text problem statements, in order of preference. README.md is only a last resort.
PROBLEM_TEXT_FILES = [
    "PROBLEM_STATEMENT.md", "PROBLEM.md", "problem_statement.md", "problem-statement.md",
    "problem.md", "PROBLEM_STATEMENT.txt", "problem_statement.txt", "problem.txt",
    "docs/PROBLEM_STATEMENT.md", "docs/problem_statement.md", "docs/PROBLEM.md",
    "docs/problem.md",
]
# A PDF whose name contains one of these is taken as the problem statement.
PDF_NAME_HINTS = ("problem", "statement", "requirement", "spec", "brief", "assignment", "task")
SEARCH_DIRS = (".", "docs")


def extract_pdf_text(path: Path) -> str:
    """Text of every page of a PDF, page by page. Raises ProblemStatementError."""
    try:
        from pypdf import PdfReader
    except ImportError:
        raise ProblemStatementError(
            "Reading a PDF problem statement needs the pypdf package (pip install pypdf)."
        ) from None
    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            reader.decrypt("")  # many "protected" PDFs open with an empty password
        pages = [(page.extract_text() or "").strip() for page in reader.pages]
    except Exception as exc:  # noqa: BLE001 - pypdf raises many types on malformed files
        raise ProblemStatementError(f"Could not read {path.name}: {exc}") from None
    text = "\n\n".join(f"[page {n}]\n{t}" for n, t in enumerate(pages, 1) if t)
    if not text.strip():
        raise ProblemStatementError(
            f"{path.name} has no extractable text; it is probably a scanned image, and OCR is "
            "not supported. Add a text or Markdown copy of the problem statement to the repo."
        )
    return text


def read_document(path: Path) -> str:
    """Text of a problem statement file. PDFs are extracted; other binary files are refused."""
    if path.suffix.lower() == ".pdf":
        return extract_pdf_text(path)
    data = path.read_bytes()
    if b"\0" in data[:8192]:
        raise ProblemStatementError(f"{path.name} is a binary file, not a readable problem statement.")
    return data.decode("utf-8", errors="replace")


def _pdf_candidates(workdir: Path) -> list[Path]:
    pdfs: list[Path] = []
    for d in SEARCH_DIRS:
        base = workdir / d
        if base.is_dir():
            pdfs += sorted(p for p in base.iterdir() if p.is_file() and p.suffix.lower() == ".pdf")
    named = [p for p in pdfs if any(h in p.stem.lower() for h in PDF_NAME_HINTS)]
    if named:
        return named
    if len(pdfs) > 1:
        names = ", ".join(str(p.relative_to(workdir)) for p in pdfs)
        raise ProblemStatementError(
            f"Found several PDFs ({names}) and none is named like a problem statement. "
            "Set the problem statement file on the project."
        )
    return pdfs


def _clip(text: str, max_chars: int) -> str:
    text = text.strip()
    if len(text) > max_chars:
        text = text[:max_chars] + "\n\n[problem statement truncated]"
    return text


def find_problem_statement(workdir: Path, preferred: str | None = None,
                           max_chars: int = 20000) -> tuple[str, str] | None:
    """Return (path, text) of the repo's problem statement, Markdown, text or PDF.

    Order: the project's configured file; standard text names; a PDF named like a problem
    statement (or the only PDF); README.md. Returns None if there is nothing at all, and
    raises ProblemStatementError if the statement exists but can't be used.
    """
    if preferred:
        path = workdir / preferred
        if not path.is_file():
            raise ProblemStatementError(f"The problem statement file {preferred} is not in the repo.")
        text = read_document(path)
        if not text.strip():
            raise ProblemStatementError(f"The problem statement file {preferred} is empty.")
        return preferred, _clip(text, max_chars)

    candidates = [workdir / f for f in PROBLEM_TEXT_FILES] + _pdf_candidates(workdir)
    for path in candidates:
        if path.is_file():
            text = read_document(path)  # an unreadable PDF is an error, not a silent skip
            if text.strip():
                return str(path.relative_to(workdir)), _clip(text, max_chars)
    readme = workdir / "README.md"
    if readme.is_file() and readme.read_text(errors="replace").strip():
        return "README.md", _clip(read_document(readme), max_chars)
    return None
