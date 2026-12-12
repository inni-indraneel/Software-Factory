# Autonomous software factory design

Dec 11, 2026 · @shrirang · revised for Gas City

## Summary

The factory takes a repository (a zip or a Git link, or nothing for a new project) plus a plain-language request, and returns a feature branch with working code, passing tests, a running staging copy and a verification report, with no human steps in between. The one deliberate pause comes at the end: production deployment waits for approval from the person who started the run. Its core design choice is that **no change is accepted on an agent's word: every change must pass automated gates run against the real project**.

- **Analysis first.** A stack-analysis stage reads the repo and works out how to build, test, lint and run it before any code is planned.
- **Gate-driven loop.** Specialist developers implement, then build, test, lint and a launched-app check (Playwright for web UIs) decide whether the change is done. Failures feed back to the workers.
- **Bounded retries.** Each task gets 5 attempts by default, configurable. After that the factory stops and reports instead of guessing.
- **Model-agnostic.** A run uses one model setup for every role, either fully local (for example Qwen through Ollama) or fully hosted (Claude, Gemini or another provider). The two are never mixed within a run.
- **Visible progress.** Each stage writes an intermediate report, and the run ends with a full report on the branch.

**Gas City** (the successor to Gas Town) supplies the orchestration: the factory's agents are a Gas City *pack*, its pipeline is a set of v2 *formulas* with check scripts and retry budgets, deploys are *exec orders*, and the production approval is a *human gate*. opencode is the agent runtime. Intake, stack analysis, test bootstrap, the gates, deploy and reporting are plain scripts the factory owns, so they carry over unchanged if Gas City has to be replaced by a thin orchestrator.

## Requirements and assumptions

The middle column is what was decided; the right column is how the design treats it. Where an answer was not given, the design states its default.

| Topic | Decision | Design consequence |
| --- | --- | --- |
| Models | One setup per run, either fully local or fully hosted (Claude, Gemini or another provider); no mixing | One model profile per run, applied to every role; no model hardcoded |
| Input | A zip or a repository link; also a brand-new project | Intake unpacks or clones into a sandbox; an empty input starts a scaffold flow |
| Request types | Bugfix, refactor, full feature, new project, proof of concept | Planner classifies the request and picks a formula |
| Size | Complete feature, bugfix or POC | Planner splits large requests into tasks with dependencies |
| Stack handling | Analyze the code first, then plan | Stack analysis is a mandatory first stage |
| No tests present | Detect the stack and set up a test framework | Test bootstrap stage creates the framework and a baseline |
| Network | Machine has internet access | Dependencies and toolchains can be installed during a run |
| Done means | All gates pass | Build, existing tests, new tests, lint and typecheck, app launch check, independent review |
| UI verification | Launch the app, use Playwright | Runtime verification gate for apps with a UI |
| Retries | 5 iterations, configurable | Per-task `max_attempts` in the formula, set from the run config |
| Delivery | Branch with a report; intermediate stage reports | Branch plus a final report, and a report written after each stage |
| Hardware | Mac mini with an M2-generation chip and 32 GB of memory | Local runs are limited to mid-size models and one model request at a time; see the roles section |
| Safety limits | Asked once at intake, after the request is given; defaults are a throwaway clone, no push to the default branch, and a time and cost budget per run | See the safety section |
| Secrets | Collected at the same intake prompt, together with authentication for private hosts | Never written to the branch or the reports |
| Delivery target | A zip input returns a zip; a repository link gets a pushed branch when credentials are given | The output zip holds the changed project and the reports |
| Deployment | Docker; staging automatic, production after approval | Deploy stages run only when intake names a deploy target; otherwise the run ends after review |

Intake is the one interactive step. After the user submits the request, the factory asks once about restrictions (repos or hosts it must never touch, budgets and retry limits), about authentication for private hosts or registries, about the model setup for the run, and about deploy targets (none, staging only, or staging and production, with the Docker host for each). Once those are answered, the run needs no further input.

