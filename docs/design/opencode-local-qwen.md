# Gas Town with opencode and local Qwen

Dec 11, 2026 · @shrirang

## Summary

Gas Town can run its worker agents on a local Qwen model by using opencode as the agent runtime and Ollama as the model server. Nothing in Gas Town's docs describes this setup, so it is an untested combination of three documented parts.

- **Gas Town** launches agent CLIs in tmux and tracks their work in git. It has no model or base-URL setting of its own.
- **opencode** is a built-in Gas Town agent preset, and it documents native Ollama support.
- **Ollama** serves Qwen on `127.0.0.1:11434`, which opencode discovers by default.

The target machine is a Mac mini with an M2-generation chip and 32 GB of memory. Gas Town documents a Homebrew install for macOS, so no WSL2 or Docker layer is needed. The main risk is model quality: the Mayor, Witness and polecats all rely on dependable tool calling, which smaller local models handle unevenly.

## How the pieces fit

&#91;embedded content: architecture · 3 components, 2 links\]

Gas Town starts opencode sessions for its roles, and opencode sends model calls to Ollama. Gas Town never talks to the model itself, so the model choice lives entirely in opencode's config.

## Prerequisites

Run everything natively on the Mac mini. Gas Town documents a Homebrew install for macOS, which installs gt, bd and dolt. Its README warns against go install on macOS, because Gatekeeper kills the unsigned binary. Install tmux with Homebrew if it is missing.

| Component | Requirement | Source |
| --- | --- | --- |
| Go | 1.26 or newer, only for source builds | Gas Town README and INSTALLING.md |
| Git | 2.20 or newer | Gas Town README |
| tmux | 3.0 or newer | Gas Town README |
| Dolt | included in the Homebrew package | Gas Town INSTALLING.md |
| Beads (`bd`) | 0.57.0 or newer | Gas Town README |
| Ollama | any current release, serving on port 11434 | opencode providers docs |
| opencode | current release | opencode docs |
| Memory | 32 GB of unified memory, shared by the model, macOS and the agents | Your Mac mini (M2-generation chip) |

The Gas Town docs list slightly different minimum Go patch versions in different places, so use the latest Go 1.26 release.

## Step 1: Ollama and Qwen

Start Ollama and pull a Qwen model. opencode probes `http://127.0.0.1:11434` and adds the models it finds without any account connection.

```bash
ollama serve
ollama pull qwen3:8b
```

`qwen3:8b` is the example from the opencode docs. Pick a mid-size Qwen coding model that leaves room in 32 GB for macOS, the agents and a large context; start smaller and measure. Agent work needs reliable tool calling.

Two checks before moving on:

- **Context size:** opencode reads the context window from Ollama's metadata, and its docs say nothing about `num_ctx`. Ollama's default served context is often small (general Ollama knowledge, not from the opencode docs), so raise it on the Ollama side and confirm against Ollama's own documentation.
- **Same machine:** Ollama and opencode both run on the Mac mini, so the default address works. Confirm with `curl http://127.0.0.1:11434/api/tags` before configuring opencode.

## Step 2: Configure opencode

