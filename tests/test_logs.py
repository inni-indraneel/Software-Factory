import json
import os
import time

import pytest
from fastapi.testclient import TestClient

from factory import procs
from factory.agents import OpencodeRunner
from factory.config import Config
from factory.logs import log_name, read_entries, summarize_input
from factory.server import create_app

from .conftest import FakeRunner, implement_ok, plan_ok, review_pass, write_tests

TOKEN = "llm_" + "d4" * 20  # made-up token in the event's format


def jl(*events) -> str:
    return "".join(json.dumps(e) + "\n" for e in events)


TOOL = {"type": "tool_use", "timestamp": 1797062138477, "part": {"type": "tool", "tool": "bash", "state": {
    "status": "completed", "input": {"command": "ls -la"}, "output": "calc.py\n",
    "time": {"start": 1797062138477, "end": 1797062138512}}}}
WRITE = {"type": "tool_use", "part": {"type": "tool", "tool": "write", "state": {
    "status": "completed", "input": {"filePath": "/w/app.js", "content": "x" * 5000},
    "output": "Wrote file successfully."}}}
TEXT = {"type": "text", "part": {"type": "text", "text": "Let me look at the code."}}
STEP = {"type": "step_finish", "part": {"type": "step-finish", "reason": "tool-calls",
                                        "tokens": {"input": 17000, "output": 40, "reasoning": 2}}}
ERROR = {"type": "error", "error": {"name": "APIError", "data": {"message": "rate limited"}}}


def test_entries_are_readable_and_hide_file_contents(tmp_path):
    log = tmp_path / "01-planner.jsonl"
    log.write_text(jl(TOOL, WRITE, TEXT, STEP, ERROR, {"type": "stderr", "text": "warn: x"},
                      {"type": "step_start", "part": {}}))
    out = read_entries(log)
    kinds = [e["kind"] for e in out["entries"]]
    assert kinds == ["tool", "tool", "text", "step", "error", "stderr"]  # step_start skipped
    bash, write, text, step, error, stderr = out["entries"]
    assert bash["summary"] == "ls -la" and bash["output"] == "calc.py\n" and bash["ms"] == 35
    assert write["summary"] == "/w/app.js (5000 characters)" and write["output"] == ""
    assert "xxxx" not in json.dumps(write)  # the file's contents never leave the server
    assert text["text"] == "Let me look at the code."
    assert (step["tokens_in"], step["tokens_out"]) == (17000, 42)
    assert error["text"] == "rate limited" and stderr["text"] == "warn: x"
    assert out["next"] == 7


def test_incremental_reads_and_partial_lines(tmp_path):
    log = tmp_path / "02-tester.jsonl"
    log.write_text(jl(TOOL))
    first = read_entries(log)
    assert len(first["entries"]) == 1 and first["next"] == 1

    with log.open("a") as fh:  # the agent is mid-write: no newline yet
        fh.write(json.dumps(TEXT))
    assert read_entries(log, after=first["next"])["entries"] == []
    assert read_entries(log, after=first["next"])["next"] == 1  # not consumed, not lost

    with log.open("a") as fh:
        fh.write("\n" + json.dumps(STEP) + "\n")
    more = read_entries(log, after=first["next"])
    assert [e["kind"] for e in more["entries"]] == ["text", "step"] and more["next"] == 3
    assert read_entries(log, after=more["next"])["entries"] == []
    assert read_entries(tmp_path / "missing.jsonl") == {"entries": [], "next": 0, "total_lines": 0}


def test_secrets_and_bad_lines_are_handled(tmp_path):
    log = tmp_path / "03-reviewer.jsonl"
    log.write_text(jl({"type": "text", "part": {"text": f"the key is {TOKEN}"}}) + "not json\n")
    out = read_entries(log, redact=[TOKEN])
    assert TOKEN not in json.dumps(out) and "[REDACTED]" in out["entries"][0]["text"]
    assert out["entries"][1] == {"kind": "raw", "at": None, "text": "not json"}


@pytest.mark.parametrize("tool,data,expected", [
    ("read", {"filePath": "/a/b.py"}, "/a/b.py"),
    ("glob", {"pattern": "**/*.js", "path": "src"}, "**/*.js in src"),
    ("todowrite", {"todos": [{"content": "A"}, {"content": "B"}]}, "2 item(s): A; B"),
    ("edit", {"filePath": "/a.py", "oldString": "secret", "newString": "x"}, "/a.py"),
    ("custom", {"a": 1}, '{"a": 1}'),
])
def test_summarize_input(tool, data, expected):
    assert summarize_input(tool, data) == expected


def test_lines_are_delivered_while_the_process_is_still_running(tmp_path):
    seen: list[tuple[str, float]] = []
    started = time.monotonic()
    script = "echo first; sleep 1.5; echo second; echo oops >&2"
    result = procs.run(script, shell=True, cwd=tmp_path, timeout=20,
                       on_line=lambda stream, line: seen.append((f"{stream}:{line.strip()}",
                                                                 time.monotonic() - started)))
    names = [n for n, _ in seen]
    assert names[0] == "stdout:first" and "stdout:second" in names and "stderr:oops" in names
    assert seen[0][1] < 1.0  # first line arrived long before the command ended
    assert result.returncode == 0 and "first" in result.stdout


