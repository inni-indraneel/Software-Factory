"""Settings that change while the factory runs (the board's model toggle)."""

from __future__ import annotations

import json
import threading
from pathlib import Path

from .config import Config

MODES = ("ollama", "opencode", "therixai")


class RuntimeSettings:
    """The model mode, saved to runs/settings.json so it survives a restart.
    A change applies from the next agent call; a call already running finishes as it was."""

    def __init__(self, config: Config):
        self.config = config
        self.path = Path(config.runs_dir).resolve() / "settings.json"
        self._lock = threading.Lock()
        saved = self._read().get("model_mode")
        self._mode = saved if saved in MODES else config.model_mode
        if self._mode == "therixai" and not self.remote_ready():
            self._mode = "ollama"

    def _read(self) -> dict:
        try:
            return json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {}

    def remote_ready(self) -> bool:
        return bool(self.config.llm_token and self.config.llm_base_url and self.config.llm_model)

    @property
    def mode(self) -> str:
        return self._mode

    def set_mode(self, mode: str) -> None:
        if mode not in MODES:
            raise ValueError(f"model_mode must be one of: {', '.join(MODES)}")
        if mode == "therixai" and not self.remote_ready():
            raise ValueError("No TherixAI token: add llm_token to .env.txt (or set "
                             "THERIXAI_API_KEY) and restart the factory.")
        with self._lock:
            self._mode = mode
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({"model_mode": mode}, indent=2))

    def current_model(self) -> str:
        if self._mode == "therixai":
            return self.config.remote_model()
        if self._mode == "opencode":
            return self.config.free_model
        return self.config.model

    def public(self) -> dict:
        return {
            "model_mode": self._mode,
            "current_model": self.current_model(),
            "models": {"ollama": self.config.model, "opencode": self.config.free_model,
                       "therixai": self.config.remote_model() if self.remote_ready() else None},
            "therixai_ready": self.remote_ready(),
            "opencode_key": bool(self.config.opencode_api_key),  # whether, never the key
            "therixai_base_url": self.config.llm_base_url,
        }
