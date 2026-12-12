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
    r"(?i)(password|passwd|secret|api_key|apikey|token)\s*[:=]\s*['\"][^'\"\s]{8,}['\"]",
]


@dataclass
class Config:
    model: str = "ollama/qwen3.5:9b"
    opencode_bin: str = "opencode"
    opencode_config: str = str(PACKAGE_DIR / "opencode.ollama.json")
    runs_dir: str = "runs"
    max_attempts: int = 3
    step_timeout_s: int = 1800
    test_timeout_s: int = 600
    test_command: str | None = None
    lint_command: str | None = None
    standards_path: str = str(PACKAGE_DIR / "standards.md")
    secret_patterns: list[str] = field(default_factory=lambda: list(DEFAULT_SECRET_PATTERNS))
    # Factory Floor reporting (the organisers' live screen). Off unless floor_url is set.
    # Prefer the FACTORY_FLOOR_TOKEN environment variable over putting the token in a file.
    floor_url: str | None = None  # e.g. http://SERVER:8787/v1/events
    floor_token: str | None = None
    floor_heartbeat_s: float = 60.0
    floor_timeout_s: float = 5.0

    def floor_team_token(self) -> str | None:
        return os.environ.get("FACTORY_FLOOR_TOKEN") or self.floor_token

    def standards(self) -> str:
        path = Path(self.standards_path)
        return path.read_text() if path.exists() else ""


def load_config(path: str | Path | None = None) -> Config:
    """Load config.yaml (or the given path). Missing file means defaults."""
    p = Path(path) if path else Path("config.yaml")
    if not p.exists():
        if path:
            raise FileNotFoundError(f"Config file not found: {p}")
        return Config()
    data = yaml.safe_load(p.read_text()) or {}
    if not isinstance(data, dict):
        raise TypeError(f"{p} must contain a mapping of settings")
    known = {f.name for f in fields(Config)}
    unknown = sorted(set(data) - known)
    if unknown:
        raise ValueError(f"Unknown config keys in {p}: {', '.join(unknown)}")
    return Config(**data)
