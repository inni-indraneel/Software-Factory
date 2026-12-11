# Software Factory

A personal software factory. Give it a feature request and a target git repository. It plans, codes, tests and reviews the change with AI agents, then leaves a run branch for you to merge. It runs on open-weight models through any OpenAI-compatible endpoint. It does not depend on Claude Code, Codex, Aider or any other agent CLI.

- **Deterministic orchestrator.** Code controls the stage order. Models only work inside a stage.
- **Four agents.** Planner, implementer, tester and reviewer. Each is a prompt, a small tool set and an expected output.
- **Gates.** Tests, lint and reviewer approval must pass before a change is marked ready. Failures go back to the implementer, within retry limits.
- **Human questions.** The factory pauses when it is blocked or when a guess would change the output. Answer from the dashboard or the CLI.
- **Run recorder.** Every prompt, response, tool call, gate result, token count, latency and cost is saved under `runs/<run_id>/`.
- **Dashboard.** A local web app on port 8080 with overview, runs, a task board, questions, agents, workers, models, config and logs.

Design notes are in [docs/design.md](docs/design.md). Decisions and open risks are in [docs/decisions.md](docs/decisions.md).

## Setup

Requires Python 3.11+ and git.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp config.example.yaml config.yaml
```

Activate the venv in any shell that runs the factory. The test command and lint command run from the PATH, so `pytest` and `ruff` must resolve there.

## Model setup

The default is a local Ollama server.

```bash
ollama pull qwen2.5-coder:14b   # coder role (planner, implementer, tester)
ollama pull qwen2.5-coder:7b    # reviewer role (use a different model when you can)
ollama serve                    # if it is not already running
```

To use another model, edit `models.coder` and `models.reviewer` in `config.yaml`, or set environment variables:

```bash
export FACTORY_CODER_MODEL=qwen3.5:9b
export FACTORY_REVIEWER_MODEL=qwen3.5:9b
export FACTORY_CODER_BASE_URL=http://localhost:11434/v1
```

Any OpenAI-compatible server works (Ollama, vLLM, LM Studio, or a free hosted open-model tier). Put the key in an environment variable and name it in `api_key_env`. Keys never go in the config file.

## Use

Start the dashboard:

```bash
factory serve                  # http://127.0.0.1:8080
```

Or run from the terminal:

```bash
factory run --request "Add a subtract(a, b) function with tests" --repo /path/to/repo
factory run --request "..." --repo /path/to/repo --dry-run   # stub model, no LLM calls
factory runs                                                # list runs
factory resume <run_id>                                     # resume a waiting, failed or stopped run
factory answer <question_id> "option or your own text"      # answer a question, then resume
factory approve <run_id> [--reject]                         # approve or reject a run at the approval gate
```

If you have not installed the entry point, use `python -m factory.cli` in place of `factory`.

After the gates and review pass, a run waits at the **approval gate** until a person approves it (`factory approve <run_id>`, or the Questions tab). Rejecting it fails the run. Approval never happens automatically, not by timeout or question limit. A completed run has a branch named `factory/<run_id>` in the target repository and a report at `runs/<run_id>/report.md`. Nothing is pushed, and nothing touches `main`. To take the change, run:

```bash
git -C /path/to/repo merge factory/<run_id>
```

## Target repository

The target must be a git repository with at least one commit. Set `targets.test_command` in the config (or answer the question the factory asks when it is empty). The command must start with an entry from `tools.allowed_commands`.

## Tests

```bash
pytest tests
```

Run `pytest tests` rather than `pytest` in the project root, so it does not collect the target workspaces under `runs/`.

## Layout

```
factory/
  orchestrator.py   state machine, retries, resume, stop, timeouts
  agents.py         planner, implementer, tester, reviewer
  llm.py            OpenAI-compatible client, stub client, router, JSON parsing
  tools.py          sandboxed file, git and command tools, process registry
  gates.py          command gates (tests, lint), skipped-gate records
  questions.py      question records, answers, limits, timeouts
  recorder.py       run event log and artifacts
  server.py         FastAPI dashboard API
  cli.py            factory run | serve | resume | answer | runs
  standards.md      reviewer checklist (replace with the real standards)
  web/index.html    dashboard frontend
tests/              unit, orchestrator and server tests
config.example.yaml
```

## Known limits

- The stub model in dry-run mode only proves the plumbing. It does not write code.
- Small open models are less reliable at tool calls. The gates and retries are there to catch that.
- The reviewer checklist in `factory/standards.md` is a placeholder until the real Coditas standards are added.
