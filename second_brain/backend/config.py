"""Konfiguracja aplikacji Second Brain.

Źródła konfiguracji (od najsłabszego do najsilniejszego):
1. wartości domyślne w tym pliku,
2. plik JSON (~/.second-brain/config.json),
3. zmienne środowiskowe SECOND_BRAIN_*.

Klucz API nigdy nie jest zwracany do UI w postaci jawnej (patrz `public_dict`).
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

DEFAULT_HOME = Path(os.environ.get("SECOND_BRAIN_HOME", Path.home() / ".second-brain"))

# Presety providerów. "offline" pozwala uruchomić aplikację bez żadnego modelu –
# odpowiedzi budowane są deterministycznie z pamięci (przydatne w testach i demo).
PROVIDER_PRESETS = {
    "local": {"base_url": "http://127.0.0.1:11434/v1", "chat_model": "llama3.1", "embed_model": "nomic-embed-text"},
    "lmstudio": {"base_url": "http://127.0.0.1:1234/v1", "chat_model": "",
                 "embed_model": "text-embedding-nomic-embed-text-v1.5"},
    "proxy": {"base_url": "http://127.0.0.1:4000/v1", "chat_model": "gpt-4o-mini", "embed_model": "text-embedding-3-small"},
    "offline": {"base_url": "", "chat_model": "offline", "embed_model": "hash"},
}


@dataclass
class Config:
    # --- LLM ---
    provider: str = "offline"          # local | proxy | offline
    base_url: str = ""                 # endpoint zgodny z OpenAI (/chat/completions, /embeddings)
    api_key: str = ""
    chat_model: str = "offline"
    embed_model: str = "hash"
    embed_dim: int = 256               # wymiar wektora; zmiana wymaga reindeksacji
    temperature: float = 0.3
    timeout: float = 120.0

    # --- pamięć ---
    recall_top_k: int = 8              # ile wspomnień trafia do promptu
    history_turns: int = 8             # ile ostatnich wiadomości epizodu idzie do modelu
    summarize_after: int = 20          # po ilu wiadomościach domykamy epizod podsumowaniem
    ask_questions: bool = True         # czy asystent sam dopytuje o braki w pamięci
    max_questions_per_turn: int = 1

    # --- runtime ---
    home: Path = field(default=DEFAULT_HOME)
    host: str = "127.0.0.1"
    port: int = 8765

    @property
    def db_path(self) -> Path:
        override = os.environ.get("SECOND_BRAIN_DB")
        return Path(override) if override else self.home / "memory.db"

    @property
    def config_path(self) -> Path:
        return self.home / "config.json"

    def public_dict(self) -> dict:
        """Wersja bezpieczna do wysłania do UI – bez jawnego klucza API."""
        data = {k: v for k, v in asdict(self).items() if k != "home"}
        data["api_key"] = "***" if self.api_key else ""
        data["has_api_key"] = bool(self.api_key)
        data["db_path"] = str(self.db_path)
        return data


#: pola, które użytkownik może zmienić z poziomu panelu Ustawienia
EDITABLE_FIELDS = {
    "provider", "base_url", "api_key", "chat_model", "embed_model", "embed_dim",
    "temperature", "timeout", "recall_top_k", "history_turns", "summarize_after",
    "ask_questions", "max_questions_per_turn",
}

_ENV_PREFIX = "SECOND_BRAIN_"


def _coerce(field_name: str, value):
    hints = {f.name: f.type for f in Config.__dataclass_fields__.values()}
    target = hints.get(field_name)
    if target in ("int", int):
        return int(value)
    if target in ("float", float):
        return float(value)
    if target in ("bool", bool):
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on", "tak"}
        return bool(value)
    return value


def load_config(home: Path | None = None) -> Config:
    home = Path(home) if home else DEFAULT_HOME
    cfg = Config(home=home)

    path = home / "config.json"
    if path.exists():
        try:
            stored = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            stored = {}
        updates = {k: _coerce(k, v) for k, v in stored.items() if k in EDITABLE_FIELDS}
        cfg = replace(cfg, **updates)

    env_updates = {}
    for name in EDITABLE_FIELDS:
        raw = os.environ.get(_ENV_PREFIX + name.upper())
        if raw is not None:
            env_updates[name] = _coerce(name, raw)
    if env_updates:
        cfg = replace(cfg, **env_updates)

    return cfg


def save_config(cfg: Config, updates: dict) -> Config:
    """Zapisuje zmiany do pliku JSON i zwraca nową konfigurację."""
    clean = {k: _coerce(k, v) for k, v in updates.items() if k in EDITABLE_FIELDS}

    # "***" oznacza "nie zmieniaj klucza" – UI nigdy nie dostaje go w jawnej postaci
    if clean.get("api_key") == "***":
        clean.pop("api_key")

    # zmiana providera bez podanego endpointu -> weź preset
    provider = clean.get("provider")
    if provider in PROVIDER_PRESETS and not clean.get("base_url"):
        preset = PROVIDER_PRESETS[provider]
        clean.setdefault("base_url", preset["base_url"])
        if cfg.provider != provider:
            clean.setdefault("chat_model", preset["chat_model"])
            clean.setdefault("embed_model", preset["embed_model"])

    new_cfg = replace(cfg, **clean)
    new_cfg.home.mkdir(parents=True, exist_ok=True)
    persisted = {k: v for k, v in asdict(new_cfg).items() if k in EDITABLE_FIELDS}
    new_cfg.config_path.write_text(json.dumps(persisted, indent=2, ensure_ascii=False), encoding="utf-8")
    return new_cfg