def test_a_broken_logger_does_not_stop_the_command(tmp_path):
    def boom(stream, line):
        raise RuntimeError("disk full")

    result = procs.run("echo hi", shell=True, cwd=tmp_path, timeout=10, on_line=boom)
    assert result.returncode == 0 and result.stdout.strip() == "hi"


def test_runner_writes_the_log_live_and_redacts_secrets(tmp_path, config):
    go = tmp_path / "go"
    script = tmp_path / "fake-opencode"
    event = json.dumps({"type": "text", "part": {"type": "text", "text": f"token {TOKEN}"}})
    # The agent prints one event, then waits for the test's signal before finishing, so the
    # test decides when the call ends and never depends on timing.
    script.write_text(f"#!/bin/sh\necho '{event}'\nwhile [ ! -f '{go}' ]; do sleep 0.05; done\n"
                      f"echo '{json.dumps(STEP)}'\necho 'plain line'\necho 'bad' >&2\n")
    script.chmod(0o755)
    cfg = Config(opencode_bin=str(script), runs_dir=config.runs_dir, llm_token=TOKEN,
                 env_file=str(tmp_path / "none.env"))
    log = tmp_path / "logs" / "01-implementer.jsonl"

    import threading
    result_box = []
    t = threading.Thread(target=lambda: result_box.append(
        OpencodeRunner(cfg).run("implementer", "go", tmp_path, log_path=log)))
    t.start()
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and not (log.exists() and log.read_text()):
        time.sleep(0.05)
    assert log.exists() and "REDACTED" in log.read_text()  # visible while still running
    assert t.is_alive()  # the call has not ended: the agent is waiting for the signal
    go.write_text("go")
    t.join(timeout=30)
    assert not t.is_alive()

    text = log.read_text()
    assert TOKEN not in text
    kinds = [json.loads(line)["type"] for line in text.splitlines()]
    assert kinds[:2] == ["text", "step_finish"]  # stdout order is kept
    assert sorted(kinds[2:]) == ["raw", "stderr"]  # stdout and stderr are separate streams
    assert result_box[0].tokens_in == 17000 and result_box[0].ok


def test_each_call_gets_its_own_log_and_the_api_serves_it(config, target_repo):
    runner = FakeRunner(planner=plan_ok, tester=write_tests, implementer=implement_ok,
                        reviewer=review_pass)
    app = create_app(config, runner=runner, start_worker=False)
    client = TestClient(app)
    run_id = client.post("/api/runs", json={"repo": str(target_repo),
                                            "request": "Add a mul(a, b) function"}).json()["id"]
    app.state.worker.drain()

    starts = [e for e in client.get(f"/api/runs/{run_id}").json()["events"]
              if e["type"] == "agent_start"]
    assert [e["log"] for e in starts] == [log_name(i, r) for i, r in
                                          enumerate(["planner", "tester", "implementer", "reviewer"], 1)]
    listing = client.get(f"/api/runs/{run_id}/logs").json()
    assert [f["name"] for f in listing] == [e["log"] for e in starts]

    got = client.get(f"/api/runs/{run_id}/logs/{starts[2]['log']}").json()
    assert [e["kind"] for e in got["entries"]] == ["tool", "text"]
    assert got["entries"][1]["text"] == "implementer working" and got["next"] == 2
    assert client.get(f"/api/runs/{run_id}/logs/{starts[2]['log']}?after=2").json()["entries"] == []


def test_log_api_rejects_bad_names_and_unknown_runs(config, target_repo):
    app = create_app(config, runner=FakeRunner(), start_worker=False)
    client = TestClient(app)
    run_id = client.post("/api/runs", json={"repo": str(target_repo), "request": "Add mul"}).json()["id"]
    for bad in ("..%2F..%2Frun.json", "run.json", "01-planner.txt", "01-Planner.jsonl"):
        assert client.get(f"/api/runs/{run_id}/logs/{bad}").status_code in (400, 404)
    assert client.get(f"/api/runs/{run_id}/logs/01-planner.jsonl").status_code == 404
    assert client.get("/api/runs/RUN-999/logs").status_code == 404
    assert client.get("/api/runs/RUN-999/logs/01-planner.jsonl").status_code == 404


def test_log_api_redacts_every_known_secret(config, target_repo, tmp_path):
    config.llm_token = TOKEN
    app = create_app(config, runner=FakeRunner(), start_worker=False)
    client = TestClient(app)
    run_id = client.post("/api/runs", json={"repo": str(target_repo), "request": "Add mul"}).json()["id"]
    folder = app.state.store.run_dir(run_id) / "logs"
    folder.mkdir()
    (folder / "01-planner.jsonl").write_text(jl({"type": "text", "part": {"text": f"leak {TOKEN}"}}))
    body = client.get(f"/api/runs/{run_id}/logs/01-planner.jsonl").text
    assert TOKEN not in body and "REDACTED" in body


def test_os_is_available_for_process_tests():
    assert os.name == "posix"
