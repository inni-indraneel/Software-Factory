# Design

## Goal
Take one feature request for a git repository and deliver a branch that passes tests, lint and review. No human help during a run, except when the factory stops to ask a question. Run only on open-weight models through an OpenAI-compatible HTTP API. Do not depend on any agent CLI or harness at runtime.

## Components

| Component | Responsibility |
|---|---|
| Orchestrator | Runs stages in fixed order. Saves state after each step. Handles retries, questions, stop and resume. |
| Agents | Planner, implementer, tester, reviewer. Each is a prompt, a tool set and an output shape. |
| LLM client | One client for any `/v1/chat/completions` endpoint. Logs tokens, latency and cost per call. |
| Tools | `read_file`, `write_file`, `list_dir`, `run_command`, `git_diff`, `git_commit`. Confined to the run worktree. |
| Gates | Command gates (exit code 0). Skipped gates are recorded with a reason. |
| Questions | Records, pending state, answers, limits and timeouts. |
| Recorder | Append-only `events.jsonl` plus artifacts (`spec.md`, `tasks.json`, `report.md`). |
| Dashboard | FastAPI JSON API and a single-page frontend that polls every 3 seconds. |

## Stages

```
intake -> spec -> plan -> implement -> test -> review -> merge_gate -> approval -> report
```

| Stage | Input | Output | Failure path |
|---|---|---|---|
| intake | repo path, test command | worktree on `factory/<run_id>` | not a git repo: fail. no test command: ask. |
| spec | request, answers | spec markdown | planner asks: question. |
| plan | spec | ordered tasks (max 8) | planner asks: question. |
| implement | tasks | one commit per task | task retries up to `retries.implement`, then fail. |
| test | spec | tests added, test gate passes | failing tests go to the implementer, up to `retries.fix_loop`. |
| review | diff, spec, checklist | approve, or reasons sent back | revise goes to the implementer, up to `retries.fix_loop`. |
| merge_gate | worktree | tests and lint pass, review approved | failing gate goes to the implementer, up to `retries.fix_loop`. |
| approval | run state | human decision | waits for a person. `approve` continues; anything else fails the run. Never auto-decided by the question limit or timeout. |
| report | run state | `report.md` | none. |

## Run state
A single JSON file, `runs/<run_id>/state.json`, rewritten atomically after every step. Fields include `status`, `stage_index`, `tasks`, `completed_tasks`, `gates`, `reviews`, `questions`, `answers`, `assumptions`, `auto_decided`, `overrides`, `metrics` and `failure_reason`.

Statuses: `queued`, `running`, `waiting_for_human`, `completed`, `failed`, `stopped`.

Resume re-enters the saved stage. Completed tasks are skipped. A stage that paused for a question runs again from its start, with the answer in its context.

## Question record

```json
{
  "id": "<run_id>-q1",
  "stage": "spec",
  "key": "",
  "question": "one sentence",
  "why": "what changes depending on the answer",
  "options": ["A", "B"],
  "recommended": "A",
  "status": "pending | answered | auto_decided",
  "answer": null,
  "decided_by": "human | timeout | limit"
}
```

`key` links an answer to a state override. The `test_command` key is the example: the answer replaces the configured test command.

Limits:
- `human.timeout_minutes` (0 = wait forever). On expiry the recommended option is applied.
- `human.max_questions_per_run`. Beyond it the factory decides, records an assumption and continues.
- A stage can re-ask at most 10 times in one run, then fails.

## Agent protocol
Agents exchange JSON with the model. The model replies with `{"actions": [...], "done": bool, "summary": str}` or `{"question": {...}}`. The factory runs the actions and returns results as text. This works with any instruction-following model, so it does not rely on native function calling.

## Sandbox
- Every run has its own git worktree under `runs/<run_id>/workspace`.
- Paths are resolved and must stay inside the worktree. Absolute paths, `..` escapes, symlink escapes and `.git` are rejected.
- Commands run without a shell, only if they match `tools.allowed_commands`, with a timeout.
- Commits use a factory identity and never push. Merging is left to the human.

## Models and roles
- `coder` serves planner, implementer and tester.
- `reviewer` serves the reviewer. Configure a different model when you can.
- The router creates stub clients in dry-run mode, so the whole flow can run with no model server.

## Dashboard
Panels: Overview, Runs (with run detail), Board (tasks as cards in To do / In progress / Needs you / Done / Failed, each assigned to the agent doing the work), Questions, Agents, Workers (worktrees and processes, with stop), Models (endpoint test), Config (editable, saved to `config.yaml`), Logs.