The person who starts a run is its only approver for production. Intake issues them a one-time **approval token** for the run, so approval cannot come from anyone else on the machine, including an agent.

## Pipeline

Intake → Analyze stack → Plan + contract → Bootstrap tests → Build (backend + frontend, parallel) → Gates → Review (retry loop back to Build, max 5) → Staging deploy → **Your approval** → Deploy to prod → Smoke checks (auto rollback) → Live.

The first four stages prepare: they read the project, plan the work and make sure a test framework exists. Implementation, gates and review then repeat for each task until everything passes or the attempt budget runs out. Only a change that passes every gate reaches staging, and only an approved one reaches production. When intake names no deploy target, the run ends after review and delivers the branch or zip.

## Agent roles and models

Each role is a separate agent with its own instructions, and its model comes from configuration. All roles in a run share one model setup, either fully local or fully hosted.

| Role | Job | Implemented as | Model needs |
| --- | --- | --- | --- |
| Intake | Unpack the zip or clone the repo, ask the intake questions, issue the approval token | `factory` CLI (script) | None |
| Analyst | Find the stack, and the build, test, lint and run commands | Profiler script; a planner call only when the script cannot find a command | Strong reading of unfamiliar code, for the fallback |
| Architect and planner | Classify the request, split it into tasks, choose which specialists the project needs, define the API contract, own integration failures | `agents/planner` | Strongest reasoning |
| Backend developer | APIs, business logic, database and migrations, with unit and API tests | `agents/backend` | Reliable tool calling and code editing |
| Frontend developer | UI and its calls to the API, with component tests; works against the contract and mocks until the backend is ready | `agents/frontend` | Reliable tool calling and code editing |
| QA engineer | Set up a test framework when none exists; write end-to-end Playwright flows across frontend and backend | `agents/qa` | Good at the detected stack |
| DevOps engineer | Dockerfiles, Compose file, environment template, health checks | `agents/devops` | Good knowledge of Docker |
| Reviewer | Check the diff against the request and acceptance criteria, independently of the developers | `agents/reviewer` | Strong reasoning, working from a fresh context rather than the developers' |
| Verifier | Run the gates, the staging deploy and the production deploy script; no judgment, only results | Scripts and exec orders | None |
| Reporter | Write stage reports, the approval request and the final report from recorded results | Script with templates | None |

The backend and frontend developers are the workers referred to elsewhere in this design. Specialists differ in their instructions, tools and the files they own, not in their model. The planner hires only the specialists the project profile calls for: a command-line tool gets no frontend developer, and a static site gets no backend developer.

Two rules keep parallel specialists from colliding. The API contract (an OpenAPI file or shared types) is written and agreed before backend and frontend work starts, and an integration gate then runs both together. Each specialist edits only the files it owns, which avoids merge conflicts between their worktrees.

The run config names one model setup for the whole run: a local endpoint such as Ollama, or a hosted provider such as Claude or Gemini. Mixing the two in one run is not supported, so a run is either fully private or fully hosted. Because the reviewer then shares the worker's model, its independence comes from elsewhere: it gets a fresh context, the original request and the gate results rather than the worker's reasoning, and the verifier never uses a model, so a gate cannot be talked into passing.

In Gas City, each agent sets `provider = "opencode"` in its `agent.toml`. The model for a run is chosen by writing one opencode config for the run (an Ollama model such as `ollama/<model>`, or a hosted provider), or through a custom `[providers.<name>]` entry based on `builtin:opencode`, with `[upstreams.<name>]` holding the base URL and key for hosted APIs.

**Local runs on a 32 GB Mac mini.** A local model shares the machine's memory with macOS, the Linux VM, the containers and the Playwright browser. Rough arithmetic: a 32B dense model at 4-bit is about 20 GB of weights before its context cache, which leaves too little for the rest. The candidates to measure in the spike are a 14B dense coding model and a mixture-of-experts coding model in the 30B-total, 3B-active class, which needs similar memory to a 32B model at 4-bit but generates much faster on M2. Start with one model request at a time (`OLLAMA_NUM_PARALLEL=1`) and about a 32k context. Parallel backend and frontend workers then take turns on the model, which is slower but does not multiply the context memory. Expect slower runs and a lower success rate on large features than with a hosted model. A hosted run has no such limit, but it costs money and sends the project's code to the provider; a local run keeps everything on the Mac.

