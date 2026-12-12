"""Agent runners. The real one shells out to `opencode run`; tests use a fake."""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from . import e2e, procs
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
    model: str | None = None


class AgentRunner(Protocol):
    def run(self, role: str, prompt: str, workdir: Path,
            session_id: str | None = None, log_path: Path | None = None) -> AgentResult:
        """Run one agent turn. With session_id, continue that conversation. With log_path,
        write the agent's events there as they happen (JSON lines)."""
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


REMOTE_KEY_ENV = "THERIXAI_API_KEY"
OPENCODE_KEY_ENV = "OPENCODE_API_KEY"
OPENROUTER_KEY_ENV = "OPENROUTER_API_KEY"


def write_runtime_opencode_config(config: Config) -> Path:
    """The factory's opencode config plus the hosted providers that are set up. API keys stay
    out of the file: opencode reads each from its environment variable at call time."""
    base = json.loads(Path(config.opencode_config).read_text())
    if not config.llm_token and not config.openrouter_ready():
        return Path(config.opencode_config)
    providers = base.setdefault("provider", {})
    if config.llm_token:
        providers["therixai"] = {
            "npm": "@ai-sdk/openai-compatible",
            "name": "TherixAI",
            "options": {"baseURL": config.llm_base_url, "apiKey": "{env:" + REMOTE_KEY_ENV + "}"},
            "models": {config.llm_model: {"name": config.llm_model, "tools": True}},
        }
    if config.openrouter_ready():
        providers["openrouter"] = {
            "npm": "@ai-sdk/openai-compatible",
            "name": "OpenRouter",
            "options": {"baseURL": config.openrouter_base_url,
                        "apiKey": "{env:" + OPENROUTER_KEY_ENV + "}"},
            "models": {config.openrouter_model: {"name": config.openrouter_model,
                                                 "tools": True}},
        }
    path = Path(config.runs_dir).resolve() / "opencode.runtime.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(base, indent=2))
    return path


class OpencodeRunner:
    """Runs one agent turn with `opencode run` in the run's workspace."""

    def __init__(self, config: Config, model_fn=None):
        self.config = config
        self.model_fn = model_fn or (lambda: config.model)
        self.opencode_config = write_runtime_opencode_config(config)

    def command(self, prompt: str, session_id: str | None = None,
                model: str | None = None, workdir: Path | None = None) -> list[str]:
        cmd = [self.config.opencode_bin, "run", "--format", "json", "--pure",
               "-m", model or self.config.model]
        if workdir is not None:
            cmd += ["--dir", str(Path(workdir).resolve())]
        if session_id:
            cmd += ["--session", session_id]
        return [*cmd, prompt]

    def env_for(self, model: str, workdir: Path | None = None) -> dict[str, str]:
        env = dict(os.environ, OPENCODE_CONFIG=str(self.opencode_config), CI="true")
        if self.config.e2e != "off":  # so the browser tester can run its own tests
            env.update(e2e.browser_setup(self.config.e2e_browser_path).env)
        if workdir is not None:
            # opencode takes its project folder from $PWD, not from the process's working
            # directory. Left alone, $PWD is the folder the factory was started in, and the
            # agents would edit the factory instead of the run's workspace.
            env["PWD"] = str(Path(workdir).resolve())
        # Each key reaches only the calls that use its provider, never a shell's stray copy.
        env.pop(REMOTE_KEY_ENV, None)
        env.pop(OPENCODE_KEY_ENV, None)
        env.pop(OPENROUTER_KEY_ENV, None)
        if model.startswith("therixai/") and self.config.llm_token:
            env[REMOTE_KEY_ENV] = self.config.llm_token
        if model.startswith("opencode/") and self.config.opencode_api_key:
            env[OPENCODE_KEY_ENV] = self.config.opencode_api_key
        if model.startswith("openrouter/") and self.config.openrouter_api_key:
            env[OPENROUTER_KEY_ENV] = self.config.openrouter_api_key
        return env

    def _secrets(self) -> list[str]:
        return self.config.known_secrets()

    def run(self, role: str, prompt: str, workdir: Path,
            session_id: str | None = None, log_path: Path | None = None) -> AgentResult:
        model = self.model_fn()
        env = self.env_for(model, workdir)
        log = None
        on_line = None
        if log_path:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log = log_path.open("a", buffering=1)
            secrets = self._secrets()

            def on_line(stream: str, line: str) -> None:
                for secret in secrets:  # the agent may echo its environment into its output
                    line = line.replace(secret, "[REDACTED]")
                line = line.rstrip("\n")
                if not line:
                    return
                if stream == "stdout" and line.startswith("{"):
                    log.write(line + "\n")
                else:
                    kind = "stderr" if stream == "stderr" else "raw"
                    log.write(json.dumps({"type": kind, "text": line}) + "\n")
        try:
            return self._run_locked(role, prompt, workdir, session_id, model, env, on_line)
        finally:
            if log:
                log.close()

    def _run_locked(self, role, prompt, workdir, session_id, model, env, on_line) -> AgentResult:
        with AGENT_LOCK:
            start = time.monotonic()
            try:
                proc = procs.run(self.command(prompt, session_id, model, workdir), cwd=workdir, env=env,
                                 timeout=self.config.step_timeout_s, on_line=on_line)
            except FileNotFoundError:
                return AgentResult(
                    role, "", False, -1, 0.0,
                    error=f"opencode binary not found: {self.config.opencode_bin}", model=model,
                )
            duration = time.monotonic() - start
        text, t_in, t_out, tools = parse_opencode_events(proc.stdout)
        sid = session_id_from_events(proc.stdout) or session_id
        if proc.timed_out:
            return AgentResult(role, text, False, -1, duration, t_in, t_out, tools,
                               error=f"timed out after {self.config.step_timeout_s}s",
                               session_id=sid, model=model)
        error = None
        if proc.returncode != 0:
            error = (proc.stderr or "").strip()[-2000:] or f"exit code {proc.returncode}"
        return AgentResult(
            role, text, proc.returncode == 0, proc.returncode, duration, t_in, t_out, tools, error,
            session_id=sid, model=model,
        )


def _as_text(value: bytes | str | None) -> str:
    if value is None:
        return ""
    return value.decode(errors="replace") if isinstance(value, bytes) else value
