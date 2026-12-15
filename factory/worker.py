"""Background worker: runs queued runs one at a time, in submission order."""

from __future__ import annotations

import queue
import threading

from .pipeline import Pipeline
from .store import Recorder, RunStore


class Worker:
    def __init__(self, store: RunStore, pipeline: Pipeline):
        self.store = store
        self.pipeline = pipeline
        self._queue: queue.Queue[str] = queue.Queue()
        self._thread: threading.Thread | None = None

    def recover(self) -> None:
        """After a restart: re-queue queued runs, fail runs that were mid-flight."""
        for run in sorted(self.store.list(), key=lambda r: r.created_at):
            if run.status == "queued":
                self._queue.put(run.id)
            elif run.status == "running":
                run.status, run.stage = "failed", "failed"
                run.error = "Interrupted: the factory stopped while this run was in progress."
                self.store.save(run)
                Recorder(self.store, run.id).event("run_failed", error=run.error)

    def submit(self, run_id: str) -> None:
        self._queue.put(run_id)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="factory-worker", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while True:
            run_id = self._queue.get()
            self._process(self.store.load(run_id))
            self._queue.task_done()

    def _process(self, run) -> None:
        if run and run.status == "queued":
            self.pipeline.resume(run) if run.resume_pending else self.pipeline.execute(run)

    def drain(self) -> None:
        """Process everything queued on the calling thread (used by tests and the CLI)."""
        while not self._queue.empty():
            self._process(self.store.load(self._queue.get()))
            self._queue.task_done()
