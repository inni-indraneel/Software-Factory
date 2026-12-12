# Spike checklist

Dec 11, 2026 · @shrirang

Goal: decide whether Gas City can run the factory pipeline unattended on the Mac mini, or whether the factory uses the fallback orchestrator (`opencode run` called directly). Each section isolates one layer, so a failure points at one component. Record versions, commands and results in `spike/NOTES.md` as you go.

Exit criteria are at the end. Anything that fails gets a note: what was tried, the error, and the workaround if one exists.

## 0. Versions and setup

- [ ] `brew install gascity`; record versions of `gc`, `bd`, `dolt`, `tmux`, `opencode`, `ollama`
- [ ] Pin them (`brew pin …`) before any `bd` data is created; the bd 1.4 storage migration is one-way
- [ ] Note macOS version and free memory at idle

## 1. Model server (native macOS)

- [ ] `ollama serve` running natively; `curl http://127.0.0.1:11434/api/tags` lists models
- [ ] Set `OLLAMA_NUM_PARALLEL=1` and a 32k context (`OLLAMA_CONTEXT_LENGTH` or a Modelfile with `num_ctx`); confirm with `ollama ps`
- [ ] Pull candidates: one 14B dense coding model, one 30B-A3B-class mixture-of-experts coding model, and an 8B model as a floor
- [ ] For each: memory used at 32k context (Activity Monitor or `ollama ps`), tokens per second on a 2k-token prompt

## 2. VM layout (pending the user's decision)

- [ ] Install OrbStack or colima; create a Linux VM with Docker
- [ ] From inside the VM, `curl http://host.docker.internal:11434/v1/models` (or the VM's host address) reaches Ollama
- [ ] Memory: VM limit set (start at 8 GB); model + VM + idle macOS leaves headroom
- [ ] Install Gas City and opencode inside the VM; repeat step 0 versions there
- [ ] If the VM route fails, note why and test the fallback: a dedicated macOS user for agents

## 3. opencode alone

- [ ] `opencode.json` with `"model": "ollama/<model>"`, `baseURL` ending in `/v1`, `capabilities.tools: true`, allow-all `permissions`
- [ ] `/models` shows the model; a prompt gets an answer
- [ ] `opencode run "<task>"` on a throwaway repo edits a file and runs a shell command with no approval prompt
- [ ] Repeat with each candidate model; record which ones call tools reliably (5 tries each)
- [ ] **Token accounting:** after a run, find opencode's session record (`opencode` session export or its data directory) and confirm input and output token counts are there per turn
- [ ] Same with one hosted provider (Claude or Gemini) to confirm a hosted run config and its token counts

## 4. Gas City with one agent

- [ ] Minimal pack: `pack.toml` + `agents/dev/agent.toml` (`provider = "opencode"`) + `prompt.template.md`
- [ ] The agent starts, receives work through `gc sling`, completes a trivial task, and its bead closes
- [ ] Try a custom `[providers.local]` with `base = "builtin:opencode"` and an env var pointing at the per-run opencode config; confirm the agent uses it

## 5. Retry check (v2 formula)

- [ ] Formula with `[requires] formula_compiler = ">=2.0.0"`, one step, `max_attempts = 5`, `[steps.x.check] mode = "exec"`, `timeout = "20m"`
- [ ] Check script fails twice (exit 1), then passes (exit 0). Confirm: 3 attempts, step done
- [ ] Check script exits 75 once: confirm no attempt is used
- [ ] Check script exits 78: record what "hold" does and how it resumes
- [ ] Check script always fails: confirm the step fails after 5 attempts, and record the resulting bead state
- [ ] **Feedback:** check script prints a unique marker to stdout/stderr. Does the next agent attempt see it? Record yes or no
- [ ] Workaround: check script writes `.factory/last-gate-failure.md` in the worktree; the prompt says read it first. Confirm the agent quotes the marker on its next attempt

## 6. Review loop-back

- [ ] **Option 1:** separate review step after the check step. When review writes "reject", can the formula return to the build step and count an attempt? Record how, or that it cannot
- [ ] **Option 2:** check script runs script gates, then `opencode run` with the reviewer prompt, reads the verdict from a file, and exits non-zero on reject. Confirm it works and that the reviewer runs in a fresh session
- [ ] Choose one and note why

## 7. Human gate and approval

- [ ] Formula step `type = "human"`, id `release-approval`; the run pauses
- [ ] Record what the core pack sends (mail, nudge) and how often
- [ ] `gc bd close <id>` releases it; the next step runs
- [ ] Record what happens on a reject: is there any built-in way, or does closing with a reason/label have to be read by the next step?
- [ ] Record whether a gate has a timeout; if not, `factory approve` owns expiry
- [ ] Prototype `factory approve`: checks a token hash and a commit SHA, then calls `gc bd close`

## 8. Exec orders

- [ ] An exec order triggered on bead-closed runs a script with no agent (stand-in for the staging deploy)
- [ ] The script receives the run's variables (run ID, commit SHA); record how
- [ ] A manual trigger also works (for re-running a deploy)

## 9. One end-to-end dry run

- [ ] Formula: build step (agent) → check (stub gates) → review → human gate → exec order (stub deploy)
- [ ] Run it on a small repo with a real bugfix request, with the best local model
- [ ] Repeat with a hosted model
- [ ] Record: wall-clock time, attempts, tokens, peak memory, anything that needed a human

## Exit criteria

Gas City is kept if all of these hold:

- Retry budget with exit codes 0 / 75 / other works as documented (section 5)
- Gate output reaches the next attempt, by Gas City or the file workaround (section 5)
- Review rejection can count as an attempt, by option 1 or 2 (section 6)
- Human gate pauses and `gc bd close` releases it (section 7)
- A script runs on a bead event without an agent (section 8)
- The dry run (section 9) finishes with no manual step

Otherwise, switch to the fallback orchestrator; the scripts carry over unchanged.

Also record for the design doc: the chosen local model and context size, the VM decision, and whether token counts are reliable enough to enforce cost budgets.
