"""Reporting to Factory Floor, the organisers' live screen (see the Buildathon reporting guide).

Messages: `pipeline` when a run starts, `stage_change` on every stage move, a `heartbeat` every
60 s from a timer thread (so it keeps going while an agent is busy), and the compulsory `done`
when a run ships. Reporting never raises: every error is caught, logged and ignored.
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from collections.abc import Callable
from pathlib import Path

from . import __version__
from .store import Run, now_iso

# Our stage names, in order (the guide allows 1-20 names of up to 30 characters).
STAGES = ["understand", "plan", "write_tests", "implement", "gates", "e2e", "review", "commit",
          "push"]

NOW = {
    "understand": "Reading the codebase and setting up the workspace",
    "plan": "Planner agent is planning the change",
    "write_tests": "Test writer agent is writing tests",
    "implement": "Implementer agent is writing the code",
    "gates": "Running the tests and quality gates",
    "e2e": "Browser tester is testing the running app in a headless browser",
    "review": "Reviewer agent is checking the diff against the standards",
    "commit": "Committing the result",
    "push": "Pushing the branch to the repo",
}

RATE_LIMIT = 30  # messages a minute, from the guide
RATE_MARGIN = 2  # stay a little under it


def parse_test_counts(output: str) -> dict | None:
    """{passed, failed} from a test run's output (pytest, jest/vitest, mocha, go-style)."""
    text = output.lower()
    passed = sum(int(n) for n in re.findall(r"(\d+) (?:passed|passing)", text))
    failed = sum(int(n) for n in re.findall(r"(\d+) (?:failed|failing)", text))
    errors = sum(int(n) for n in re.findall(r"(\d+) errors?\b", text))
    if passed == failed == errors == 0:
        ok = len(re.findall(r"^(?:--- pass|ok\s)", text, re.MULTILINE))
        bad = len(re.findall(r"^(?:--- fail|fail\s)", text, re.MULTILINE))
        if ok == bad == 0:
            return None
        return {"passed": ok, "failed": bad}
    return {"passed": passed, "failed": failed + errors}


def clip(text: str, limit: int = 200) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


class NullReporter:
    """Used when Factory Floor reporting is off."""

    enabled = False

    def start(self) -> None: ...
    def stop(self) -> None: ...
    def run_started(self, run: Run) -> None: ...
    def stage(self, run: Run, stage: str, note: str = "") -> None: ...
    def agent(self, active: bool) -> None: ...
    def tests(self, output: str) -> None: ...
    def run_finished(self, run: Run) -> None: ...

    def status(self) -> dict:
        return {"enabled": False}


