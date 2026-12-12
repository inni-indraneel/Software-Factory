# Getting started with the software factory

This guide takes you from a fresh machine to your first factory run: what to install on macOS,
Ubuntu or Windows, how to choose and configure the model, and how to give the factory a task.
For day-to-day operation and troubleshooting, see [RUNBOOK.md](RUNBOOK.md).

## Contents

1. [What you are installing](#1-what-you-are-installing)
2. [Prerequisites by operating system](#2-prerequisites-by-operating-system)
3. [Get the factory and run setup](#3-get-the-factory-and-run-setup)
4. [Configure the model](#4-configure-the-model)
5. [Start the factory](#5-start-the-factory)
6. [Give the factory a task](#6-give-the-factory-a-task)
7. [Watch it and collect the result](#7-watch-it-and-collect-the-result)
8. [Configuration reference](#8-configuration-reference)
9. [Current limits](#9-current-limits)

---

## 1. What you are installing

| Component | Role | Version to use |
| --- | --- | --- |
| **Gas City** (`gc`) | Orchestrator: runs the pipeline, routes steps to agents, runs the check scripts | 1.5.2 |
| **beads** (`bd`) | Gas City's work ledger | 1.4.x (**not** 1.5; its storage migration is one-way) |
| **Dolt** | Database behind beads | 2.6.0 or newer |
| **opencode** | The agent runtime every factory agent runs in | 1.19.x |
| **tmux, jq, flock, lsof** | Required by Gas City | any |
| **git, Python 3.10+ with venv** | Factory scripts and run workspaces | any current |
| **Toolchains of the projects you feed in** | Node, Go, Java, Rust... The factory installs project *dependencies*, not languages | as the project needs |

The factory itself (this repository) is a Gas City *city*: agents, formulas and Python scripts.
Nothing in it needs compiling.

## 2. Prerequisites by operating system

| OS | Support |
| --- | --- |
| **macOS** (Apple silicon or Intel) | Native. Recommended target machine (Mac mini). |
| **Ubuntu / Debian Linux** | Native. This is where the factory was built and tested. |
| **Windows 10/11** | **Through WSL2 only.** Gas City ships no Windows build and needs tmux and flock, which are Unix tools. Inside WSL2 you follow the Ubuntu steps. |

### 2.1 macOS

Install [Homebrew](https://brew.sh) first, then:

```bash
brew install gascity          # installs gc, bd, dolt, tmux, jq, flock
brew install git python node  # if not already present
npm install -g opencode-ai@1.19.6
gc version && bd version && dolt version && opencode --version
```

Pin the versions so an upgrade cannot surprise you:

```bash
brew pin gascity beads dolt
```

Do **not** use `go install` for Gas City on macOS: Gatekeeper kills the unsigned binary.

### 2.2 Ubuntu / Debian (and WSL2)

System packages (needs sudo once):

```bash
sudo apt update
sudo apt install -y git tmux jq lsof util-linux procps python3 python3-venv curl
# Node for opencode (skip if `node --version` already prints v20+):
curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash - && sudo apt install -y nodejs
```

`python3-venv` matters: without it the factory cannot set up Python projects
(the error is "ensurepip is not available").

Gas City, beads and Dolt as release binaries into `~/.local/bin` (no sudo, checksums verified):

```bash
mkdir -p ~/.local/bin /tmp/gc-install && cd /tmp/gc-install
ARCH=$(dpkg --print-architecture)        # amd64 or arm64
curl -fsSLO https://github.com/gastownhall/gascity/releases/download/v1.5.2/gascity_1.5.2_linux_${ARCH}.tar.gz
curl -fsSLO https://github.com/gastownhall/gascity/releases/download/v1.5.2/gascity_1.5.2_checksums.txt
curl -fsSLO https://github.com/gastownhall/beads/releases/download/v1.4.0/beads_1.4.0_linux_${ARCH}.tar.gz
curl -fsSLO https://github.com/gastownhall/beads/releases/download/v1.4.0/checksums.txt
curl -fsSLO https://github.com/dolthub/dolt/releases/download/v2.8.2/dolt-linux-${ARCH}.tar.gz
sha256sum -c --ignore-missing gascity_1.5.2_checksums.txt checksums.txt
for f in *.tar.gz; do tar -xzf "$f"; done
install -m755 gc bd dolt-linux-${ARCH}/bin/dolt ~/.local/bin/
```

Make sure `~/.local/bin` is on your `PATH` (`echo $PATH`; if not, add
`export PATH="$HOME/.local/bin:$PATH"` to `~/.bashrc`).

opencode without sudo:

```bash
npm install -g --prefix ~/.local opencode-ai@1.19.6
```

(Homebrew on Linux also works: `brew install gascity`.)

### 2.3 Windows (WSL2)

1. In PowerShell as administrator: `wsl --install -d Ubuntu`, then restart.
2. Open the **Ubuntu** app and follow [2.2](#22-ubuntu--debian-and-wsl2) inside it.
3. Clone and run the factory **inside the WSL filesystem** (for example `~/work/...`), not under
   `/mnt/c/...`: Windows-mounted folders are slow and break file permissions.
4. The dashboards (`http://127.0.0.1:8380` and `:8372`) open from your Windows browser as usual.
5. Gas City runs as a systemd user service. If `gc start` complains about systemd, enable it in
   WSL: add `[boot]` / `systemd=true` to `/etc/wsl.conf`, then `wsl --shutdown` from PowerShell.

## 3. Get the factory and run setup

```bash
git clone https://github.com/inni-indraneel/Software-Factory.git software-factory
cd software-factory
git checkout factory-v2.x          # the branch with the factory
bin/setup
```

`bin/setup` points `city.toml` at your checkout (Gas City needs absolute paths) and lists any
missing tool. Fix what it flags and run it again until it says **Ready**.

Then give Gas City an author identity (required; `gc` refuses to start without it). This can be
your own or a dedicated "factory" identity:

```bash
dolt config --global --add user.name  "Your Name"
dolt config --global --add user.email "you@example.com"
git config --global beads.role maintainer
```

Commits the factory makes on run branches use the identity in `factory.json`; edit it to match.

## 4. Configure the model

All factory agents use **one model**, set in `opencode.factory.jsonc` at the repository root.
Gas City hands that file to every agent (`OPENCODE_CONFIG` in `city.toml`), so your personal
opencode settings are never used or changed.

```jsonc
"model": "opencode/deepseek-v4.1-flash-free",
```

Pick one option. A run is either fully hosted or fully local; never mix them.

| Option | `"model"` value | Key / login | Cost | Notes |
| --- | --- | --- | --- | --- |
| **Free opencode models** (current setting) | `opencode/deepseek-v4.1-flash-free` (list: `opencode models \| grep free`) | none | free | Has a usage limit ("Free usage limit reached"). Prompts go to opencode's hosted service: do not use for confidential code. |
| **Claude** (Anthropic) | `anthropic/claude-opus-5-5`, or `anthropic/claude-sonnet-5-5` (about half the price) | API key from console.anthropic.com | per token: Opus 5.5 $4 / $20 per million input/output, Sonnet 5.5 $2 / $10 | Best quality. |
| **Other hosted providers** (Gemini, OpenAI, ...) | `<provider>/<model>` as listed by `opencode models` | that provider's key | per token | Any provider opencode supports. |
| **Local model (Ollama)** | `ollama/<model>`, e.g. a Qwen coder model | none | free, runs on your machine | Private. Needs RAM (32 GB recommended) and is slower and weaker than hosted models. See 4.2. |

### 4.1 Hosted model with a key (Claude, Gemini, ...)

```bash
opencode auth login                 # choose the provider, paste the API key
opencode providers list             # must show 1+ credentials
opencode models anthropic           # the model you chose must be listed
```

Then set `"model"` in `opencode.factory.jsonc`. Runs are billed to that account.

### 4.2 Local model with Ollama

Ollama must run natively on the machine (on macOS, not inside Docker, or it loses the GPU).

```bash
# macOS: brew install ollama   |   Linux/WSL: curl -fsSL https://ollama.com/install.sh | sh
ollama serve &
ollama pull qwen3:14b               # or another coding model that fits your RAM
curl http://127.0.0.1:11434/api/tags
```

Then point opencode at it in `opencode.factory.jsonc` (this block is the documented opencode
shape but has **not been tested** with the factory yet; check `opencode models ollama` lists it):

```jsonc
"model": "ollama/qwen3:14b",
"provider": {
  "ollama": {
    "npm": "@ai-sdk/openai-compatible",
    "name": "Ollama (local)",
    "options": { "baseURL": "http://127.0.0.1:11434/v1" },
    "models": { "qwen3:14b": { "name": "Qwen3 14B", "tools": true } }
  }
}
```

Agents need reliable tool calling and a large context; raise Ollama's context (for example
`OLLAMA_CONTEXT_LENGTH=32768`) and keep `OLLAMA_NUM_PARALLEL=1` on a 32 GB machine.

### 4.3 Check the model before a run

```bash
mkdir -p /tmp/model-check && cd /tmp/model-check
OPENCODE_CONFIG=$OLDPWD/opencode.factory.jsonc opencode run "Reply with exactly: FACTORY-OK"
cd - >/dev/null
```

It must print `FACTORY-OK`. If it errors, fix the login or model name before starting a run.

**Changing the model later:** edit `"model"`, then `gc suspend` and `gc resume`. New agent
sessions pick up the change; a paused run continues from its open step.

## 5. Start the factory

```bash
gc start          # first time: registers a background service (survives logout)
gc doctor         # expect: 0 failed
gc lint .         # expect: 2 pack(s) ok
```

The first minutes after `gc start` show "unknown (partial status)" and timeouts: normal.

| Command | Effect |
| --- | --- |
| `gc suspend` / `gc resume` | Pause / continue all agents (use when changing the model or hitting a limit) |
| `gc stop .` / `gc start` | Stop / start the city |
| `gc supervisor uninstall` | Remove the background service entirely |

## 6. Give the factory a task

Everything goes through one command:

```bash
bin/factory run SOURCE "REQUEST"
```

| SOURCE | Meaning |
| --- | --- |
| `/path/to/project` | A folder on this machine (copied; your original is never changed) |
| `project.zip` | A zip of the project |
| `https://github.com/org/repo.git` | A git repository (cloned) |
| `new` | Start a new project from nothing |

The REQUEST is plain language, or `@file.md` for a longer spec. Write it like a ticket: what is
wrong or wanted, and how you will know it is done.

```bash
# Bug fix
bin/factory run ~/code/billing "Invoices with a 0% tax rate crash the PDF export. Fix it; the PDF must show 0.00 tax."

# Feature, from a spec file
bin/factory run ~/code/shop @specs/csv-export.md

# New project
bin/factory run new "A small REST API in Python (FastAPI) for a todo list with SQLite storage and tests."
```

**Intake** asks its questions once, then the run needs nothing from you:

| Question | Default | Notes |
| --- | --- | --- |
| Request type | guessed from the text | feature, bugfix, refactor, poc, new-project |
| Restrictions | none | files, hosts or repos the factory must not touch |
| Attempts per task | 5 | gate retries before a task is marked failed |
| Push the branch when done | no | automatic push is not built yet |
| Developer | backend | backend or frontend, for single-lane work |

Useful flags:

| Flag | Effect |
| --- | --- |
| `--no-sling` | **Dry run**: intake, workspace and stack analysis only. No agents, no model, no cost. Do this first with a new project. |
| `--yes` | Accept every intake default without asking |
| `--type bugfix` | Set the request type |
| `--developer frontend` | Use the frontend agent |

Start with a dry run. Its stack report must show the install, test and lint commands as
**proven**. A **baseline failure** usually means a toolchain is missing on the machine; install
it before a real run.

## 7. Watch it and collect the result

| Want | How |
| --- | --- |
| Dashboard of all runs | `bin/factory ui`, then open http://127.0.0.1:8380 |
| One run in the terminal | `bin/factory status <run_id>` |
| All runs | `bin/factory list` |
| Gas City internals | http://127.0.0.1:8372 |
| Agent sessions | `gc session list`, `gc session peek <id>` |

The pipeline: intake → analyze stack → plan → (test setup if none) → implement, checked by the
gates (up to 5 attempts) → independent review with a fix loop → final report.

The result is the branch `factory/<run_id>` in `runs/<run_id>/work`: the code, its tests and
`FACTORY_REPORT.md`. The outcome is **complete** (all gates passed, reviewer approved),
**partial** (attempts ran out; branch delivered, labelled incomplete) or **halted** (nothing
could be checked).

```bash
cd runs/<run_id>/work
BASE=$(python3 -c "import json;print(json.load(open('.factory/run.json'))['base_commit'])")
git log --oneline $BASE..HEAD     # what the factory did
git format-patch $BASE            # patches to apply to your repo, or push the branch yourself
```

## 8. Configuration reference

| File | Controls |
| --- | --- |
| `opencode.factory.jsonc` | Model for all agents; agent permissions (all allowed except asking a human) |
| `factory.json` | Commit identity on run branches, default attempts, default developer |
| `city.toml` | Gas City provider settings; set by `bin/setup` (do not commit the `[[rigs]]` entries runs add) |
| `formulas/factory-build.formula.toml` | Pipeline steps and attempt limits |
| `formulas/factory-review-loop.formula.toml` | Review rounds |
| `packs/factory-roles/agents/<role>/` | Each agent's instructions |
| `packs/factory-roles/template-fragments/factory-rules.template.md` | Rules every agent follows |

## 9. Current limits

- One developer agent per run; parallel backend and frontend work is not built yet.
- Not built: app-launch and Playwright UI gates, Docker staging, production approval and deploy,
  VM isolation, time and cost budgets, automatic toolchain install, zip output and push.
- Agents run with full permissions as your user. Use it on code you are comfortable exposing
  to the chosen model, and keep sensitive credentials off the machine until VM isolation exists.
- The first full run went through plan, implementation and gates successfully, then paused at
  review when the free model's limit was reached. A complete end-to-end run is the next milestone.
