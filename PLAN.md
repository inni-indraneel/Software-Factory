# Buildathon plan: a software factory that ships a feature

Goal: on one Saturday, build a factory (a team of AI agents) that takes a feature request on a real open-source codebase, plans it, codes it, tests it and checks it against Coditas standards, with no human touching the code once it starts. It reports status at time triggers.

## 1. What the judges score (drives every decision below)

| Weight | Criterion | What it means for us |
|---|---|---|
| 1 | Feature shipped, tests passing | The factory must reliably land a working feature. This beats everything else. |
| 2 | Coditas standards and full build process | Encode the process as gates (plan, implement, test, review), not as prose. |
| 3 | Autonomy | Zero human steps after kickoff. |
| 4 | Agent organisation | Clear roles with separate prompts and hand-offs. |
| 5 | Evals | Automated checks that decide pass or fail for each stage. |
| 6 | Codebase understanding | A repo map and context pack the planner reads first. |
| 7 | Cost and time | Token meter and run recorder (provided by the event). |
| 8 | Interface | A dashboard or CLI that shows runs, agents and status. |

Tie-break: the factory whose feature actually works.

## 2. Harness choice

Options:

- **A. Gas City (`gastownhall/gascity`, MIT).** Our recommended base. It already provides: formulas (workflow graphs), beads (tracked units of work that survive crashes), orders (scheduled or event-triggered runs, which fit the time triggers), packs (reusable agent and formula bundles), tmux runtime, convergence loops (bounded refine-and-gate cycles), and a dashboard on `127.0.0.1:8372`.
- **B. Our own v0.1 from git history.** Commit `47a6bb0` and `6922a5e` hold an orchestrator, agents, gates, a recorder and a web board. It is a useful reference, but we would rebuild the plumbing Gas City already has.

~~Decision: use Gas City as the harness, and build our factory as a Pack.~~

**Decision (2026-12-12): build our own orchestrator** (`factory/`) that calls `opencode run` directly, one agent at a time. The Gas City spike (section 8.1) cost too much setup and debugging for a one-day event. opencode itself is the open-source harness. See `README.md` for how it runs.

Constraint to verify on day one: the event supplies "the same free, open models". Gas City documents `claude`, `codex` and `gemini` providers. We must confirm it can run against an open model. Per the existing memory note, the permitted route is **Codex CLI on local Ollama**, and Claude Code is excluded. So the spike must prove Codex-on-Ollama works as a Gas City provider before anything else.

## 3. Agent organisation

Roles, each a separate agent with its own prompt and tool limits:

1. **Intake / Planner**: reads the feature request and the repo map, writes a plan (files to touch, tests to add, acceptance criteria) into a bead.
2. **Implementer**: edits code in a branch per task. Works from the plan bead only.
3. **Tester**: writes or runs tests for the acceptance criteria. Owns the pass or fail decision on tests.
4. **Standards reviewer**: checks the diff against `standards.md` (Coditas rules: naming, tests required, no secrets, lint clean, commit format). Can send work back.
5. **Coordinator**: sequences the formula, enforces gates, retries within a budget, and writes the final run report.

Hand-offs are beads, not chat. Each stage writes its output and a verdict; the next stage only starts on a `pass`.

## 4. Pipeline (the formula)

```
request -> [plan] -> [implement] -> [test] --fail--> back to implement (max N)
                                      |pass
                                 [standards review] --fail--> back to implement (max N)
                                      |pass
                                 [open PR / merge to branch] -> [report]
```

- Base it on Gas City's `build-basic` formula (plan, review, implement in parallel, review code, open PR), then add the test gate and the standards gate.
- Retry loops use Gas City's convergence feature with a fixed cap, so the factory never spins forever.
- If the cap is hit, the factory reports `failed` with the reason. It never asks a human.

## 5. Evals (how the factory checks its own work)

Each gate is a script, not an opinion:

