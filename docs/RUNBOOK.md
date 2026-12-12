# Software factory runbook

How to set up the factory on a machine, run a request through it, watch it, and collect the result.

> **Status (2026-12-11).** Every stage script is built and tested by hand: profiler, gates 1-4,
> review and plan checks, report, CLI and dashboard. The full run through Gas City with a real
> model has **not been run yet**; the first such run is the next milestone. Sections marked
> *(not built yet)* describe parts of the design that do not exist.

## 1. What the factory does

You give it a project and a request. It runs this pipeline with no human steps:

| # | Stage | Done by | Passes when |
| --- | --- | --- | --- |
| 1 | Intake | `factory run` (you answer once) | Workspace, branch and run config exist |
| 2 | Analyze stack | `profiler.py` (script) | Build, test and lint commands are found and proven on the untouched code |
| 3 | Plan | planner agent | `.factory/plan.md` has tasks and acceptance criteria |
| 4 | Bootstrap tests | qa agent, only if the project has no tests | The test command runs and passes |
| 5 | Implement | backend (or frontend) agent | Gates pass: build, existing tests, new tests fail-before/pass-after, lint on changed lines. 5 attempts |
| 6 | Review | reviewer agent, then fixes by the developer | Reviewer approves **and** gates still pass. Up to 5 rounds |
| 7 | Report | `report.py` (script) | `FACTORY_REPORT.md` is committed on the run branch |

Scripts decide whether work passes. Agents only write code and plans.

## 2. One-time setup

After cloning, run `bin/setup` first: it points `city.toml` at the checkout (Gas City needs
absolute paths) and lists any missing tools. Then work through the items below that it flags.

### 2.1 Tools

| Tool | Version | Ubuntu install (no Homebrew) | macOS |
| --- | --- | --- | --- |
| Gas City `gc` | 1.5.2 | release tarball into `~/.local/bin` | `brew install gascity` |
| beads `bd` | 1.4.x (not 1.5) | release tarball into `~/.local/bin` | included |
| Dolt | 2.6.0 or newer | release tarball into `~/.local/bin` | included |
| tmux, jq, lsof | any | `sudo apt install -y tmux jq lsof` | included |
| opencode | 1.19.6 | `npm install -g --prefix ~/.local opencode-ai@1.19.6` | same, or `brew install opencode` |
| Python | 3.10+ with venv | `sudo apt install -y python3.10-venv` | included |
| git, Node | any current | usually present | usually present |

Pin these versions. The bd 1.4 storage migration is one-way, so do not upgrade `bd` casually.

Toolchains for the projects you feed in (Node, Python, Go, Java...) must be on the machine.
The factory installs project dependencies, not languages *(automatic toolchain install: not built yet)*.

### 2.2 Identities

Gas City stores work in Dolt, which needs an author. Use the factory identity, not necessarily your
global git identity:

```bash
dolt config --global --add user.name  "Shrirang"
dolt config --global --add user.email "shrirang.bhavsar@coditas.com"
git config --global beads.role maintainer      # beads setting, not an identity
```

The same identity is used for commits on run branches, set in `factory.json`.

### 2.3 Model login

Factory agents run opencode with the settings in `opencode.factory.jsonc` (Claude Opus 5.5,
unattended permissions). Gas City passes that file to every agent through `OPENCODE_CONFIG` in
`city.toml`; your personal opencode config is not touched.

Log opencode in to Anthropic once (stores the credential under `~/.local/share/opencode/`):

```bash
opencode auth login        # choose Anthropic, then paste an API key from console.anthropic.com
opencode models anthropic  # should list claude-opus-5-5
```

Use an API key: runs are billed per token to that Console account. To change the model for all
roles, edit `"model"` in `opencode.factory.jsonc` (for example `anthropic/claude-sonnet-5-5`, about
half the price). One model setup per run; local and hosted are never mixed.

### 2.4 Start the city

```bash
cd ~/work/software-factory
gc start           # registers a systemd user service; keeps running after logout
gc doctor          # expect: 0 failed
gc lint .          # expect: ok
```

The first minutes after `gc start` show "unknown (partial status)" and timeouts; that is normal.

## 3. Running a request

### 3.1 Dry run first (no model, no cost)

```bash
bin/factory run PATH_OR_ZIP_OR_GIT_URL "the request" --no-sling
```

This does intake, copies the project into `runs/<run_id>/work`, creates branch
`factory/<run_id>`, profiles the stack and prints the profile. Check that the commands are proven.
If install or tests show **baseline failure**, fix the environment (missing toolchain) before a real
run.

### 3.2 Real run

```bash
bin/factory run PATH_OR_ZIP_OR_GIT_URL "the request"
```

Source can be a folder, a `.zip`, a git URL, or `new` for a new project. The request can be text
or `@file.md`.

Intake asks once, then never again:

| Question | Default |
| --- | --- |
| Request type: feature, bugfix, refactor, poc, new-project | guessed from the request |
| Restrictions: files, hosts or repos not to touch | none |
| Attempts per task | 5 |
| Push the branch when done | no |
| Developer for single-lane work: backend or frontend | backend |

