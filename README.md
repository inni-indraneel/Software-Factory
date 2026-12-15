# Software Factory

A team of AI agents that takes a feature request on a git repository, then plans it, writes tests, builds it, checks it and commits it to a branch, with no human in the loop. Built for the AIFwd Buildathon.

Agents run through [opencode](https://opencode.ai) (`opencode run`). The model is picked on the board's Model toggle: local Ollama, OpenCode free, OpenRouter or TherixAI (see [Models and opencode setup](#models-and-opencode-setup)). Only one agent talks to the model at a time.

## How a run works

```
request
  -> understand   worktree on branch factory/run-NNN, repo map, test command, baseline tests
  -> plan         Planner agent: summary, files, acceptance criteria, test plan (JSON)
  -> write_tests  Test writer agent: tests for each acceptance criterion
  -> implement    Implementer agent (gets feedback from the previous attempt)
  -> gates        deterministic checks (below); any blocking failure -> next attempt
  -> e2e          Browser tester + Playwright, headless, for projects with a UI (below)
  -> review       Reviewer agent checks the diff against the standards; "fail" -> next attempt
  -> commit       commit on the run's branch; the user's checkout is never touched
```

The run fails after `max_attempts` rounds of implement, gates and review (default 3).

### Gates (how the factory checks its own work)

| Gate | Blocking | Check |
|---|---|---|
| has-changes | yes | The agents changed something |
| tests | yes | The repo's test command exits 0 |
| tests-added | yes | At least one test file was added or changed |
| no-secrets | yes | No secret patterns in added lines |
| lint | yes, if `lint_command` is set | The lint command exits 0 |
| scope | no (warning) | Non-test changes stay in the files the plan named |

After a passing review, the tests run once more before the commit.

### Browser tests (Playwright)

For projects that have a UI (a React/Vue/Svelte/Angular/Next/Vite dependency, or an `index.html`, at the root or one folder down), a **Browser tester** agent runs after the unit gates pass:

1. If the project has no `playwright.config.*`, the agent writes one plus `e2e/` tests that drive the real app through its UI, one per acceptance criterion. The config starts every server the app needs (`webServer`). The agent runs the tests itself and fixes its own test mistakes.
2. The factory then runs `npx playwright test --reporter=line` headless (installing `@playwright/test` into the project first if it is missing) and the `e2e` gate decides: a failure goes back to the implementer for the next attempt, with the output.
3. The tests are written once and reused on later attempts. They are committed with the feature; Playwright's `test-results/` and `playwright-report/` never are.

The factory never downloads a browser. It uses an installed Chrome, Chromium or Edge (passed to the tests as `PLAYWRIGHT_CHROME_EXECUTABLE`), `e2e_browser_path` from `config.yaml`, or a Playwright browser you installed earlier. With none of these the stage is skipped with a warning, and unit tests and review still decide the run. Download one yourself if you want: `npx playwright install chromium` (about 150 MB).

Settings: `e2e: auto` (default, UI projects only) | `on` | `off`, `e2e_timeout_s` (600), `e2e_command` (replaces the Playwright command), `e2e_browser_path`. The stage is reported to Factory Floor as `e2e`.

## Run it

Needs Python 3.11 or newer, git, Node.js (for JavaScript projects and the browser stage) and opencode (next section). If your system Python is older, [uv](https://docs.astral.sh/uv/) fetches one for the project:

```bash
uv venv --python 3.12 .venv && uv pip install -e '.[dev]'
# or, with Python 3.11+ already installed:
# python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'

cp config.example.yaml config.yaml   # optional: model choices, test command, timeouts
cp .env.example .env.txt             # optional: model keys and the Factory Floor token
.venv/bin/factory serve              # board at http://127.0.0.1:8800
```

Or run one request in the foreground:

```bash
.venv/bin/factory run --repo /path/to/repo "Add CSV export to the invoices table"
```

`factory status` lists runs. Each run keeps `runs/RUN-NNN/run.json` (state), `events.jsonl` (every stage, agent call, token count and gate result) and `report.md`.

## Models and opencode setup

Every agent is one `opencode run` call, started in the run's own workspace. Install opencode once:

```bash
curl -fsSL https://opencode.ai/install | bash   # or: npm install -g opencode-ai
opencode --version
```

The factory uses its own opencode config (`factory/opencode.ollama.json` plus a generated `runs/opencode.runtime.json`), so your personal opencode settings do not change how agents behave. Keys are passed to opencode as environment variables and never written to that file.

Pick the model on the board's **Model** toggle. The choice applies from the next agent call and is remembered in `runs/settings.json`. `model_mode` in `config.yaml` sets the choice for a fresh `runs/` folder.

| Toggle | Model | What it needs |
|---|---|---|
| **Ollama** | `model` in `config.yaml` (default `ollama/qwen3.5:9b`) | Ollama running locally with that model pulled (`ollama pull qwen3.5:9b`) |
| **OpenCode free** | `free_model` in `config.yaml` (default `opencode/deepseek-v4.1-flash-free`) | Nothing for the free models. `opencode models opencode` lists them. They have a usage limit: when it is reached, calls hang or fail with "Free usage limit reached" |
| **OpenRouter** | `openrouter_model` in `.env.txt`, e.g. `meta/muse-ember-1.1:free` | `openrouter_apikey` in `.env.txt` (or `OPENROUTER_API_KEY`). Free models end in `:free` and can be rate-limited upstream (HTTP 429): try another one |
| **TherixAI** | `llm_model` in `.env.txt` (default `qwen3-coder-next`) | `llm_token` in `.env.txt` (or `THERIXAI_API_KEY`) |

The OpenRouter and TherixAI buttons are greyed out until their key and model are set; restart the factory after editing `.env.txt`. Each key reaches only the agent calls that use it, and keys are redacted from agent logs.

`.env.example` lists every key. Copy it to `.env.txt` (the default `env_file`; set `env_file:` in `config.yaml` to use another name such as `.env`). Keep comments on their own lines: text after a value becomes part of the value.

Check a model before a long run, from any folder:

```bash
opencode run -m openrouter/meta/muse-ember-1.1:free "Reply with exactly: ok"
```

If agents seem to work but every attempt fails with "The agents made no changes", check that they edited the run's workspace (`runs/RUN-NNN/workspace`): a run shows an `outside-workspace` warning when an agent changes files in the factory's own folder.

## Projects (build from a git repo)

Add a project on the board (**+** next to Projects) with the repo's `https://` URL, a username and an access token with read and write access. The factory checks it can reach the repo before saving. Press ▶ on the project, or pick it in **New run**, to start a build.

A project run clones the repo, reads its problem statement, builds it through the pipeline above, then commits and pushes a `factory/run-NNN` branch to the repo (never `main`).

The problem statement is found in this order:

1. The file set on the project, if any (Markdown, text or PDF).
2. `PROBLEM_STATEMENT.md`, `PROBLEM.md`, `problem_statement.md` or `.txt` variants, in the repo root or `docs/`.
3. A PDF in the root or `docs/` whose name contains problem, statement, requirement, spec, brief, assignment or task; otherwise the only PDF there.
4. `README.md`.

### Change requests

To add a requirement to a project mid-way, press ✎ on the project (or **Add a change request on this** in a shipped run's panel) and describe the change. Pick what it builds on:

- **Latest shipped work** (default): the newest `factory/run-NNN` branch of that project that shipped and was pushed. It is resolved when the run starts, so a change queued behind a running build builds on that build if it ships.
- **A specific earlier branch**.
- **Default branch**, to ignore earlier factory work.

The factory clones that branch, tells the agents this is a change to an existing project (keep what works, keep existing tests passing), and pushes the result as a new `factory/run-NNN` branch that contains the earlier commits plus the change.

PDF text is extracted with `pypdf`, page by page. A scanned PDF with no text layer fails with a clear message (no OCR), and an unreadable PDF never falls back to the README silently.

The token is stored only in `runs/projects.json` (mode 600, gitignored). It is never returned by the API, written into a clone's git config, logged, or given to the agents.

## Factory Floor reporting (event day)

The factory reports to the organisers' Factory Floor screen as their reporting guide asks:

| When | Message | What it carries |
|---|---|---|
| A run starts | `pipeline` | Our stages in order: understand, plan, write_tests, implement, gates, review, commit, push |
| Every stage move | `stage_change` | Stage, status, a one-line `now`, progress |
| Every 60 s | `heartbeat` | Full status from a timer thread, so it keeps going while an agent is busy |
| A run ships | `done` (compulsory) | Summary with test counts, plus the repo link for project runs |
| A run fails | `heartbeat` with status `blocked` | The reason. A failed run never sends `done` |

Every message carries the running token totals per model (no `cost_usd` for a local model), the latest test counts, `agents_active`, and `human_interventions: 0`. Reporting never breaks a run: calls time out after 5 s, every error is caught and logged to `runs/floor-reports.jsonl`, and the factory stays under the 30-a-minute limit. `done` bypasses the limit and is retried until the server accepts it. After `done`, heartbeats keep the status `done`, so the finish time is not cleared.

On the day:

```bash
# in .env.txt:  factory_floor_token=ft_...  and  factory_floor_endpoint=http://SERVER:8787/v1/events
# (or: export FACTORY_FLOOR_TOKEN=...; floor_url in config.yaml)
.venv/bin/factory floor-check         # sends the stages, expects "-> 202"
.venv/bin/factory serve
```

Start from an empty `runs/` folder so the token totals cover only the event. The board's top bar shows the last report and its reply code.

## API

| Method | Path | |
|---|---|---|
| POST | `/api/runs` | `{"repo": "/path", "request": "...", "project": "optional"}` queues a run |
| GET | `/api/runs` | All runs |
| GET | `/api/runs/{id}` | One run with its events |
| GET | `/api/runs/{id}/report` | The run report (Markdown) |
| GET | `/api/projects` | Projects (without tokens) |
| POST | `/api/projects` | `{"name", "git_url", "username", "token", "problem_path"?, "test_command"?}` |
| DELETE | `/api/projects/{id}` | Remove a project and its stored token |
| POST | `/api/projects/{id}/runs` | `{"request": ""}` builds the problem statement; `{"request": "...", "base": "latest"}` is a change request (`base`: `latest`, `default` or a branch) |

## Tests

```bash
.venv/bin/python -m pytest -q
```

The tests drive the full pipeline with scripted fake agents against a temporary git repo.