## Stack analysis and test bootstrap

The analyst writes a **project profile** before anything is planned. Every later stage reads that profile instead of guessing, and the gates execute the commands it records.

The profile holds:

- Languages, frameworks and package managers, found from manifests, lockfiles and file extensions.
- Commands to install dependencies, build, run the tests, lint, typecheck and start the app, taken from manifests, scripts, CI files and the README.
- The existing test setup, or a note that none exists, and how tests are laid out: in separate test files, or inside source files (as Rust unit tests often are).
- Whether the app has a UI or an HTTP surface that can be launched and checked.
- A confidence level for each command, and how it was verified, for example by running it once on the untouched repo.
- The baseline: which tests pass, which fail, which are flaky, and the lint and typecheck findings on the untouched code.

The analyst proves each command by running it on the original code. A command that fails on the untouched repo is recorded as a **baseline failure**, so later gates compare against it instead of blaming the new change. The test suite runs three times at baseline; a test that both passes and fails across those runs is recorded as **flaky** and does not fail a gate on its own.

**When no tests exist.** The QA engineer picks the idiomatic framework for the detected stack, installs it, adds a minimal configuration, and writes a smoke test that proves the setup runs. Tests for the requested change are then written as part of each task. The framework choice and the reason for it go into the stage report.

**New projects.** With no repo, the planner first produces a scaffold task. The analyst's profile is then built from the generated project, and the pipeline continues unchanged.

**Unknown stacks.** If a command cannot be found or proven, the analyst tries alternatives from the stack's conventions and records what it tried. A project profile with no working build or test command stops the run before implementation, with a report explaining why, because the gates would have nothing to check.

## Verification gates

A task is done only when every applicable gate passes. Gates one to six are run by `scripts/gates`, which executes the commands in the project profile and records exit codes and output. Only the last gate involves a model.

| # | Gate | Passes when | Applies to |
| --- | --- | --- | --- |
| 1 | Build | The build command exits cleanly | Compiled or bundled projects |
| 2 | Existing tests | Every test that passed at baseline still passes; flaky tests are rerun up to twice | Always |
| 3 | New tests | Tests written for this task exist, fail without the change, and pass with it | Bugfixes, features, new projects, POCs; not refactors |
| 4 | Lint and typecheck | No errors in the files or lines the change touched | Stacks that have them |
| 5 | App launch | The app starts and answers a health check | Runnable apps and services |
| 6 | UI flows | Playwright runs the task's acceptance flows against the launched app | Apps with a web UI |
| 7 | Review | The reviewer confirms the diff meets the request and acceptance criteria, with no unrelated changes | Always |

When a request needs both a backend and a frontend, an integration gate runs after gate 4: both are started together, and the contract tests and end-to-end flows run against the real backend instead of mocks. A failing integration gate goes to the **planner**, not to either developer. The planner reads the output, decides whether the backend, the frontend or the contract is wrong, and reopens that task with the failure attached. The reopened task's attempt counter increases.

**How gate 3 runs.** The gate script makes a second worktree at the task's base commit and copies in only the new test files. It runs those tests there and expects them to fail, then runs them on the changed code and expects them to pass. The failure on the old code is classified:

- **Assertion failure:** the test ran and caught the missing behavior. Passes the "fail before" half.
- **Build, compile or import error:** common for a new feature whose code does not exist yet. Passes the "fail before" half, but the gate marks it, and the reviewer must confirm the test asserts real behavior and does more than import the new code.
- **Passes on the old code:** gate fails. The test does not test the change.

When the profile says tests live inside source files and cannot be separated, gate 3 cannot run mechanically; it is recorded as *not checkable*, and the reviewer is told to judge the new tests directly.