Use `--yes` to accept all defaults, `--type bugfix` to set the type. Then the CLI registers the
workspace as a Gas City rig and starts the `factory-build` formula. From here nothing needs you.

## 4. Watching a run

| Want | Command or place |
| --- | --- |
| All runs, stages, tasks, gates, reviews, reports | `bin/factory ui`, then open http://127.0.0.1:8380 |
| One run in the terminal | `bin/factory status <run_id>` |
| List runs | `bin/factory list` |
| Gas City internals: workflow beads, sessions | http://127.0.0.1:8372 |
| Watch an agent work live | `gc session list`, then `gc session peek <id>` (agents run over opencode ACP, not tmux) |
| Stage reports as they are written | `runs/<run_id>/work/.factory/reports/log.md` |
| Token usage and cost | `gc costs` and `opencode stats` |

The dashboard refreshes every 5 seconds from files the scripts record, so it changes when a step
finishes. Live activity inside a step (which file an agent is editing) is shown only in tmux and
the Gas City dashboard for now *(live agent view in the factory dashboard: not built yet)*.

## 5. Results

Everything is on the run branch `factory/<run_id>` in `runs/<run_id>/work`:

- the code and tests, committed by the agents
- `FACTORY_REPORT.md`: outcome, request, plan, every gate attempt, reviews, open issues, diff stat

Outcomes:

| Outcome | Meaning |
| --- | --- |
| complete | Every gate passed and the reviewer approved |
| partial | Attempts or review rounds ran out; the branch is delivered, labelled incomplete |
| halted | Nothing could be gated (no stack found, or no working build/test command) |

To take the result:

```bash
cd runs/<run_id>/work
BASE=$(python3 -c "import json;print(json.load(open('.factory/run.json'))['base_commit'])")
git log --oneline $BASE..HEAD            # what the factory changed
git format-patch $BASE                   # patches, or push the branch to your remote yourself
```

*(Zip output and automatic push: not built yet.)*

## 6. Re-checking by hand

The scripts run without any model, so you can check any run yourself:

```bash
bin/factory profile PATH          # analyze any project
bin/factory gates <run_id>        # run gates 1-4 on the run's current code
bin/factory report <run_id>       # rebuild FACTORY_REPORT.md
```

## 7. Stopping and cleaning up

```bash
gc stop ~/work/software-factory   # stop the city and its agents
gc start                          # start it again
gc supervisor uninstall           # remove the background service entirely
rm -rf runs/<run_id>              # delete a run's workspace (it is not in git)
gc rig remove factory-<run_id>    # unregister its rig, if it was started
```

## 8. Configuration

| File | What it controls |
| --- | --- |
| `factory.json` | Commit identity on run branches, default attempts, default developer |
| `opencode.factory.jsonc` | Model for all agents, agent permissions |
| `city.toml` | Gas City provider (opencode) and the `OPENCODE_CONFIG` hand-off |
| `formulas/factory-build.formula.toml` | Pipeline steps and attempt limits (`max_attempts`) |
| `formulas/factory-review-loop.formula.toml` | Review rounds |
| `agents/<role>/prompt.template.md` | Each role's instructions |
| `template-fragments/factory-rules.template.md` | Rules every factory agent follows |

## 9. Troubleshooting

| Symptom | Cause and fix |
| --- | --- |
| `gc init`/`gc start`: "blocked by Dolt author identity" | Set Dolt `user.name` and `user.email` (section 2.2) |
| `gc doctor`: beads-role failed | `git config --global beads.role maintainer` |
| Profile: install shows baseline failure, "ensurepip is not available" | `sudo apt install -y python3.10-venv` |
| Profile: everything baseline failure | A toolchain is missing on the machine; install it and run the dry run again |
| Gate 3 fails with "No test files were added" | Expected for a change without tests; the agent gets this as feedback |
| Gate 3 fails with "new tests pass on the old code" | The agent's tests do not test the change; it gets this as feedback |
| Run stuck in one stage | `gc session list`; check http://127.0.0.1:8372. Agent sessions may restart a few times while opencode first installs its plugin in a new workspace |
| Free model: "Free usage limit reached" | `gc suspend`, switch the model in `opencode.factory.jsonc`, `gc resume`: the run continues from its open step |
| Removing a run leaves an agent running | `gc session list`, then `gc session close <id>` |
| `gc status` shows "unknown (partial status)" | Normal in the first minutes after start |
| Agent waits for permission | `OPENCODE_CONFIG` not applied: check `gc config show` lists it under `[providers.opencode.env]` |

## 10. Not built yet

Gates 5-6 (app launch, Playwright), parallel backend and frontend with an API contract, Docker
staging, production approval and deploy, automatic toolchain install, VM isolation, time and cost
budgets, network allow-list, repeated-failure detection, zip output and push. See
`docs/` in the handoff folder for the full design.
