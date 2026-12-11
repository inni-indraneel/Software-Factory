"""Gates: a change may only move forward when every gate passes. Every result is logged."""

from __future__ import annotations

from .recorder import now_iso
from .tools import ToolError


def command_gate(state, recorder, workspace, name, command, max_chars=4000):
    """Run an allowlisted command in the workspace. Passes only on exit code 0."""
    try:
        result = workspace.run_command(command)
        code, output = result["exit_code"], result["output"]
    except ToolError as exc:
        code, output = -1, str(exc)
    gate = {
        "gate": name,
        "command": command,
        "passed": code == 0,
        "skipped": False,
        "exit_code": code,
        "output": output[-max_chars:],
        "at": now_iso(),
    }
    state["gates"].append(gate)
    recorder.event("gate", **gate)
    return gate


def skipped_gate(state, recorder, name, reason):
    gate = {
        "gate": name,
        "command": "",
        "passed": True,
        "skipped": True,
        "exit_code": None,
        "output": reason,
        "at": now_iso(),
    }
    state["gates"].append(gate)
    recorder.event("gate", **gate)
    return gate
