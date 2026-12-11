"""Run recorder: append-only event log plus named artifacts per run."""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime
from pathlib import Path


def now_iso():
    return datetime.now(UTC).isoformat(timespec="seconds")


class Recorder:
    def __init__(self, run_dir):
        self.dir = Path(run_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.events_path = self.dir / "events.jsonl"
        self._lock = threading.Lock()

    def event(self, kind, **data):
        line = json.dumps({"ts": now_iso(), "kind": kind, **data}, default=str)
        with self._lock, self.events_path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    def write_text(self, name, text):
        (self.dir / name).write_text(text, encoding="utf-8")

    def write_json(self, name, obj):
        (self.dir / name).write_text(json.dumps(obj, indent=2, default=str), encoding="utf-8")

    def read_events(self, limit=300):
        if not self.events_path.exists():
            return []
        lines = self.events_path.read_text(encoding="utf-8").splitlines()[-limit:]
        events = []
        for line in lines:
            try:
                events.append(json.loads(line))
            except ValueError:
                continue
        return events
