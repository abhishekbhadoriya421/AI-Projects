"""Settings (data/settings.json) and secrets (data/secrets.json, encrypted with your Windows login)."""
import json
import os
import threading
from pathlib import Path

import security

ROOT = Path(__file__).parent
DATA = Path(os.environ["TUITION_DATA"]) if os.environ.get("TUITION_DATA") else ROOT / "data"   # override: tests
DATA.mkdir(parents=True, exist_ok=True)
SETTINGS_FILE = DATA / "settings.json"
SECRETS_FILE = DATA / "secrets.json"

MODELS = {   # what the Settings screen offers; Opus is the default tutor
    "claude-opus-5-5": "Claude Opus 5.5 (best teacher)",
    "claude-sonnet-5-5": "Claude Sonnet 5.5 (about half the cost)",
    "claude-haiku-5-5": "Claude Haiku 5.5 (cheapest, simpler answers)",
}
EFFORTS = ("low", "medium", "high")
THEMES = ("light", "dark", "auto")
CODING_ENVS = ("mixed", "termux", "laptop")   # mixed = Termux on weekdays, laptop on weekends

DEFAULTS = {
    "model": "claude-opus-5-5",
    "effort": "medium",
    "local_model": "qwen3:4b-instruct",   # used only while no Claude key works (same model JobBot keeps loaded)
    "local_ctx": 6144,                    # must match JobBot's context size or Ollama reloads the model
    "ollama_url": "http://127.0.0.1:11434",
    "local_gpu_layers": 99,               # whole model on the 4 GB GPU: ~38 tok/s vs ~7 when Ollama splits it with the CPU
    "pass_mark": 70,                      # % needed to pass a quiz (and earn the resume skill)
    "quiz_questions": 5,
    "auto_resume": True,                  # add skills to the resume after a passed quiz
    "jobbot_url": "http://127.0.0.1:8000",
    "jobbot_dir": "../job_bot",
    "theme": "light",
    "coding_env": "mixed",
    "history_messages": 24,               # chat messages sent to the tutor with each question
    "allow_wifi": False,
    "allow_internet": False,
}
EDITABLE = {"model", "effort", "pass_mark", "quiz_questions", "auto_resume", "theme", "history_messages", "coding_env"}

_lock = threading.Lock()


def _read(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def settings():
    s = dict(DEFAULTS)
    s.update(_read(SETTINGS_FILE))
    return s


def save_settings(changes):
    """Validate and save the editable settings; returns the full settings."""
    clean = {}
    for k, v in (changes or {}).items():
        if k not in EDITABLE:
            continue
        if k == "model" and v not in MODELS:
            raise ValueError(f"Unknown model: {v}")
        if k == "effort" and v not in EFFORTS:
            raise ValueError(f"Effort must be one of {', '.join(EFFORTS)}")
        if k == "theme" and v not in THEMES:
            raise ValueError("Theme must be light, dark or auto")
        if k == "coding_env" and v not in CODING_ENVS:
            raise ValueError("coding_env must be mixed, termux or laptop")
        if k == "pass_mark":
            v = max(40, min(100, int(v)))
        if k == "quiz_questions":
            v = max(3, min(10, int(v)))
        if k == "history_messages":
            v = max(6, min(60, int(v)))
        if k == "auto_resume":
            v = bool(v)
        clean[k] = v
    with _lock:
        cur = _read(SETTINGS_FILE)
        cur.update(clean)
        security.write_atomic(SETTINGS_FILE, json.dumps(cur, indent=2))
    return settings()


def secret(name):
    """A saved secret in plain text ('' if none or unreadable)."""
    raw = _read(SECRETS_FILE).get(name, "")
    try:
        return security.unprotect(raw)
    except security.SecretError:
        return ""


def set_secret(name, value):
    with _lock:
        cur = _read(SECRETS_FILE)
        if value:
            cur[name] = security.protect(value)
        else:
            cur.pop(name, None)
        security.write_atomic(SECRETS_FILE, json.dumps(cur, indent=2))
