"""Deterministic checks the factory runs on its own work. A blocking failure means retry."""

from __future__ import annotations

import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath

from . import procs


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


NO_TEST_COMMAND = (
    "No test command was found, so the tests could not run. The factory looks for a test "
    "script at the repo root or one folder down: package.json \"scripts\": {\"test\": ...}, "
    "pyproject.toml / pytest.ini, go.mod, Cargo.toml or a Makefile `test` target. Add one: "
    "either a root test script that runs every package's tests, or a test script in each "
    "package folder (for example backend/ and frontend/)."
)


def command_gate(name: str, command: str | None, workdir: Path, timeout: int,
                 extra_env: dict[str, str] | None = None) -> GateResult:
    if not command:
        return GateResult(name, False, True, NO_TEST_COMMAND)
    # CI=true makes test runners (React, Jest, Vitest) run once instead of waiting in watch mode.
    result = procs.run(command, shell=True, cwd=workdir, timeout=timeout,
                       env={**os.environ, "CI": "true", **(extra_env or {})})
    output = _tail(result.stdout + result.stderr)
    if result.timed_out:
        return GateResult(name, False, True, f"`{command}` timed out after {timeout}s.\n{output}")
    if result.returncode == 0:
        return GateResult(name, True, True, f"`{command}` passed.\n{output}")
    return GateResult(name, False, True, f"`{command}` exited {result.returncode}.\n{output}")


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


# "password: 'xxxxxxxx'" style assignments. Test fixtures are full of them (`jwtSecret:
# "test-secret"`, a login password), so this loose rule is skipped in test files and ignores
# values that are obviously placeholders. Real credential formats and the factory's own keys
# are still caught everywhere.
LOOSE_ASSIGNMENT = re.compile(
    r"(?i)(password|passwd|secret|api_key|apikey|token)\s*[:=]\s*['\"]([^'\"\s]{8,})['\"]")
PLACEHOLDER = re.compile(
    r"(?i)test|example|dummy|sample|fake|mock|fixture|changeme|change-me|placeholder|"
    r"your[-_]|<.+>|xxx|\*\*\*|\$\{|localhost|password123|secret123|^dev[-_]|^local[-_]")


def _looks_like_a_real_secret(line: str) -> bool:
    return any(not PLACEHOLDER.search(m.group(2)) for m in LOOSE_ASSIGNMENT.finditer(line))


def secrets_gate(diff_text: str, patterns: list[str]) -> GateResult:
    compiled = [re.compile(p) for p in patterns]
    hits: list[str] = []
    path = ""
    for line in diff_text.splitlines():
        if line.startswith("+++"):
            path = line[4:].removeprefix("b/") if line[4:] != "/dev/null" else ""
            continue
        if not line.startswith("+"):
            continue
        strong = any(rx.search(line) for rx in compiled)
        loose = (not is_test_path(path)) and _looks_like_a_real_secret(line)
        if strong or loose:
            hits.append(f"{path or '?'}: {line[1:].strip()[:110]}")
    if hits:
        return GateResult("no-secrets", False, True, "Possible secrets added:\n" + "\n".join(hits))
    return GateResult("no-secrets", True, True, "No secret patterns in added lines.")


def outside_workspace_gate(entries: list[str]) -> GateResult:
    """Warning: an agent changed files outside the run's workspace (e.g. in the factory's
    own folder). Those changes are not part of the run, so its gates can't see them."""
    return GateResult("outside-workspace", False, False,
                      "Agents changed files outside the run's workspace: " + ", ".join(entries))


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
