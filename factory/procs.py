"""Run a command in its own process group, and clean the whole group up afterwards.

Agents and test suites start their own processes (test runners, dev servers, watchers).
`subprocess.run(timeout=...)` only stops the direct child, so those used to linger after a
timeout, holding ports and CPU. Here every process the command started is stopped when the
command finishes or times out.
"""

from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Result:
    returncode: int | None  # None when the command timed out
    stdout: str
    stderr: str
    timed_out: bool


def stop_group(pgid: int, grace_s: float = 2.0) -> None:
    """TERM the process group, then KILL whatever is still there after `grace_s`."""
    for sig, wait in ((signal.SIGTERM, grace_s), (signal.SIGKILL, 0)):
        try:
            os.killpg(pgid, sig)
        except (ProcessLookupError, PermissionError):
            return
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            try:
                os.killpg(pgid, 0)
            except (ProcessLookupError, PermissionError):
                return
            time.sleep(0.05)


def _pump(stream, sink: list[str], name: str, on_line) -> None:
    """Collect a stream, handing each complete line to `on_line(name, line)` as it arrives."""
    try:
        for line in iter(stream.readline, ""):
            sink.append(line)
            if on_line:
                try:
                    on_line(name, line)
                except Exception:  # noqa: BLE001 - a logging problem must never stop the command
                    on_line = None
    except (OSError, ValueError):
        pass


def run(args, *, cwd, timeout: float, env: dict | None = None, shell: bool = False,
        on_line=None) -> Result:
    """Wait for the command itself, not for its output pipes: a background process it
    started (a dev server, a watcher) can hold the pipes open long after it exits."""
    # Tell the child where it really is. Popen(cwd=...) moves the process, but PWD is inherited
    # from the factory's own shell, and tools like opencode read PWD to tell the model its
    # working directory, so agents believed they were in the factory repo, not their workspace.
    env = {**(os.environ if env is None else env), "PWD": str(Path(cwd).absolute())}
    proc = subprocess.Popen(
        args, cwd=cwd, env=env, shell=shell, text=True, start_new_session=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    out: list[str] = []
    err: list[str] = []
    readers = [threading.Thread(target=_pump, args=(proc.stdout, out, "stdout", on_line),
                                daemon=True),
               threading.Thread(target=_pump, args=(proc.stderr, err, "stderr", on_line),
                                daemon=True)]
    for t in readers:
        t.start()
    timed_out = False
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
    finally:
        # Stop the command (on timeout) and anything it left running in the background.
        stop_group(proc.pid, grace_s=2.0 if timed_out else 1.0)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
    for t in readers:
        t.join(timeout=5)
    return Result(None if timed_out else proc.returncode, "".join(out), "".join(err), timed_out)
