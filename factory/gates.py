"""Deterministic checks the factory runs on its own work. A blocking failure means retry."""

from __future__ import annotations

import re
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath


@dataclass
class GateResult:
    name: str
    passed: bool
    blocking: bool
    detail: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def _tail(text: str, limit: int = 3000) -> str:
    return text if len(text) <= limit else "..." + text[-limit:]


def command_gate(name: str, command: str | None, workdir: Path, timeout: int) -> GateResult:
    if not command:
        return GateResult(name, False, True, "No command configured or detected.")
    try:
        proc = subprocess.run(
            command, shell=True, cwd=workdir, capture_output=True, text=True, timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return GateResult(name, False, True, f"`{command}` timed out after {timeout}s.")
    output = _tail((proc.stdout or "") + (proc.stderr or ""))
    if proc.returncode == 0:
        return GateResult(name, True, True, f"`{command}` passed.\n{output}")
    return GateResult(name, False, True, f"`{command}` exited {proc.returncode}.\n{output}")


def is_test_path(path: str) -> bool:
    p = PurePosixPath(path)
    name = p.name.lower()
    return (
        any(part in {"test", "tests", "__tests__", "spec", "specs"} for part in p.parts[:-1])
        or name.startswith("test_")
        or name.endswith(("_test.py", "_test.go", "_spec.rb"))
        or ".test." in name
        or ".spec." in name
    )


def tests_added_gate(changed: list[str]) -> GateResult:
    tests = [f for f in changed if is_test_path(f)]
    if tests:
        return GateResult("tests-added", True, True, "Test files changed: " + ", ".join(tests))
    return GateResult("tests-added", False, True, "No test files were added or changed.")


def secrets_gate(diff_text: str, patterns: list[str]) -> GateResult:
    compiled = [re.compile(p) for p in patterns]
    hits = []
    for line in diff_text.splitlines():
        if not line.startswith("+") or line.startswith("+++"):
            continue
        if any(rx.search(line) for rx in compiled):
            hits.append(line[:120])
    if hits:
        return GateResult("no-secrets", False, True, "Possible secrets added:\n" + "\n".join(hits))
    return GateResult("no-secrets", True, True, "No secret patterns in added lines.")


def scope_gate(changed: list[str], planned: list[str]) -> GateResult:
    """Advisory: flags files changed outside the plan. Plans from small models are rough."""
    if not planned:
        return GateResult("scope", True, False, "Plan listed no files; scope not checked.")
    planned_set = {p.strip("/") for p in planned}
    extra = [
        f for f in changed
        if f not in planned_set and not is_test_path(f)
        and not any(f.startswith(p.rstrip("/") + "/") for p in planned_set)
    ]
    if extra:
        return GateResult("scope", False, False, "Changed outside the plan: " + ", ".join(extra))
    return GateResult("scope", True, False, "All non-test changes are in planned files.")


def nonempty_gate(changed: list[str]) -> GateResult:
    if changed:
        return GateResult("has-changes", True, True, f"{len(changed)} file(s) changed.")
    return GateResult("has-changes", False, True, "The agents made no changes.")