- **Tests gate**: the repo's own test command must exit 0, and the new acceptance tests must exist and run.
- **Standards gate**: lint and format clean, no new files outside the plan's scope, no secrets pattern match, required tests present.
- **Scope gate**: diff touches only files named in the plan.
- **Plan gate**: plan lists acceptance criteria and each one maps to a test.

## 6. Cost, time and run recording

- Wrap every provider call so each stage logs tokens in, tokens out, model, duration and verdict to a JSONL run log.
- Gas City already emits events as JSONL (`gc events` schema). Extend it, don't replace it.
- Show totals per run and per stage on the dashboard, and write a `run-report.md` at the end.

## 7. Interface

- Use Gas City's dashboard for runs, agents and beads.
- Add one panel: cost, time per stage, gate results, and the final PR or diff link.
- Scheduled status: an Order fires at the event's time triggers and posts the current status to the dashboard and the run log.

## 8. Pre-event work (before Saturday)

1. **Spike (first)**: install Gas City (`brew install gascity`), run the quickstart on a toy repo with Codex on Ollama. Pass criterion: a `mol-do-work` run closes a bead with a real commit. If this fails, switch to the file beads store and/or our own v0.1 orchestrator, and re-plan.
2. Write `standards.md` from the Coditas skills pack (brand and engineering rules). Get the pack from the organiser.
3. Write the five role prompts and the formula as a Pack, test each on the toy repo.
4. Write the gate scripts and run them on a known-good and a known-bad diff.
5. Prepare three rehearsal feature requests against a small public repo with a test suite, so you can test the full loop end to end.
6. Set up Dolt and `bd` (Gas City's bead store needs `dolt >= 2.6.0`, `bd >= 1.4.0 <1.5.0`, `flock`). Check the install time now, not on the day.
7. Pick the free open model to use on the day and confirm its speed on your laptop.

### 8.1 Spike result (2026-12-11)

- **Works:** Codex CLI 0.177.1 drives Ollama 0.40.21 through the `/v1` Responses API (`wire_api = "responses"`, `env_key = "OPENAI_API_KEY"` with a dummy local value). `gpt-oss:20b` answers but does not call tools. `qwen3.5:9b` creates, chmods and runs a script through Codex's tool calls. Use `qwen3.5:9b` for the agents.
- **Gotchas found:**
  - The user's global `~/.codex/config.toml` pulls in many plugins, which made requests about 81k tokens against Ollama's 8k default context. Use an isolated `CODEX_HOME` for the factory.
  - The `ollama` provider ID is reserved in Codex. Name the custom provider something else.
  - Gas City's built-in `builtin:codex` hard-codes `--model gpt-5.5`, so it conflicts with any `-m` override. Define `[providers.codex]` with `command` and `args` directly, without `base`.
  - `gc stop` unregisters the rig. Re-run `gc rig add` after restarting the city.
- **Gas City launch still broken (2026-12-11, later):** Gas City adds `--dangerously-bypass-approvals-and-sandbox` and `--model gpt-5.5 -c model_reasoning_effort=xhigh` to the codex command itself, whatever `args` says. Removing the bypass flag from our `args` changed nothing. The duplicate `--model` makes codex exit with status 2, so the worker session never starts. Tasks sit in progress with 0 agents running. Options: find a Gas City setting that removes the injected flags, or drive codex directly from our own orchestrator (`codex exec`, verified above).
- **Switched to opencode (2026-12-11, per user):** `~/.opencode/bin/opencode` v1.19.5 runs `qwen3.5:9b` through the Ollama OpenAI-compatible endpoint (`@ai-sdk/openai-compatible`, `baseURL http://127.0.0.1:11434/v1`) and wrote and ran `hello.sh` with `opencode run -m ollama/qwen3.5:9b`. Gas City's builtin `opencode` launches `opencode acp` from PATH, which resolves to the Homebrew v2 binary (2.5.1). That binary hung with no output on the same prompt, so the provider pins `command` to the v1 path.
- **Gas City + opencode status:** the mayor and bd.dog agents run. A rig worker starts (`opencode acp`, work_dir in the rig), loads its config, and then produces no output and no commit after about 10 minutes. Likely cause: Gas City delivers work over ACP, and the session never receives the prompt or never acts on it. Not confirmed.
- **Root cause of the stall and the fix (2026-12-11):** driving `opencode acp` by hand over JSON-RPC (`initialize`, `session/new`, `session/prompt`) works end to end: it wrote `hello.sh`, ran `chmod +x` and committed, with no permission prompts. Gas City's default (tmux) session runtime starts `opencode acp` in a pane that nobody prompts, and its nudges are queued with "live delivery is unsupported for opencode", so no turn ever starts. Fix: put `[session] provider = "acp"` in `city.toml` and `supports_acp = true` on the provider. Gas City then speaks ACP as the client and sends the prompts. After switching, close stale tmux-era sessions (`gc session close <id>`), otherwise the reconciler tries to resume them and fails with `database is locked`.
- **One agent at a time (user request, local Ollama):** in `city.toml`, patch the rig worker with `[[patches.agent]] dir = "toy-rig" name = "opencode" session = "acp" max_active_sessions = 1`, and set `max_active_sessions = 0` on the `dog` and city-level `opencode` agents. Remove the always-on `mayor` `[[named_session]]` from `pack.toml`. Without the explicit cap, three rig workers ran at once. `[session] provider = "acp"` for the whole city breaks the shell-based control-dispatcher (handshake timeout) and `hybrid` needs Kubernetes, so ACP is set per agent instead.
- **Gas City bugs hit:** (1) rig dirs under `/private/tmp/...` get `/private` prepended twice when staging worktree files, so the spike now lives under `~/gc-spike`; (2) deleting a rig dir leaves stale entries in the city's `.gc/site.toml` and `.gc/scope-ownership.json`, which block startup with "scope ownership journal path drift" until removed by hand; (3) `gc stop` after a rig dir is deleted fails with a proxy error.
- **Not yet done:** A Gas City run that completes end to end. The last `gc rig add` and `gc start` were blocked by the auto-mode classifier, so the rig is not registered and nothing has run through Gas City yet. The earlier run `hw-7w5` was stuck with no agent session.
- **Spike city:** `/private/tmp/claude-501/s/850653206518/scratchpad/spike-city`. Rig: `.../scratchpad/hello-world`.

## 9. Day of the event

- Hour 0-1: clone the event codebase, build the repo map, run its test suite to get a baseline.
- Hour 1-3: wire the factory to the codebase, dry-run one rehearsal request.
- Hour 3-6: run the real feature request. Watch the dashboard. Fix factory bugs, not the product code.
- Hour 6 onward: second run if time allows, polish the dashboard and the run report.
- Keep the laptop on charge and the model server running.

Rule for the day: the factory writes the code. If you edit product code by hand, it no longer counts as autonomous.

## 10. Risks and open questions

| Risk | Mitigation |
|---|---|
| Gas City can't drive an open model through Codex on Ollama | Spike first (section 8.1). Fallback: our v0.1 orchestrator calling Ollama directly. |
| Install time (Dolt, bd, Go) eats the day | Install before the event. Use the file bead store if needed. |
| Unknown codebase on the day | Factory must be generic: read the repo's own test command, don't hard-code it. |
| Models too slow for the time limit | Smallest model that passes the rehearsal requests. Cap retries. |
| Factory loops forever | Fixed retry caps at every gate; report `failed` instead. |
| Standards pack not received | Start from a written-down default and swap in the real rules when received. |

## 11. Next steps

1. Confirm with the organisers whether the open models are Ollama-compatible, and get the skills pack.
2. Run the spike in section 8.1 and record the result here.
3. Build the Pack, then the gates, then the dashboard panel.

Sources: Gas City README and docs index (`github.com/gastownhall/gascity`, fetched via web, since `gh` is not authenticated on this machine).
