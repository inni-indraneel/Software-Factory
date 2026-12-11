"""Shared helpers for the factory scripts. Standard library only."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import time
from pathlib import Path

FACTORY_DIR = ".factory"

# Exit codes understood by Gas City check steps.
EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_INFRA = 75  # infrastructure unreachable: does not use an attempt
EXIT_HOLD = 78

OUTPUT_TAIL = 8000  # characters of command output kept in records


class InfraError(Exception):
    """Raised when the environment, not the change, is broken."""


def factory_dir(workdir: Path) -> Path:
    d = Path(workdir) / FACTORY_DIR
    d.mkdir(parents=True, exist_ok=True)
    return d


def load_json(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(path: Path, data) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    tmp.replace(path)


def tail(text: str, limit: int = OUTPUT_TAIL) -> str:
    if len(text) <= limit:
        return text
    return "...[truncated]...\n" + text[-limit:]


def run(cmd: str, cwd: Path, timeout: int = 600, env: dict | None = None) -> dict:
    """Run a shell command and record what happened. Never raises on failure."""
    started = time.time()
    full_env = dict(os.environ)
    full_env.setdefault("CI", "1")
    if env:
        full_env.update(env)
    try:
        proc = subprocess.run(
            cmd,
            shell=True,
            cwd=str(cwd),
            env=full_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            timeout=timeout,
        )
        code, out, timed_out = proc.returncode, proc.stdout, False
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout or ""
        if isinstance(out, bytes):
            out = out.decode(errors="replace")
        code, timed_out = 124, True
    return {
        "cmd": cmd,
        "exit_code": code,
        "timed_out": timed_out,
        "seconds": round(time.time() - started, 1),
        "output": tail(out),
    }


def git(workdir: Path, *args: str, check: bool = True) -> str:
    proc = subprocess.run(
        ["git", *args], cwd=str(workdir), stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, errors="replace",
    )
    if check and proc.returncode != 0:
        raise InfraError(f"git {' '.join(shlex.quote(a) for a in args)} failed: {proc.stderr.strip()}")
    return proc.stdout


def bead_metadata(bead_id: str) -> dict:
    """Read a bead's metadata through bd. Returns {} if bd is unavailable."""
    try:
        proc = subprocess.run(
            ["bd", "show", bead_id, "--json"], stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, timeout=60,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return {}
    text = proc.stdout
    start = min([i for i in (text.find("{"), text.find("[")) if i >= 0], default=-1)
    if start < 0:
        return {}
    try:
        data = json.loads(text[start:])
    except json.JSONDecodeError:
        return {}
    if isinstance(data, list):
        data = data[0] if data else {}
    meta = data.get("metadata") or {}
    return meta if isinstance(meta, dict) else {}


def resolve_workdir(explicit: str | None = None) -> Path:
    """Find the run's workdir: --workdir, $FACTORY_WORKDIR, or the workflow root's gc.var.workdir."""
    if explicit:
        return Path(explicit).resolve()
    if os.environ.get("FACTORY_WORKDIR"):
        return Path(os.environ["FACTORY_WORKDIR"]).resolve()
    bead = os.environ.get("GC_BEAD_ID", "")
    seen = set()
    while bead and bead not in seen:
        seen.add(bead)
        meta = bead_metadata(bead)
        if meta.get("gc.var.workdir"):
            return Path(meta["gc.var.workdir"]).resolve()
        bead = meta.get("gc.root_bead_id", "")
    raise InfraError("cannot find the run workdir (no --workdir, FACTORY_WORKDIR or gc.var.workdir)")


def write_report(workdir: Path, name: str, text: str) -> Path:
    path = factory_dir(workdir) / "reports" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    with (factory_dir(workdir) / "reports" / "log.md").open("a") as log:
        log.write(f"\n---\n\n{text}\n")
    return path
