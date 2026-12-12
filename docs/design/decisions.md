> Snapshot of the planning-session context (CLAUDE.md from the handoff folder, 2026-12-11).
> Decisions still stand; the "Next steps" are superseded by the built factory and docs/RUNBOOK.md.

# Autonomous software factory: project context

This file carries the decisions from an earlier Claude session so work can continue on another machine or account. Read it fully before doing anything. The full designs are in `docs/`.

## Goal

Build an **autonomous software factory**. A user gives a project (zip or repo link, or nothing for a new project) and a request: bugfix, refactor, full feature, new project or POC. The factory delivers end to end with no human steps, including testing and verification. Any tech stack.

## Decisions made by the user

| Topic | Decision |
| --- | --- |
| Orchestrator | **Gas City** (github.com/gastownhall/gascity), not Gas Town. Gas Town says it "is being succeeded by Gas City". clawk is out of scope; do not mention it. |
| Agent runtime | **opencode** (built-in Gas City harness) |
| Models | Configurable: local (Qwen via Ollama), Claude, Gemini, anything. **One setup per run: fully local or fully hosted, never mixed.** |
| Hardware | Mac mini, M2-generation, 32 GB RAM, macOS. Everything runs natively (no WSL). |
| Input / output | Zip in, zip out; a repo link gets a pushed branch when credentials are given |
| Request size | Complete feature, bugfix or POC |
| Flow | Analyze the code first (stack profile), then plan |
| No tests | Detect the stack and set up a test framework |
| Network | Internet access available |
| Gates | All required: build, existing tests, new tests (must fail before / pass after), lint+typecheck, app launch, Playwright UI flows, independent review |
| Retries | 5 attempts per task, configurable |
| Delivery | Branch + final report, plus a report after each stage |
| Intake | The only interactive step. After the request is given, ask once for restrictions, budgets, credentials/auth, model setup |
| Specialists | Planner/architect, backend dev, frontend dev, QA, DevOps, reviewer; verifier = scripts, not a model |
| Deployment | Docker. Staging automatic; **production waits for approval from the person who started the run** (only approver). Approval bound to commit SHA + image digests, expires, agents never hold prod credentials, prod deploy is a fixed script with auto rollback. |

## Why Gas City (conclusion of research, docs-only, nothing run yet)

- Zero hardcoded roles: our agents are a **pack** (`pack.toml`, `agents/<name>/agent.toml` + `prompt.template.md`).
- Pipeline = **formulas** (TOML). v2 formulas (`[requires] formula_compiler=">=2.0.0"`) support:
  - `[steps.check] max_attempts = 5` with `[steps.check.check] mode="exec" path="scripts/gates.sh" timeout="20m"`. Exit 0 pass, 75 infra unreachable (no attempt used), 78 hold, other = retry.
  - `[steps.gate] type="human" id="release-approval"`, released with `gc bd close <id>`; the core pack mails/re-nudges while it is open.
  - `[steps.retry]` for transient failures.
- **Exec orders** run scripts without an agent; triggers: cooldown, cron, condition, event, manual.
- Runs start with `gc sling <target> <formula> --formula --var k=v`.
- Providers: `provider = "opencode"` in agent.toml; custom `[providers.<name>]` (command, args, env, prompt_mode, `base="builtin:opencode"`); `[upstreams.x] base_url/api_key` for hosted APIs.
- Install: `brew install gascity` (gc, bd, dolt, tmux, jq, flock). Latest seen: v1.5.2. **Pin versions**; the bd 1.4 storage migration is one-way.

### Known gaps to work around
1. Gas City never documents Ollama. Path is Gas City → opencode → Ollama (`"model":"ollama/qwen3:8b"`, baseURL must end in `/v1`, `capabilities.tools`, allow-all `permissions`).
2. Not documented whether check-script output reaches the next agent attempt. Workaround: gate script writes `.factory/last-gate-failure.md` in the worktree; dev prompts read it first.
3. Human gate reject and timeout semantics undocumented. Our `factory approve` / `factory reject` CLI owns this.
4. No plain "run script" formula step. Staging/prod deploy = exec orders triggered on bead-closed events, or check scripts.

## Architecture

- Factory repo = a **Gas City pack** plus standalone scripts:
  - `agents/` planner, backend, frontend, qa, devops, reviewer
  - `formulas/` feature, bugfix, refactor, new-project
  - `orders/` staging deploy, prod deploy
  - `scripts/` profiler, gates, docker deploy, reports, intake/approve CLI
- Keep gates, profiler, deploy and reports as plain scripts so they survive a fallback.
- **Fallback** if Gas City fails the spike: a thin orchestrator calling `opencode run` directly; scripts carry over unchanged.

## Next steps

1. **Spike on the Mac mini:**
   - `brew install gascity`; one opencode agent running Qwen via Ollama.
   - A v2 formula whose check script fails twice then passes. Confirm the retry and whether output feeds back.
   - A human gate released with `gc bd close`.
2. ~~Update the design doc to Gas City.~~ Done 2026-12-11. The spike plan is `docs/Spike checklist.md`.
3. Scaffold the factory pack.

Open questions for the user:
- Repo location.
- TypeScript vs Python for factory scripts.
- Approval channel (assumed: prompt where the run started).
- Approval validity window.
- Whether staging and prod share a Docker host.
- Local model size (14B–32B at 4-bit to test).

## Source docs (Claude Docs, owned by the original account)

- Factory design: https://claude.ai/artifact/PdCQP3UGHzcat2b3h3WFxU, copied to `docs/Autonomous software factory design.md`
- Gas Town + opencode + local Qwen: https://claude.ai/artifact/KKuniNrMNxCuqCRarNabkH, copied to `docs/Gas Town with opencode and local Qwen.md`

The two diagrams (pipeline, architecture) show as placeholders in the Markdown copies. The pipeline is: Intake → Analyze stack → Plan + contract → Bootstrap tests → Build (backend + frontend, parallel) → Gates → Review (retry loop back to Build, max 5) → Staging deploy → **Your approval** → Deploy to prod → Smoke checks (auto rollback) → Live.

## Gas City references
- https://github.com/gastownhall/gascity
- https://opencode.ai/docs/providers/ (Ollama setup)