The worker may not edit or delete existing tests to make a gate pass; any change to an existing test goes to the reviewer with an explicit justification.

For bugfixes, the first task is a failing test that reproduces the bug, and the fix is done only when that test passes. For refactors, the existing tests are the main gate, plus a check that the public behavior and interfaces did not change; gate 3 does not apply. For proofs of concept, the acceptance criteria are written by the planner as a short runnable demo, and gates 5 and 6 verify it.

## Deployment and approval

Apps deploy with Docker, and the person who starts a run is its only approver. Everything up to a running staging copy is automatic; production waits for that person's explicit approval. All deploy stages are skipped when intake names no deploy target.

| Stage | Done by | Passes when |
| --- | --- | --- |
| Containerize | DevOps agent | Every service has a Dockerfile, the app has a Compose file, an environment template without secrets, and health checks |
| Image build | Verifier script | Every image builds from a clean checkout; each image is tagged with the commit SHA and its digest is recorded |
| Staging deploy | Exec order, using the DevOps agent's Compose file | Every container reports healthy |
| Staging checks | Verifier script and Playwright | The health check and the end-to-end flows pass against the staging copy |
| Approval | The person who started the run, through `factory approve` | They approve the exact commit and image digests shown in the report, with the run's approval token |
| Production deploy | Fixed deploy script, run by an exec order | Containers are healthy and smoke checks pass; otherwise the previous images are restored |

**Staging.** Staging is a separate Compose project on the Docker host, with its own network, volumes and ports, so it cannot touch production data. The default staging host is the Docker engine in the Mac mini's Linux VM; a remote Docker host can be named at intake instead. Staging containers share the 32 GB with the model during local runs, so they are stopped once the run ends.

**Where production is.** Production must not be reachable with credentials that live where the agents run. Agents run with allow-all permissions, so anything readable by their OS user (files, environment variables, the Keychain) must be treated as readable by them. One of these three setups is required, chosen at setup time:

1. **Separate host, pull-based (recommended).** Production is another machine. On approval, the factory publishes the approved digests; a small agent-free deployer on the production host pulls them, deploys and rolls back. The Mac mini never holds production credentials.
2. **Separate OS user on the Mac mini.** The deploy script runs as a dedicated macOS user that owns the production credentials, invoked through a narrow `sudo` rule that allows only that script with a run ID. Agents run as a different user, inside the Linux VM.
3. **Same host, same user.** Not supported for production. Acceptable only for demos, and the report says so.

**The approval request** contains the final report, the staging URL, Playwright screenshots, the list of database migrations and data changes, and the rollback plan. The run's formula reaches a human gate (`type = "human"`, id `release-approval`) and pauses with the status *awaiting approval*. The Gas City core pack mails and re-nudges while the gate is open, and the request is also shown where the run was started, as a prompt with the report path.

`factory approve <run>` and `factory reject <run> --reason …` own the decision. Approve checks the approval token, that the branch head still equals the approved commit SHA, and that the registry digests still match; only then does it close the gate bead with `gc bd close`. Gas City's own reject and timeout behavior for human gates is not documented, so the CLI implements both.

Rules for the release step:

- **Approval is bound to an artifact.** It names one commit SHA and the image digests. Any change after approval voids it and needs a new one.
- **Only the starter approves.** The approval token is shown once at intake and stored only as a hash in the run directory, so agents cannot use it.
- **Agents never touch production.** The DevOps agent writes the Docker configuration and works only against staging. The production deploy is a fixed script that runs only after approval, and it is the only holder of production credentials, under one of the setups above.
- **Data changes are flagged.** Rollback restores containers, not data. Migrations are listed in the approval request, and the deploy script backs up the affected volumes or databases before running them.
- **Approval expires.** After a configurable window, 24 hours by default, the run ends as *ready, not deployed*. The branch and the images stay available.
- **Rejection is an outcome.** A rejected run records the reason, removes staging and keeps the branch.
- **Rollback is automatic.** If post-deploy smoke checks fail, the script redeploys the previous image digests and the report says so.