Select the Ollama model in `opencode.json`. The global file is `~/.config/opencode/opencode.json`; a project file can sit at `<project>/opencode.json` or `<project>/.opencode/opencode.json`. Project files override the global one.

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "model": "ollama/qwen3:8b"
}
```

For a non-default or remote Ollama host, set the base URL. Include `/v1`, and omit `apiKey` if the endpoint needs no authentication.

```jsonc
{
  "providers": {
    "ollama": {
      "settings": {
        "baseURL": "http://<host>:11434/v1"
      }
    }
  }
}
```

If the agent never calls tools, set `"capabilities": { "tools": true }` on the model entry, and check that the model supports tools in Ollama.

Unattended Gas Town roles must not stop at approval prompts. The opencode permissions docs list a default policy that allows every action except reading `.env` files, and the last matching rule wins. To also allow those reads, add:

```jsonc
{
  "permissions": [
    { "action": "*", "resource": "*", "effect": "allow" }
  ]
}
```

Run opencode on its own first and give it a small task that needs file edits and a shell command. Move on only once it completes that without help.

## Step 3: Install Gas Town and select opencode

Install with Homebrew, following the Gas Town README, then create the town and add a rig:

```bash
brew install gastown
git config --global user.name "<name>"
git config --global user.email "<email>"
gt install ~/gt --shell --git
gt up
gt doctor --fix
gt rig add <name> <repo>
```

If you build from source instead, the README's install commands use the `steveyegge` path while the repository lives under `gastownhall`. Check which path is current first.

opencode is a built-in agent preset, so no custom definition is needed. Choose it at the level you want:

| Scope | How |
| --- | --- |
| Whole town | `gt config default-agent opencode`, or `"default_agent": "opencode"` in `~/gt/settings/config.json` |
| One rig | `"agent": "opencode"` in `~/gt/<rig>/settings/config.json` |
| One role | `"role_agents": {"polecat": "opencode"}` in town or rig settings |
| One task | `gt sling <bead-id> <rig> --agent opencode` |

Resolution order is role agents in the rig, role agents in the town, the rig's `agent`, the town's `default_agent`, then the built-in fallback `claude`.

Recommended first trial: set opencode only for polecats with `role_agents`, and watch the Mayor and Witness closely, since they are the most demanding roles. Lower `scheduler.max_polecats` so one model server on the Mac mini is not shared by many agents at once.

If the preset needs adjusting, define an override in `~/gt/settings/agents.json` (`version` 1, with `name`, `command` and `args` required). Its `env` map passes extra variables to the agent. For opencode the documented traits are a JS-plugin hook, the `run` subcommand for non-interactive use, and `prompt_mode` of `none`, so work reaches it through tmux nudges.

## Risks and caveats

| Risk | Why it matters | Mitigation |
| --- | --- | --- |
| Weak tool calling | Mayor, Witness and polecats all depend on correct tool use; a small local model may stall or loop | Start with polecats only; use the largest Qwen that fits in 32 GB with room to spare |
| Small served context | Agent sessions grow quickly; a default-sized Ollama context truncates work | Raise context on the Ollama side; verify opencode reports the larger value |
| Shared model server | Many parallel agents share one model server | Lower `scheduler.max_polecats` |
| Tmux nudge timing | opencode takes no prompt argument, and Gas Town warns tmux delivery is timing-sensitive with no confirmation | Tune `ready_delay_ms` or `ready_prompt_prefix` in an `agents.json` override |
| Approval prompts | Unattended roles stall if opencode asks for permission | Add the allow-all permissions rule in opencode config |
| Doc inconsistencies | Gas Town's provider doc contradicts itself on some config shapes | Check each command with `gt config agent list` and `gt doctor` |
| Memory pressure | The model, its context, macOS and the agents all share 32 GB | Pick a model with headroom, lower the polecat limit and watch memory during trials |
| Maturity | Gas Town has 400+ open issues and a large feature surface; its docs were not checked against a running install | Pin versions; expect rework |

opencode's permission policy lets `shell` run with the host user's authority, and `deny` rules stay enforced even when other rules allow. Run agents against a throwaway clone of the repository.

## Verification checklist

Work through these in order. Each step isolates one layer, so a failure points at one component.

- [ ] `curl http://127.0.0.1:11434/api/tags` lists the Qwen model
- [ ] opencode, started alone, shows the model in `/models` and answers a prompt
- [ ] opencode completes a small task that edits a file and runs a shell command, with no approval prompt
- [ ] `gt doctor --fix` reports a healthy town
- [ ] `gt config agent list` shows `opencode`
- [ ] One polecat started with `--agent opencode` receives its work and runs `gt prime`
- [ ] A bead slung to the rig finishes and its change reaches the Refinery merge queue
- [ ] Memory use and response times stay acceptable with the `scheduler.max_polecats` value you chose

## Unverified items and sources

These points come from reading documentation only; nothing here was run.

- Whether Gas Town's opencode preset works against an Ollama-backed model is untested. The docs never combine them.
- The `steveyegge` versus `gastownhall` install path has not been checked.
- Gas Town's macOS install was read from its documentation only. Whether the Homebrew package also installs tmux was not confirmed.
- The `num_ctx` guidance is general Ollama knowledge, not from the pages below.
- opencode's CLI docs were not read, so a flag that skips approval prompts, if one exists, is unknown.
- Gas Town's reference, Docker and Wasteland docs were not read.
- The pages below were read through a summarizing fetch tool, so quoted details may differ from the originals.

Sources, read 2026-12-11:

- [Gas Town repository](https://github.com/gastownhall/gastown) and its [README](https://raw.githubusercontent.com/gastownhall/gastown/main/README.md)
- [Gas Town agent provider integration](https://raw.githubusercontent.com/gastownhall/gastown/main/docs/agent-provider-integration.md)
- [Gas Town INSTALLING.md](https://raw.githubusercontent.com/gastownhall/gastown/main/docs/INSTALLING.md)
- [opencode providers](https://opencode.ai/docs/providers/)
- [opencode config](https://opencode.ai/docs/config/)
- [opencode models](https://opencode.ai/docs/models/)
- [opencode permissions](https://opencode.ai/docs/permissions/)
