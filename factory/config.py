"""Factory configuration, loaded from an optional YAML file."""

from __future__ import annotations

import os
from dataclasses import dataclass, field, fields
from pathlib import Path

import yaml

PACKAGE_DIR = Path(__file__).resolve().parent

DEFAULT_SECRET_PATTERNS = [
    r"AKIA[0-9A-Z]{16}",
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    r"ghp_[A-Za-z0-9]{36}",
    r"sk-[A-Za-z0-9]{32,}",
    r"xox[baprs]-[A-Za-z0-9-]{10,}",
    r"\bllm_[0-9a-f]{32,}",  # event LLM token
    r"\bft_[0-9a-f]{32,}",  # Factory Floor team token
]
# These match real credential formats, so they apply to every added line in every file. The
# looser "password = '...'" rule lives in gates.py: it needs to know which file it is reading.


@dataclass
class Config:
    model: str = "ollama/qwen3.5:9b"
    opencode_bin: str = "opencode"
    opencode_config: str = str(PACKAGE_DIR / "opencode.ollama.json")
    runs_dir: str = "runs"
    max_attempts: int = 3
    step_timeout_s: int = 3600
    test_timeout_s: int = 600
    test_command: str | None = None
    lint_command: str | None = None
    standards_path: str = str(PACKAGE_DIR / "standards.md")
    secret_patterns: list[str] = field(default_factory=lambda: list(DEFAULT_SECRET_PATTERNS))
    # Browser tests (Playwright). "auto": run them when the project has a UI (or a Playwright
    # setup); "on": always; "off": never. Needs an installed Chrome/Chromium/Edge, or
    # e2e_browser_path; the factory never downloads a browser.
    e2e: str = "auto"
    e2e_timeout_s: int = 600
    e2e_command: str | None = None  # replaces `npx playwright test ...` (for custom setups)
    e2e_browser_path: str | None = None
    # Factory Floor reporting (the organisers' live screen). Off unless floor_url is set.
    # Prefer the FACTORY_FLOOR_TOKEN environment variable over putting the token in a file.
    floor_url: str | None = None  # e.g. http://SERVER:8787/v1/events
    floor_token: str | None = None
    floor_heartbeat_s: float = 60.0
    floor_timeout_s: float = 5.0
    # Remote OpenAI-compatible model (TherixAI on event day), switchable on the board.
    # Read from env_file (llm_token, llm_base_URL, llm_model) or the THERIXAI_* variables.
    env_file: str = ".env.txt"
    llm_base_url: str = "https://tokens.therixai.com/v1"
    llm_model: str = "qwen3-coder-next"
    llm_token: str | None = None
    # Hosted model through opencode's own provider (OpenCode Zen). The free model works without
    # a key; with opencode_apikey in the env file (or OPENCODE_API_KEY) calls use your account.
    free_model: str = "opencode/deepseek-v4.1-flash-free"
    opencode_api_key: str | None = None
    # OpenRouter (hosted, OpenAI-compatible). From the env file: openrouter_apikey and
    # openrouter_model (or OPENROUTER_API_KEY / OPENROUTER_MODEL).
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_model: str | None = None
    openrouter_api_key: str | None = None
    model_mode: str = "ollama"  # starting choice: "ollama", "opencode" (free_model) or "therixai"

    def known_secrets(self) -> list[str]:
        """Every secret value the factory holds for itself, to keep out of logs and code."""
        values = [self.llm_token, self.opencode_api_key, self.openrouter_api_key,
                  self.floor_team_token()]
        return [v for v in values if v and len(v) >= 8]

    def openrouter_ready(self) -> bool:
        return bool(self.openrouter_api_key and self.openrouter_model)

    def openrouter_full_model(self) -> str:
        """The model as opencode names it: provider, then OpenRouter's own model id."""
        return f"openrouter/{self.openrouter_model}"

    def remote_model(self) -> str:
        return f"therixai/{self.llm_model}"

    def floor_team_token(self) -> str | None:
        return os.environ.get("FACTORY_FLOOR_TOKEN") or self.floor_token

    def standards(self) -> str:
        path = Path(self.standards_path)
        return path.read_text() if path.exists() else ""


def read_env_file(path: str | Path) -> dict[str, str]:
    """KEY=value lines (comments and blank lines skipped); keys are lower-cased."""
    p = Path(path)
    if not p.is_file():
        return {}
    values: dict[str, str] = {}
    for line in p.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip().lower()] = value.strip().strip('"').strip("'")
    return values


def apply_env(config: Config) -> Config:
    """Fill the remote model settings from the environment, then the env file."""
    env = read_env_file(config.env_file)
    config.llm_token = (os.environ.get("THERIXAI_API_KEY") or env.get("llm_token")
                        or config.llm_token)
    config.llm_base_url = (os.environ.get("THERIXAI_BASE_URL") or env.get("llm_base_url")
                           or config.llm_base_url)
    config.llm_model = os.environ.get("THERIXAI_MODEL") or env.get("llm_model") or config.llm_model
    config.opencode_api_key = (os.environ.get("OPENCODE_API_KEY") or env.get("opencode_apikey")
                               or env.get("opencode_api_key") or config.opencode_api_key)
    config.openrouter_api_key = (os.environ.get("OPENROUTER_API_KEY")
                                 or env.get("openrouter_apikey") or env.get("openrouter_api_key")
                                 or config.openrouter_api_key)
    model = os.environ.get("OPENROUTER_MODEL") or env.get("openrouter_model") \
        or config.openrouter_model
    config.openrouter_model = model.removeprefix("openrouter/") if model else None
    # Factory Floor: the organisers' file spells the keys "factoor_floor_*"; accept both.
    def floor(name: str) -> str | None:
        return env.get(f"factory_floor_{name}") or env.get(f"factoor_floor_{name}")

    # Order: environment variable, then config.yaml, then the env file.
    config.floor_token = config.floor_token or floor("token")  # FACTORY_FLOOR_TOKEN wins later
    config.floor_url = (os.environ.get("FACTORY_FLOOR_URL") or config.floor_url
                        or floor("endpoint"))
    return config


def load_config(path: str | Path | None = None) -> Config:
    """Load config.yaml (or the given path). Missing file means defaults."""
    p = Path(path) if path else Path("config.yaml")
    if not p.exists():
        if path:
            raise FileNotFoundError(f"Config file not found: {p}")
        return apply_env(Config())
    data = yaml.safe_load(p.read_text()) or {}
    if not isinstance(data, dict):
        raise TypeError(f"{p} must contain a mapping of settings")
    known = {f.name for f in fields(Config)}
    unknown = sorted(set(data) - known)
    if unknown:
        raise ValueError(f"Unknown config keys in {p}: {', '.join(unknown)}")
    return apply_env(Config(**data))