## Failure handling

Each task has an attempt budget, 5 by default, set in the run config. An attempt is one pass of implement, gates and review.

1. A failing gate returns its recorded output to the worker as the next attempt's input: the command, the exit code and the relevant log lines. The gate script writes these to `.factory/last-gate-failure.md` in the worktree, and every developer prompt reads that file first, because whether Gas City passes check-script output to the next attempt is not documented.
2. The retry count increases only when a gate or the reviewer rejects the work, not when the worker or the machine hits a tooling or infrastructure error. The gate script exits 75 for an unreachable dependency (model endpoint, registry, Docker), which Gas City does not count as an attempt.
3. Each failure gets a fingerprint: the gate number, the failing test or command, and the first error line with paths and numbers stripped. When two attempts in a row have the same fingerprint, the factory changes tactics before using another attempt: it asks the planner to re-read the task and either rewrite the approach or split the task.
4. When the budget is spent, the task is marked failed, work depending on it is skipped, and the independent tasks continue.
5. The run ends as **complete**, **partial** (some tasks failed) or **halted** (nothing could proceed). The final report states which, with each failure's last gate output.

A failed or partial run still delivers its branch, labelled as incomplete, so the user can inspect or continue the work. The factory never reports a run as successful unless every task passed every gate.

Budgets beyond retries are also configurable: a time limit per task, a total time limit, and a cost or token limit per run. Reaching any limit ends the run the same way as an exhausted retry budget. Token counts are read from opencode's session records after each agent turn; the spike confirms that those records are available and complete.

## Reporting

Reports are built from recorded facts such as command output, exit codes and diffs, not from an agent's description of what it did. The reporter is a script that only formats them.

**Stage reports** are written as each stage finishes, into a `reports/` folder in the run directory and appended to a running log the user can follow while the run is in progress.

| Stage | Report contains |
| --- | --- |
| Intake | Source, request text, request type, run configuration used |
| Analyze | The project profile, which commands were proven, the baseline and flaky tests |
| Plan | The task list, dependencies and acceptance criteria |
| Bootstrap tests | Framework chosen, why, and the baseline test result |
| Each attempt | Files changed, gate results, reviewer verdict, retry count, failure fingerprint |

**The final report** is committed to the delivered branch and summarizes the run:

- Outcome: complete, partial or halted.
- The original request and how it was interpreted.
- Per-task results, with the gate table for the last attempt and the number of attempts used.
- Test results before and after, and the new tests added, with how each passed gate 3.
- Screenshots or traces from the Playwright runs.
- Open issues: failed tasks, baseline failures, flaky tests, assumptions the agents made, and anything the reviewer flagged.
- Time, model usage and estimated cost per role.

The branch carries the report beside the code so the evidence travels with the change. A pull request description is generated from the same report when a remote and credentials are available.

## Safety and isolation

Fully autonomous agents run commands that nobody reviews first, so isolation is part of the design from the first runnable phase, not an add-on. The limits below are defaults; the factory asks the user once at intake whether to change them or add restrictions, such as repos or hosts it must never touch.

**Machine layout (proposed, pending decision).** opencode must run with allow-all permissions to work unattended, so whatever runs the agents is the security boundary.

| Component | Runs where | Why |
| --- | --- | --- |
| Ollama | Natively on macOS | Containers on macOS cannot use the Mac's GPU, so the model server must stay native |
| Gas City, opencode, project builds and tests | A Linux VM (OrbStack or colima) | A bad command damages the VM, not the Mac; the VM can be reset |
| Docker engine for staging | The same VM | Staging stays inside the boundary |
| Factory CLI, approval, prod deploy | macOS, as described under deployment | Approval and production stay outside the agents' reach |

