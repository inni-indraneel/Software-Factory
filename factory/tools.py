"""Sandboxed tools: file access inside a worktree, allowlisted commands, and git."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import threading
import time
from pathlib import Path


class ToolError(RuntimeError):
    pass


TOOL_NAMES = ("read_file", "write_file", "list_dir", "run_command", "git_diff", "git_commit")
GIT_IDENTITY = ["-c", "user.name=Software Factory", "-c", "user.email=factory@localhost"]
EXCLUDES = ["**/__pycache__/**", "**/.pytest_cache/**", "**/.ruff_cache/**", "node_modules/**", "**/*.pyc"]

# Running processes, keyed by pid, so the dashboard can list and kill them.
PROCESSES = {}
_PROC_LOCK = threading.Lock()


def _normalise(argv):
    first = os.path.basename(argv[0])
    if first.startswith("python"):
        first = "python"
    return [first, *argv[1:]]


def is_allowed(command, allowed):
    try:
        argv = shlex.split(command)
    except ValueError:
        return False
    if not argv:
        return False
    norm = _normalise(argv)
    for entry in allowed:
        prefix = _normalise(shlex.split(entry))
        if norm[: len(prefix)] == prefix:
            return True
    return False


def kill_run_processes(run_id):
    """Kill every tracked process that belongs to run_id. Returns how many were killed."""
    killed = 0
    with _PROC_LOCK:
        targets = [pid for pid, entry in PROCESSES.items() if entry["run_id"] == run_id]
        entries = [PROCESSES.pop(pid) for pid in targets]
    for entry in entries:
        try:
            entry["proc"].kill()
            killed += 1
        except OSError:
            pass
    return killed


def list_processes():
    with _PROC_LOCK:
        return [
            {"run_id": e["run_id"], "pid": pid, "command": e["command"], "elapsed_s": round(time.time() - e["started"], 1)}
            for pid, e in PROCESSES.items()
        ]


def trim(text, limit):
    if len(text) <= limit:
        return text
    return text[:limit] + "\n...[truncated]"


class Workspace:
    """A directory agents may touch. Every path is resolved and must stay inside the root."""

    def __init__(self, root, run_id="", allowed_commands=(), timeout=300):
        self.root = Path(root).resolve()
        self.run_id = run_id
        self.allowed = list(allowed_commands)
        self.timeout = float(timeout)

    def resolve(self, rel):
        if not isinstance(rel, str) or not rel:
            raise ToolError("a relative path is required")
        if os.path.isabs(rel):
            raise ToolError("absolute paths are not allowed")
        target = (self.root / rel).resolve()
        if target != self.root and self.root not in target.parents:
            raise ToolError(f"path escapes the workspace: {rel}")
        if ".git" in target.relative_to(self.root).parts:
            raise ToolError("the .git directory is off limits")
        return target

    def read_file(self, path):
        target = self.resolve(path)
        if not target.is_file():
            raise ToolError(f"not a file: {path}")
        return target.read_text(encoding="utf-8", errors="replace")

    def write_file(self, path, content):
        target = self.resolve(path)
        if target.is_dir():
            raise ToolError(f"is a directory: {path}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return f"wrote {len(content)} characters to {path}"

    def list_dir(self, path="."):
        target = self.resolve(path or ".")
        if not target.is_dir():
            raise ToolError(f"not a directory: {path}")
        names = sorted(
            ("d " if child.is_dir() else "f ") + child.name
            for child in target.iterdir()
            if child.name != ".git"
        )
        return "\n".join(names) or "(empty)"

    def run_command(self, command):
        if not isinstance(command, str) or not command.strip():
            raise ToolError("a command is required")
        if not is_allowed(command, self.allowed):
            raise ToolError(f"command not allowlisted: {command}")
        argv = shlex.split(command)
        try:
            proc = subprocess.Popen(
                argv, cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, errors="replace",
            )
        except FileNotFoundError as exc:
            raise ToolError(f"command not found: {argv[0]}") from exc
        with _PROC_LOCK:
            PROCESSES[proc.pid] = {"run_id": self.run_id, "command": command, "started": time.time(), "proc": proc}
        try:
            output, _ = proc.communicate(timeout=self.timeout)
            code = proc.returncode
        except subprocess.TimeoutExpired:
            proc.kill()
            output, _ = proc.communicate()
            code = -9
            output = (output or "") + f"\n[timed out after {self.timeout:.0f}s]"
        finally:
            with _PROC_LOCK:
                PROCESSES.pop(proc.pid, None)
        return {"exit_code": code, "output": output or ""}

    def _git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.root), *GIT_IDENTITY, *args],
            capture_output=True, text=True, errors="replace",
        )

    def _stage_all(self):
        self._git("add", "-A", "--", ".", *[f":(exclude){pattern}" for pattern in EXCLUDES])

    def git_diff(self, base=None):
        self._stage_all()
        args = ["diff", "--cached"] + ([base] if base else [])
        return self._git(*args).stdout

    def git_commit(self, message):
        self._stage_all()
        if self._git("diff", "--cached", "--quiet").returncode == 0:
            return "nothing to commit"
        res = self._git("commit", "-q", "-m", message)
        if res.returncode != 0:
            raise ToolError(f"commit failed: {(res.stderr or res.stdout).strip()[:500]}")
        return f"committed: {message}"


class ToolBox:
    """Dispatches tool calls from agents. Sandbox errors come back as 'ERROR: ...' text the agent can act on."""

    def __init__(self, workspace, recorder=None, max_output_chars=8000):
        self.workspace = workspace
        self.recorder = recorder
        self.max_output = int(max_output_chars)

    def execute(self, tool, args=None):
        if tool not in TOOL_NAMES:
            raise ToolError(f"unknown tool: {tool}")
        args = args or {}
        if not isinstance(args, dict):
            raise ToolError("tool args must be an object")
        ws = self.workspace
        try:
            if tool == "read_file":
                output = ws.read_file(args.get("path"))
            elif tool == "write_file":
                output = ws.write_file(args.get("path"), str(args.get("content", "")))
            elif tool == "list_dir":
                output = ws.list_dir(args.get("path", "."))
            elif tool == "run_command":
                res = ws.run_command(args.get("command"))
                output = f"exit {res['exit_code']}\n{res['output']}"
            elif tool == "git_diff":
                output = ws.git_diff(args.get("base"))
            else:
                output = ws.git_commit(str(args.get("message") or "factory change"))
            ok = True
        except ToolError as exc:
            output = f"ERROR: {exc}"
            ok = False
        if self.recorder is not None:
            self.recorder.event(
                "tool_call", tool=tool, args=json.dumps(args, default=str)[:1000], ok=ok, output=output[:1000]
            )
        return trim(output, self.max_output)
