"""
Settings persistence for the Stock Agent desktop UI.

Config is stored in ~/.stock_agent_config.json and auto-loaded on startup.
On first launch, reads from .env as default values.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional


CONFIG_PATH = Path.home() / ".stock_agent_config.json"

DEFAULT_CONFIG = {
    "stock_code": "600519",
    "year": "",
    "provider_a": {
        "api_key": "",
        "base_url": "https://api.deepseek.com",
        "model": "deepseek-chat",
    },
    "provider_b": {
        "api_key": "",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o",
    },
}


def _load_from_env() -> dict:
    """Try to read existing .env values as defaults for first launch."""
    env_path = Path(__file__).resolve().parent.parent.parent / ".env"
    provider_a = dict(DEFAULT_CONFIG["provider_a"])
    provider_b = dict(DEFAULT_CONFIG["provider_b"])

    if env_path.exists():
        env_vars = {}
        try:
            with open(env_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        key, _, val = line.partition("=")
                        env_vars[key.strip()] = val.strip().strip('"').strip("'")
        except OSError:
            pass

        if env_vars.get("LLM_A_API_KEY"):
            provider_a["api_key"] = env_vars["LLM_A_API_KEY"]
        if env_vars.get("LLM_A_BASE_URL"):
            provider_a["base_url"] = env_vars["LLM_A_BASE_URL"]
        if env_vars.get("LLM_A_MODEL"):
            provider_a["model"] = env_vars["LLM_A_MODEL"]
        if env_vars.get("LLM_B_API_KEY"):
            provider_b["api_key"] = env_vars["LLM_B_API_KEY"]
        if env_vars.get("LLM_B_BASE_URL"):
            provider_b["base_url"] = env_vars["LLM_B_BASE_URL"]
        if env_vars.get("LLM_B_MODEL"):
            provider_b["model"] = env_vars["LLM_B_MODEL"]

    return {"provider_a": provider_a, "provider_b": provider_b}


def load_config() -> dict:
    """Load config from ~/.stock_agent_config.json, falling back to .env then defaults."""
    if CONFIG_PATH.exists():
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                saved = json.load(f)
            # Merge with defaults to handle new keys added in future versions
            config = _deep_merge(DEFAULT_CONFIG, saved)
            return config
        except (json.JSONDecodeError, OSError):
            pass

    config = dict(DEFAULT_CONFIG)
    env_defaults = _load_from_env()
    config["provider_a"] = env_defaults["provider_a"]
    config["provider_b"] = env_defaults["provider_b"]
    return config


def save_config(config: dict):
    """Save config to ~/.stock_agent_config.json."""
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(config, f, ensure_ascii=False, indent=2)
    except OSError:
        pass  # Non-critical — silently ignore write failures


def _deep_merge(base: dict, override: dict) -> dict:
    """Recursively merge override into base, preserving base keys not in override."""
    result = dict(base)
    for k, v in override.items():
        if k in result and isinstance(result[k], dict) and isinstance(v, dict):
            result[k] = _deep_merge(result[k], v)
        else:
            result[k] = v
    return result
