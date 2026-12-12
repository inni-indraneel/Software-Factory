# Software Factory

A team of AI agents that takes a feature request on a git repository, then plans it, writes tests, builds it, checks it and commits it to a branch, with no human in the loop. Built for the AIFwd Buildathon.

Agents run through [opencode](https://opencode.ai) (`opencode run`) against a local model served by Ollama. Only one agent talks to the model at a time.

## How a run works

```
request
  -> understand   worktree on branch factory/run-NNN, repo map, test command, baseline tests
  -> plan         Planner agent: summary, files, acceptance criteria, test plan (JSON)
  -> write_tests  Test writer agent: tests for each acceptance criterion
  -> implement    Implementer agent (gets feedback from the previous attempt)
  -> gates        deterministic checks (below); any blocking failure -> next attempt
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

## Run it

```bash
python -m venv .venv && .venv/bin/pip install -e '.[dev]'
cp config.example.yaml config.yaml   # set opencode_bin, model, test_command
.venv/bin/factory serve              # board at http://127.0.0.1:8800
```

Or run one request in the foreground:

```bash
.venv/bin/factory run --repo /path/to/repo "Add CSV export to the invoices table"
```

`factory status` lists runs. Each run keeps `runs/RUN-NNN/run.json` (state), `events.jsonl` (every stage, agent call, token count and gate result) and `report.md`.

## Projects (build from a git repo)

Add a project on the board (**+** next to Projects) with the repo's `https://` URL, a username and an access token with read and write access. The factory checks it can reach the repo before saving. Press ▶ on the project, or pick it in **New run**, to start a build.

A project run clones the repo, reads its problem statement, builds it through the pipeline above, then commits and pushes a `factory/run-NNN` branch to the repo (never `main`).

The problem statement is found in this order:

1. The file set on the project, if any (Markdown, text or PDF).
2. `PROBLEM_STATEMENT.md`, `PROBLEM.md`, `problem_statement.md` or `.txt` variants, in the repo root or `docs/`.
3. A PDF in the root or `docs/` whose name contains problem, statement, requirement, spec, brief, assignment or task; otherwise the only PDF there.
4. `README.md`.

PDF text is extracted with `pypdf`, page by page. A scanned PDF with no text layer fails with a clear message (no OCR), and an unreadable PDF never falls back to the README silently.

The token is stored only in `runs/projects.json` (mode 600, gitignored). It is never returned by the API, written into a clone's git config, logged, or given to the agents.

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
| POST | `/api/projects/{id}/runs` | `{"request": ""}` builds the problem statement; a request builds that instead |

## Tests

```bash
.venv/bin/python -m pytest -q
```

The tests drive the full pipeline with scripted fake agents against a temporary git repo.