Agents in the VM reach the model at `http://host.docker.internal:11434/v1` (or the VM's equivalent host address). This replaces the earlier "everything runs natively" decision for the agents only; it needs the user's confirmation and is tested in the spike. If the VM proves unworkable, the fallback is a dedicated macOS user for the agents with no access to the main user's files, which is a weaker boundary.

- **Throwaway workspace.** Every run works on a fresh clone or unpacked copy inside the VM. The user's original repo or zip is never modified.
- **No pushes to the default branch.** The factory writes only to its own feature branch. Pushing to a remote needs credentials the user supplied, and merging stays with the user.
- **Network allow-list.** The machine has internet access, but a run only needs package registries, the Git host and the model endpoints. The VM's outbound traffic is limited to those by default.
- **Secrets.** Credentials, including authentication for private hosts, are collected at the intake prompt, passed to the run as environment variables, kept out of prompts where possible, and scrubbed from logs and reports. They are never written to the branch. Any secret given to the run must be assumed readable by the agents; only production credentials are kept out, as described under deployment.
- **Budgets.** Time and cost limits per task and per run, as described under failure handling.
- **Test integrity.** Workers cannot weaken tests to pass a gate, as described under verification.

## Mapping to Gas City and opencode

The table below maps each factory need to Gas City's documented features, or marks it as factory work. Nothing has been run; the Gas City docs were read only. Rows marked *spike* are tested first.

| Factory need | Gas City feature | Status |
| --- | --- | --- |
| Specialist roles | A pack: `pack.toml`, `agents/<name>/agent.toml` and `prompt.template.md`; Gas City has no hardcoded roles | Documented |
| opencode as runtime | `provider = "opencode"` (built-in harness); custom `[providers.<name>]` with `base = "builtin:opencode"` | Documented |
| One model setup per run | One opencode config per run; `[upstreams.<name>]` for hosted APIs | Documented for hosted; Ollama path undocumented, *spike* |
| Order of stages | v2 formulas (`[requires] formula_compiler = ">=2.0.0"`), one per request type | Documented |
| Gates with a retry budget | `[steps.<x>.check] mode = "exec"` with `max_attempts`; exit 0 pass, 75 infra (no attempt used), 78 hold, other retry | Documented, *spike* |
| Gate output fed to the next attempt | Not documented | Workaround: `.factory/last-gate-failure.md`, *spike* |
| Review rejection loops back to build | Not documented whether a formula can loop back across steps | *Spike*; see below |
| Transient failures | `[steps.<x>.retry]` | Documented |
| Production approval | `[steps.<x>] type = "human"`, released with `gc bd close <id>`; core pack mails and re-nudges | Documented; reject and timeout are not, so `factory approve` and `factory reject` own them |
| Staging and production deploy | Exec orders triggered on bead-closed events (no plain "run script" formula step) | Documented, *spike* |
| Start a run | `gc sling <target> <formula> --formula --var k=v` | Documented |
| Persist work across restarts | Beads ledger (`bd`, stored in Dolt) | Documented; pin versions, the bd 1.4 storage migration is one-way |
| Token and cost accounting | Not in Gas City; read from opencode session records | *Spike* |
| Intake, profiler, gates, reports, deploy, approval CLI | None | Factory scripts |
| VM isolation and network allow-list | None | Factory setup |

**Review inside the retry loop.** The reviewer is a model, but a check step runs a script. Two options, to be settled in the spike:

1. **Review as its own step, looping back.** Preferred, because the verifier stays model-free. Needs formulas to send a reviewer rejection back to the build step and count it against the same budget.
2. **Review called from the check script.** The script runs all script gates first and, only if they pass, starts the reviewer agent and reads its verdict from a file. This works with documented features, but the check step then contains a model call. To keep the rule meaningful, the script treats the reviewer as one more gate whose output is a recorded verdict, and it never lets the reviewer override a failed script gate.

If neither works, the formula runs the loop as repeated steps generated by the planner, or the fallback orchestrator owns it.

**Fallback.** If Gas City fails the spike, a thin orchestrator calls `opencode run` for each agent turn and runs the same scripts. The pack's prompt templates become plain prompt files. Nothing in the scripts depends on Gas City.

## Phased build plan

Each phase ends with something runnable, and each later phase builds on a proven earlier one. The order puts the riskiest unknowns first. A **fixed evaluation set** (requests across several repos and stacks, including one with no tests) is assembled in phase 2 and rerun at the end of every later phase.

1. **Spike.** Follow `docs/Spike checklist.md`: the VM layout, Gas City and opencode against local models of several sizes, the v2 retry check, gate-output feedback, review loop-back, the human gate, exec orders and token accounting. Decide Gas City or fallback.
2. **Gates and profile, without agents.** Build the profiler and the gate runner as plain scripts, including baseline and flaky detection and gate 3's two-worktree run. Test them on the evaluation set. These are the parts that decide correctness, so they come before the agents that depend on them.
3. **Single-task loop.** Wire one developer agent to the gates with the retry loop, failure feedback and fingerprinting, using the review option the spike chose. Run a small bugfix end to end and read the reports.
4. **Planner and specialists.** Add the planner, the API contract, the backend and frontend developers, parallel work, the integration gate with planner ownership, and the reviewer. Run a feature that needs both a backend and a frontend.
5. **Runtime verification.** Add the app launch gate, the QA engineer and Playwright flows. Test on a web app, and on a service with no UI.
6. **New projects and unknown stacks.** Add the scaffold flow and the test bootstrap for repos without tests. Try less common stacks to see where analysis breaks.
7. **Docker staging and approval.** Add the DevOps engineer, image builds, the staging Compose project, staging end-to-end checks, the approval token and CLI, the chosen production setup, the deploy script and automatic rollback. Test a rejection, an expired approval, a commit changed after approval and a failed smoke check as well as a success.
8. **Budgets and network.** Enforce time and cost limits and the VM's network allow-list.
9. **Hardening.** Run the evaluation set across local and hosted setups, record the success rate, and fix the most common failure causes.

Success for the factory is measured on the evaluation set: the share of requests that end complete with every gate passing, and the share where a human, reading the final report, would accept the branch.

## Open questions and risks

**Questions still open**

- Is the Linux VM layout acceptable, given the earlier "everything native" decision? The spike tests it.
- Which production setup: a separate host with pull-based deploys (recommended), or a separate OS user on the Mac mini?
- Which local model sizes and quantizations give acceptable results on a 32 GB Mac mini? The spike measures this.
- TypeScript or Python for factory scripts? Python is suggested: the scripts mostly run commands and parse output, and Playwright has Python bindings.
- Is 24 hours the right default approval window?
- Where should the factory repo live?

**Main risks**

| Risk | Why it matters | Mitigation in this design |
| --- | --- | --- |
| Agents declare success falsely | Models often claim work is done | Gates are scripts; reports come from recorded output |
| Tests that prove nothing | An agent can write tests that always pass | Gate 3 runs new tests on the old code; compile-only failures go to the reviewer |
| Agents damage the host or read secrets | They run with allow-all permissions | Agents run in a Linux VM; production credentials never live where agents run |
| Weak local models stall the loop | Planning and review need strong reasoning | Measure model sizes in the spike; keep local runs to smaller requests |
| Memory pressure on 32 GB | Model, context, VM, containers and browser share memory | One model request at a time, modest context, staging stopped after each run |
| Unfamiliar stacks defeat analysis | No universal way to find the right commands | Prove commands on baseline; halt with a clear report when none work |
| Flaky tests and slow builds | Retries burn budget on noise | Flaky detection at baseline, reruns, time budgets |
| Gas City gaps for unattended pipelines | Review loop-back, gate feedback and human-gate reject are undocumented | Settle in the spike; workarounds above; fallback orchestrator |
| Gas City and Beads upgrades break runs | Young project; the bd 1.4 migration is one-way | Pin versions of gc, bd and dolt |
| Cost grows without limit | Retry loops with paid models add up | Per-task and per-run budgets from opencode token counts, with cost in every report |
| Scope too large for one run | A full feature from scratch may not converge | Planner splits work; partial results are still delivered and labelled |

Nothing in this design has been run. It is a proposal built from documentation, and the spike exists to test its weakest assumptions.
