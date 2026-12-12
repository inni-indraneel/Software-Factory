"""Live agent logs: read an agent call's event log (JSON lines) as readable entries.

The runner writes one line per opencode event while the call runs. This module turns those
lines into entries for the board: what the agent said, which tools it used, tokens per step,
and errors. It reads incrementally (`after` = how many lines were already seen), consumes only
complete lines so a half-written line is never lost, and never sends file contents to the
browser (a `write` call shows the path and size, not the file).
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path

LOG_NAME = re.compile(r"^\d{2,4}-[a-z_]+\.jsonl$")
OUTPUT_LIMIT = 1500
TEXT_LIMIT = 4000
MAX_LINE_BYTES = 262_144  # a single event bigger than this is skipped, not parsed


def log_name(seq: int, role: str) -> str:
    return f"{seq:02d}-{role}.jsonl"


def _clip(text, limit: int) -> str:
    text = "" if text is None else str(text)
    return text if len(text) <= limit else text[:limit] + f"\n... ({len(text) - limit} more characters)"


def summarize_input(tool: str, data) -> str:
    """One line describing what a tool call did, without the bulk (no file contents)."""
    if not isinstance(data, dict):
        return _clip(data, 200)
    path = data.get("filePath") or data.get("path") or data.get("file")
    if tool == "bash":
        return _clip(data.get("command", ""), 300)
    if tool in ("write", "create"):
        return f"{path} ({len(str(data.get('content', '')))} characters)"
    if tool in ("edit", "patch", "multiedit"):
        return f"{path}"
    if tool in ("read", "list"):
        return f"{path or data.get('dir', '')}"
    if tool in ("glob", "grep"):
        return _clip(data.get("pattern", ""), 200) + (f" in {data['path']}" if data.get("path") else "")
    if tool == "todowrite":
        todos = data.get("todos") or []
        return f"{len(todos)} item(s): " + "; ".join(str(t.get("content", ""))[:60] for t in todos[:4])
    if tool == "webfetch":
        return _clip(data.get("url", ""), 200)
    return _clip(json.dumps(data, default=str), 200)


def _iso(ms) -> str | None:
    try:
        return datetime.fromtimestamp(float(ms) / 1000, UTC).strftime("%H:%M:%S")
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def parse_event(event: dict) -> dict | None:
    """One opencode event as a log entry, or None for events that carry nothing to read."""
    kind = str(event.get("type", ""))
    part = event.get("part") or {}
    at = _iso(event.get("timestamp") or (part.get("time") or {}).get("start"))
    if kind == "tool_use":
        state = part.get("state") or {}
        t = state.get("time") or {}
        ms = (t.get("end") - t.get("start")) if t.get("end") and t.get("start") else None
        tool = str(part.get("tool") or "tool")
        output = state.get("output") if tool not in ("write", "edit", "multiedit") else ""
        return {"kind": "tool", "at": at or _iso(t.get("start")), "tool": tool,
                "summary": summarize_input(tool, state.get("input")),
                "status": state.get("status", "?"), "ms": ms,
                "output": _clip(output, OUTPUT_LIMIT) if output else "",
                "error": _clip(state.get("error"), 400) if state.get("error") else ""}
    if kind == "text" and part.get("text"):
        return {"kind": "text", "at": at, "text": _clip(part["text"], TEXT_LIMIT)}
    if kind in ("reasoning", "thinking") and part.get("text"):
        return {"kind": "thinking", "at": at, "text": _clip(part["text"], 800)}
    if kind == "step_finish":
        tokens = part.get("tokens") or {}
        return {"kind": "step", "at": at, "tokens_in": int(tokens.get("input") or 0),
                "tokens_out": int(tokens.get("output") or 0) + int(tokens.get("reasoning") or 0),
                "reason": part.get("reason", "")}
    if kind == "error":
        err = event.get("error") or part.get("error") or {}
        msg = err.get("message") if isinstance(err, dict) else err
        data = err.get("data", {}) if isinstance(err, dict) else {}
        msg = msg or (data.get("message") if isinstance(data, dict) else None) or json.dumps(err)
        return {"kind": "error", "at": at, "text": _clip(msg, 800)}
    if kind in ("stderr", "raw"):
        return {"kind": kind, "at": None, "text": _clip(event.get("text"), 600)}
    return None


def read_entries(path: Path, after: int = 0, limit: int = 400,
                 redact: list[str] | None = None) -> dict:
    """Entries from line `after` on. Returns {"entries", "next", "total_lines"}; pass `next`
    back as `after` to get only what is new."""
    redact = [r for r in (redact or []) if r and len(r) >= 8]
    if not path.exists():
        return {"entries": [], "next": after, "total_lines": 0}
    entries: list[dict] = []
    consumed = after
    with path.open("rb") as fh:
        for n, raw in enumerate(fh):
            if n < after:
                continue
            if not raw.endswith(b"\n"):  # still being written: take it next time
                break
            consumed = n + 1
            if len(raw) > MAX_LINE_BYTES:
                entries.append({"kind": "raw", "at": None, "text": f"(a {len(raw)}-byte event was skipped)"})
                continue
            line = raw.decode("utf-8", errors="replace").strip()
            for secret in redact:
                line = line.replace(secret, "[REDACTED]")
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                entries.append({"kind": "raw", "at": None, "text": _clip(line, 300)})
                continue
            entry = parse_event(event) if isinstance(event, dict) else None
            if entry:
                entry["i"] = n
                entries.append(entry)
            if len(entries) >= limit:
                break
    return {"entries": entries, "next": consumed, "total_lines": consumed}
