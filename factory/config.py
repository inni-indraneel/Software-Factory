"""Configuration: config.yaml layered over config.example.yaml, with environment overrides."""

from __future__ import annotations

import copy
import os
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = ROOT / "config.yaml"
EXAMPLE_CONFIG_PATH = ROOT / "config.example.yaml"

REQUIRED_SECTIONS = ("models", "retries", "targets", "tools", "human", "dashboard")

ENV_OVERRIDES = {
    "FACTORY_CODER_BASE_URL": ("models", "coder", "base_url"),
    "FACTORY_CODER_MODEL": ("models", "coder", "model"),
    "FACTORY_REVIEWER_BASE_URL": ("models", "reviewer", "base_url"),
    "FACTORY_REVIEWER_MODEL": ("models", "reviewer", "model"),
}


def deep_merge(base, override):
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def validate(cfg):
    missing = [s for s in REQUIRED_SECTIONS if s not in cfg]
    if missing:
        raise ValueError(f"config is missing sections: {', '.join(missing)}")
    for role in ("coder", "reviewer"):
        if role not in cfg["models"]:
            raise ValueError(f"config.models.{role} is required")


def load_config(path=None):
    path = Path(path) if path else DEFAULT_CONFIG_PATH
    base = {}
    if EXAMPLE_CONFIG_PATH.exists():
        base = yaml.safe_load(EXAMPLE_CONFIG_PATH.read_text(encoding="utf-8")) or {}
    user = {}
    if path.exists():
        user = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    cfg = deep_merge(base, user)
    for env, keys in ENV_OVERRIDES.items():
        if os.environ.get(env):
            node = cfg
            for key in keys[:-1]:
                node = node[key]
            node[keys[-1]] = os.environ[env]
    validate(cfg)
    return cfg


def save_config(cfg, path=None):
    path = Path(path) if path else DEFAULT_CONFIG_PATH
    validate(cfg)
    path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")


def resolve_runs_dir(cfg):
    return ROOT / cfg.get("runs_dir", "runs")
