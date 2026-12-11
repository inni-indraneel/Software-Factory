# Decisions log

Each entry: what was decided, why, and what would change it.

## Build
- **No agent framework.** Plain Python orchestrator and clients. Reason: the stage order must be deterministic and owned by the factory. Changing this would mean adopting a framework's control flow.
- **JSON-in-text tool protocol instead of native function calling.** Reason: open models differ in tool-calling support, and this works with any instruction-following model. Cost: the factory parses JSON itself, so bad JSON is retried with a correction message.
- **One client for every role.** Uses `/v1/chat/completions` from an OpenAI-compatible server. No vendor is hardcoded. Reason: the same code runs on Ollama today and on whatever the organisers provide.
- **Reviewer is single-shot with no tools.** Reason: it reads a diff and returns a verdict. Giving it tools would add cost and failure modes without improving the verdict.
- **Per-run git worktree on a `factory/<run_id>` branch.** Reason: isolates each run, keeps main untouched, and leaves a reviewable branch. Merge is a manual step.
- **Commits exclude caches** (`__pycache__`, `.pytest_cache`, `.ruff_cache`, `node_modules`, `*.pyc`). Reason: otherwise the factory commits build noise.
- **Lint and test failures on the merge gate go back to the implementer**, bounded by `retries.fix_loop`. Reason: the spec says a failed gate becomes a new task within the retry limit.
- **Questions reuse the stage.** A paused stage re-runs with the answer in context. Reason: simpler than resuming mid-prompt, and the answer is always visible to the agent.
- **`pytest tests`, not bare `pytest`.** Reason: a root pytest run would collect target workspaces under `runs/`. The project has no pytest ini section, so pytest does not treat the project as rootdir for workspaces.
- **`ruff` added to dev dependencies.** Reason: lint is a required gate, and a missing linter should fail the gate loudly, not skip it silently.

- **Human approval gate before the report.** A run waits at `approval` until a person approves it. Reason: the spec requires a human to decide before a change is taken, and gates alone cannot judge intent. The gate never auto-decides: the question limit and timeouts skip it, and the recommended answer is `reject`. Revisit if unattended runs are needed; then add an explicit opt-in config flag rather than loosening the gate.
- **Board is built from run state, not stored separately.** Reason: one source of truth, no sync bugs. Cost: fix rounds from the gate and review loops are not shown as separate cards.

## Verified
- 29 unit and orchestrator tests pass (`pytest tests`).
- Dry run completes end to end on a sample repo. Branch created, gates recorded, report written.
- A failing lint gate loops through three fix attempts, then fails with the reason. The stub implementer cannot fix code, so this is expected.
- The dashboard API and frontend serve (checked with the test client and a live `factory serve`).
- The model client reaches a real model: `qwen3.5:9b` on local Ollama answered a ping in about 8.7 seconds.
- **Full loop on a real model completed** (`qwen3.5:9b`, sample repo, feature "add subtract"). Run `20261211-154113-b66cf2`: 8 tasks, all completed, 0 questions, about 26 minutes, 93 model calls, 0 cost. Lint failed three times and passed on the third fix attempt. The first review was unparseable and the second approved. The branch was tested independently: 2 tests pass and lint is clean.
- **Planner over-split the change** into 8 tasks, most of them verify-only. Prompt now asks for the fewest tasks (usually 1 to 3). Not yet re-run against a real model.
- **Reviewer retries once on an invalid reply**, and `<think>` blocks are stripped before JSON extraction. Covered by a unit test. Not yet re-run against a real model.

## Open risks
- **Default models are not installed here.** `qwen2.5-coder:14b` and `qwen2.5-coder:7b` are the config defaults. Only `qwen3.5:9b` is present locally, so set the env vars or run `ollama pull`.
- **Thinking models are slow and token-heavy.** `qwen3.5:9b` spent about 120 completion tokens on a one-word reply. Budget time for that on a real run.
- **Small open models will fail some runs.** The retry limits stop a run cleanly, and the report explains why. Expect to pick a small, well-specified feature on the day.
- **Standards checklist is a placeholder.** Replace `factory/standards.md` with the real Coditas standards before the event.
- **Pricing is 0 for local models.** Set `price_per_1k` if the organisers charge for hosted models; the meter then reports a real estimate.
- **Dashboard refresh is polling (3 s), not streaming.** Simple and reliable. Replace with SSE if live updates matter.
- **Stop kills tracked processes only.** Processes started by the target's own tools outside `run_command` are not tracked.
- **No native timeouts on model calls beyond `timeout_seconds`.** A hung endpoint fails after that limit and is retried twice.

## Not built yet
- Auto-merge. Deliberately out of scope: merging is a human step.
- Multi-run concurrency. The orchestrator can run several threads, but nothing has been tested under load.
- Sandbox beyond path checks and allowlists. No container isolation.
