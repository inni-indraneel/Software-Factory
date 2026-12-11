"""Agent runners. The real one shells out to `opencode run`; tests use a fake."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .config import Config

# Only one agent talks to the model at a time (local Ollama serves one request well).
AGENT_LOCK = threading.Lock()


@dataclass
class AgentResult:
    role: str
    text: str
    ok: bool
    exit_code: int
    duration_s: float
    tokens_in: int = 0
    tokens_out: int = 0
    tool_calls: int = 0
    error: str | None = None
    session_id: str | None = None


class AgentRunner(Protocol):
    def run(self, role: str, prompt: str, workdir: Path,
            session_id: str | None = None) -> AgentResult:
        """Run one agent turn. With session_id, continue that conversation."""
        ...


def session_id_from_events(stdout: str) -> str | None:
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            sid = json.loads(line).get("sessionID")
        except json.JSONDecodeError:
            continue
        if sid:
            return str(sid)
    return None


def parse_opencode_events(stdout: str) -> tuple[str, int, int, int]:
    """Read `opencode run --format json` output: (text, tokens_in, tokens_out, tool_calls)."""
    texts: list[str] = []
    tokens_in = tokens_out = tool_calls = 0
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        kind = str(event.get("type", ""))
        part = event.get("part") or {}
        if kind == "text" and part.get("text"):
            texts.append(part["text"])
        elif kind == "step_finish":
            tokens = part.get("tokens") or {}
            tokens_in += int(tokens.get("input") or 0)
            tokens_out += int(tokens.get("output") or 0) + int(tokens.get("reasoning") or 0)
        elif "tool" in kind:
            tool_calls += 1
    return "\n".join(texts).strip(), tokens_in, tokens_out, tool_calls


class OpencodeRunner:
    """Runs one agent turn with `opencode run` in the run's workspace."""

    def __init__(self, config: Config):
        self.config = config

    def command(self, prompt: str, session_id: str | None = None) -> list[str]:
        cmd = [self.config.opencode_bin, "run", "--format", "json", "--pure",
               "-m", self.config.model]
        if session_id:
            cmd += ["--session", session_id]
        return [*cmd, prompt]

    def run(self, role: str, prompt: str, workdir: Path,
            session_id: str | None = None) -> AgentResult:
        env = dict(os.environ, OPENCODE_CONFIG=self.config.opencode_config)
        with AGENT_LOCK:
            start = time.monotonic()
            try:
                proc = subprocess.run(
                    self.command(prompt, session_id),
                    cwd=workdir,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=self.config.step_timeout_s,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                out = _as_text(exc.stdout)
                text, t_in, t_out, tools = parse_opencode_events(out)
                return AgentResult(
                    role, text, False, -1, time.monotonic() - start, t_in, t_out, tools,
                    error=f"timed out after {self.config.step_timeout_s}s",
                    session_id=session_id_from_events(out) or session_id,
                )
            except FileNotFoundError:
                return AgentResult(
                    role, "", False, -1, 0.0,
                    error=f"opencode binary not found: {self.config.opencode_bin}",
                )
            duration = time.monotonic() - start
        text, t_in, t_out, tools = parse_opencode_events(proc.stdout)
        error = None
        if proc.returncode != 0:
            error = (proc.stderr or "").strip()[-2000:] or f"exit code {proc.returncode}"
        return AgentResult(
            role, text, proc.returncode == 0, proc.returncode, duration, t_in, t_out, tools, error,
            session_id=session_id_from_events(proc.stdout) or session_id,
        )


def _as_text(value: bytes | str | None) -> str:
    if value is None:
        return ""
    return value.decode(errors="replace") if isinstance(value, bytes) else value