class FloorReporter(NullReporter):
    enabled = True

    def __init__(self, url: str, token: str, usage_fn: Callable[[], dict], model: str,
                 log_dir: Path, heartbeat_s: float = 60.0, timeout_s: float = 5.0,
                 done_retry_s: float = 10.0, done_retry_for_s: float = 600.0):
        self.url, self._token, self.model = url, token, model
        self.usage_fn = usage_fn
        self.heartbeat_s, self.timeout_s = heartbeat_s, timeout_s
        self.done_retry_s, self.done_retry_for_s = done_retry_s, done_retry_for_s
        self.log_path = Path(log_dir) / "floor-reports.jsonl"
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._sent: deque[float] = deque()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.started = False  # set when the heartbeat timer starts, not at the first run
        self.state: dict = {
            "stage": STAGES[0], "status": "working", "now": "",
            "progress": {"done": 0, "total": len(STAGES)}, "agents_active": 0,
            "human_interventions": 0,  # the factory has no human steps
        }
        self.tests_state: dict | None = None
        self.done_in_background = True  # the CLI sets False so `done` is sent before exiting
        self.links: dict = {}
        self.last: dict = {}

    # -- sending -----------------------------------------------------------------------

    def _allowed(self) -> bool:
        with self._lock:
            now = time.monotonic()
            while self._sent and now - self._sent[0] > 60:
                self._sent.popleft()
            if len(self._sent) >= RATE_LIMIT - RATE_MARGIN:
                return False
            self._sent.append(now)
            return True

    def send(self, event: dict, force: bool = False) -> int | None:
        """POST one event. Returns the HTTP status, or None if not sent. Never raises."""
        kind = event.get("type")
        if not force and not self._allowed():
            self._log(kind, None, "skipped: rate limit")
            return None
        try:
            body = json.dumps(event).encode()
            if len(body) > 32_000:
                event = {k: v for k, v in event.items() if k not in ("usage", "links")}
                body = json.dumps(event).encode()
            req = urllib.request.Request(self.url, data=body, method="POST", headers={
                "Authorization": f"Bearer {self._token}", "Content-Type": "application/json",
                # The Floor server sits behind Cloudflare, which rejects Python's default
                # "Python-urllib" agent with error 1010. Identify ourselves honestly instead.
                "User-Agent": f"software-factory/{__version__}",
            })
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                code = resp.status
                detail = resp.read(2000).decode(errors="replace")
        except urllib.error.HTTPError as exc:
            code = exc.code
            detail = exc.read(2000).decode(errors="replace") if exc.fp else str(exc)
        except Exception as exc:  # noqa: BLE001 - reporting must never crash the factory
            self._log(kind, None, f"error: {type(exc).__name__}: {exc}")
            return None
        self._log(kind, code, "" if code == 202 else detail)
        return code

    def _log(self, kind, code, detail: str) -> None:
        self.last = {"type": kind, "code": code, "detail": detail[:500], "at": now_iso()}
        try:
            with self.log_path.open("a") as fh:
                fh.write(json.dumps(self.last) + "\n")
        except OSError:
            pass

    # -- message builders --------------------------------------------------------------

    def _usage(self) -> dict:
        try:
            u = self.usage_fn()
        except Exception:  # noqa: BLE001
            return {}
        # Tokens per model, no cost_usd: the guide says to leave it out for a local model,
        # and the organisers price their own model from its tokens.
        entries: list[dict] = []
        rest_in, rest_out = u.get("tokens_in", 0), u.get("tokens_out", 0)
        for model, per in (u.get("by_model") or {}).items():
            entries.append({"model": model.split("/", 1)[-1], "input_tokens": per.get("tokens_in", 0),
                            "output_tokens": per.get("tokens_out", 0)})
            rest_in -= per.get("tokens_in", 0)
            rest_out -= per.get("tokens_out", 0)
        if rest_in > 0 or rest_out > 0 or not entries:  # older runs without a per-model split
            entries.insert(0, {"model": self.model, "input_tokens": max(rest_in, 0),
                               "output_tokens": max(rest_out, 0)})
        return {"llm_calls": u.get("agent_calls", 0), "by_model": entries}

    def snapshot(self, kind: str = "heartbeat") -> dict:
        with self._lock:
            event = {"type": kind, **json.loads(json.dumps(self.state))}
            if self.tests_state:
                event["tests"] = dict(self.tests_state)
            if self.links:
                event["links"] = dict(self.links)
        event["usage"] = self._usage()
        return event

    # -- lifecycle -----------------------------------------------------------------------

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._beat, name="floor-heartbeat", daemon=True)
        self._thread.start()
        # Heartbeats begin now, not at the first run: the screen marks a tile STALLED after
        # three minutes of silence, and an idle factory is still alive. "waiting_on_human"
        # is honest (a person has to submit a feature request) and, unlike "working", never
        # clears a finish time that an earlier `done` set.
        with self._lock:
            self.started = True
            if self.state.get("status") not in ("done", "blocked"):
                self.state.update(status="waiting_on_human", agents_active=0,
                                  now="Factory online, waiting for a feature request")
        event = self.snapshot("pipeline")
        event["stages"] = list(STAGES)
        threading.Thread(target=self.send, args=(event,), daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _beat(self) -> None:
        while not self._stop.wait(self.heartbeat_s):
            if self.started:
                self.send(self.snapshot("heartbeat"))

    def run_started(self, run: Run) -> None:
        with self._lock:
            self.started = True
            self.tests_state = None
            self.state.update(stage=STAGES[0], status="working",
                              now=clip(f"Starting {run.id}: {run.title or run.request}"),
                              progress={"done": 0, "total": len(STAGES)})
            self.links = {"repo": run.repo} if run.repo.startswith("https://") else {}
        event = self.snapshot("pipeline")
        event["stages"] = list(STAGES)
        self.send(event)

    def stage(self, run: Run, stage: str, note: str = "") -> None:
        if stage not in STAGES:
            return
        with self._lock:
            self.state.update(stage=stage, status="working",
                              now=clip(note or f"{NOW[stage]} ({run.id})"),
                              progress={"done": STAGES.index(stage), "total": len(STAGES)})
        self.send(self.snapshot("stage_change"))

    def agent(self, active: bool) -> None:
        with self._lock:
            self.state["agents_active"] = 1 if active else 0

    def tests(self, output: str) -> None:
        counts = parse_test_counts(output)
        if counts:
            with self._lock:
                self.tests_state = counts

    def run_finished(self, run: Run) -> None:
        if run.status == "done":
            tests = self.tests_state or {}
            summary = f"{run.title or run.request.splitlines()[0]} shipped"
            if tests:
                total = tests.get("passed", 0) + tests.get("failed", 0)
                summary += f", {tests.get('passed', 0)}/{total} tests passing"
            if run.pushed:
                summary += f", pushed to {run.branch}"
            with self._lock:
                self.state.update(status="done", agents_active=0, now=clip(summary),
                                  progress={"done": len(STAGES), "total": len(STAGES)})
            event = self.snapshot("done")
            event["message"] = clip(summary)
            # Compulsory: keep trying until the server takes it.
            if self.done_in_background:
                threading.Thread(target=self._send_done, args=(event,), daemon=True).start()
            else:
                self._send_done(event)
        else:
            with self._lock:
                self.state.update(status="blocked", agents_active=0,
                                  now=clip(f"{run.id} stopped: {run.error or 'failed'}"))
            self.send(self.snapshot("heartbeat"))

    def _send_done(self, event: dict) -> None:
        deadline = time.monotonic() + self.done_retry_for_s
        while True:
            code = self.send(event, force=True)
            if code is not None and (200 <= code < 300 or code in (400, 401)):
                return  # accepted, or a problem retrying can't fix (see the log)
            if time.monotonic() >= deadline or self._stop.is_set():
                return
            time.sleep(self.done_retry_s)

    def status(self) -> dict:
        return {"enabled": True, "url": self.url, "started": self.started,
                "status": self.state.get("status"), "stage": self.state.get("stage"),
                "last": self.last}


def check_event() -> dict:
    """What `factory floor-check` sends: the stages, with the factory idle."""
    return {"type": "pipeline", "stages": list(STAGES), "stage": STAGES[0],
            "status": "waiting_on_human", "now": "Factory online, waiting for the feature request"}


def create_reporter(config, usage_fn: Callable[[], dict]) -> NullReporter:
    token = config.floor_team_token()
    if not config.floor_url or not token:
        return NullReporter()
    return FloorReporter(config.floor_url, token, usage_fn, config.model.split("/", 1)[-1],
                         Path(config.runs_dir), config.floor_heartbeat_s, config.floor_timeout_s)
