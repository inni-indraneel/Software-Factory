# Software factory

An autonomous software factory built as a Gas City city. Give it a project and a
request; it plans, implements under script gates, reviews, and reports on a branch.

## Layout

| Path | What |
| --- | --- |
| `agents/` | planner, backend, frontend, qa, devops, reviewer (+ Gas City's mayor) |
| `template-fragments/factory-rules.template.md` | rules every factory agent follows |
| `formulas/factory-build.formula.toml` | the pipeline: plan, bootstrap tests, implement (gates, 5 attempts), review loop, finalize |
| `formulas/factory-review-loop.formula.toml` | review, apply findings, re-review until approved and gates pass |
| `assets/scripts/checks/` | Gas City check wrappers (exit 0 pass, 1 fail, 75 infra) |
| `assets/workflows/` | step instructions given to agents |
| `scripts/factory/` | Python (stdlib): profiler, gates, checks, report, CLI |
| `bin/factory` | the CLI |
| `eval/` | sample repos for testing |
| `runs/` | one workspace per run (not committed) |

## Use

**New here? Start with [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md)** (prerequisites for macOS, Ubuntu and Windows/WSL2, model setup, giving it a task).

After cloning, run `bin/setup` once (fixes machine paths, checks tools). Full setup and run steps: [docs/RUNBOOK.md](docs/RUNBOOK.md). Design: [docs/design/](docs/design/).

```bash
bin/factory profile PATH                         # analyze a project, no model needed
bin/factory run PATH "request" --no-sling        # intake + workspace + profile, no agents
bin/factory gates RUN_ID                         # run the gates by hand
bin/factory run PATH "request"                   # full run through Gas City (needs a model)
bin/factory report RUN_ID
bin/factory status RUN_ID
bin/factory ui                                   # dashboard: http://127.0.0.1:8380
```

## Status

Built: dashboard (`factory ui`), profiler, gates 1-4, review/plan/finalize checks, report, CLI, agents, formulas.
Not yet: model configuration, gates 5-6 (app launch, Playwright), parallel backend/frontend,
Docker staging and approval, VM isolation.
