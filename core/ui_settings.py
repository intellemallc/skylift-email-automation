"""Settings changed from the dashboard (override .env until changed again)."""
from __future__ import annotations

import json

from config import settings

SEARCH_CHOICES = ["google", "exa", "google,exa", "exa,google", "off"]


def _path():
    return settings.data_dir / "ui_settings.json"


def load() -> dict:
    try:
        return json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save(**changes) -> dict:
    data = load()
    data.update(changes)
    _path().parent.mkdir(parents=True, exist_ok=True)
    _path().write_text(json.dumps(data, indent=2), encoding="utf-8")
    return data


def search_engine() -> str:
    value = load().get("search_engine")
    return value if value in SEARCH_CHOICES else settings.search_engine


def set_search_engine(value: str) -> str:
    if value not in SEARCH_CHOICES:
        raise ValueError(f"search engine must be one of {', '.join(SEARCH_CHOICES)}")
    save(search_engine=value)
    return value
