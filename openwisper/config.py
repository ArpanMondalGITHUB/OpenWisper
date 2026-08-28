"""Config + dictation history, stored under %APPDATA%\\openwisper."""

import json
import os
import time
from pathlib import Path

DEFAULTS = {
    "hotkey": ["ctrl", "win"],
    "tap_ms": 350,
    "min_ms": 300,
    "max_seconds": 120,
    "input_device": None,
    "insert_method": "paste",
    "restore_clipboard": True,
    "history": True,
    "stt": {
        "backend": "local",
        "language": "en",
        "local": {"model": "small.en", "device": "cpu", "compute_type": "int8"},
        "cloud": {
            "base_url": "https://api.groq.com/openai/v1",
            "model": "whisper-large-v3-turbo",
            "api_key_env": "GROQ_API_KEY",
            "api_key": None,
        },
    },
    "polish": {
        "enabled": True,
        "backend": "claude",          # or "openai" for Groq's free tier / a local Ollama
        "model": "claude-haiku-4-5",
        "timeout": 4.0,
        "api_key_env": "ANTHROPIC_API_KEY",
        "api_key": None,
        "base_url": None,
    },
    "dictionary": ["OpenWisper"],
}


def config_dir() -> Path:
    return Path(os.environ.get("APPDATA") or Path.home()) / "openwisper"


def config_path() -> Path:
    return config_dir() / "config.json"


def history_path() -> Path:
    return config_dir() / "history.jsonl"


def merge(base: dict, over: dict) -> dict:
    """Deep-merge user config over defaults so unset keys keep their default."""
    out = dict(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = merge(out[key], value)
        else:
            out[key] = value
    return out


def load() -> dict:
    path = config_path()
    if not path.exists():
        save(DEFAULTS)
        return merge(DEFAULTS, {})
    try:
        return merge(DEFAULTS, json.loads(path.read_text(encoding="utf-8")))
    except (json.JSONDecodeError, OSError) as exc:
        print(f"[openwisper] {path} unreadable ({exc}); using defaults")
        return merge(DEFAULTS, {})


def save(cfg: dict) -> None:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def log_history(seconds: float, raw: str, final: str) -> None:
    entry = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "seconds": round(seconds, 2),
        "raw": raw,
        "final": final,
    }
    path = history_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
