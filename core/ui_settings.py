"""Settings changed from the dashboard (override .env until changed again)."""
from __future__ import annotations

import json
from urllib.parse import urlparse

from config import settings
from core import csv_storage as store

SEARCH_CHOICES = ["google", "exa", "google,exa", "exa,google", "off"]


def _path():
    return settings.data_dir / "ui_settings.json"


def load() -> dict:
    legacy = {}
    try:
        legacy = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    legacy.update({row["key"]: row["value"] for row in store.read_rows("settings")})
    return legacy


def save(**changes) -> dict:
    with store.locked():
        data = load()
        data.update(changes)
        store.write_rows("settings", [{"key": key, "value": value} for key, value in data.items()])
    return data


def search_engine() -> str:
    value = load().get("search_engine")
    return value if value in SEARCH_CHOICES else settings.search_engine


def set_search_engine(value: str) -> str:
    if value not in SEARCH_CHOICES:
        raise ValueError(f"search engine must be one of {', '.join(SEARCH_CHOICES)}")
    save(search_engine=value)
    return value


def enabled_methods() -> list[str]:
    saved = load().get("methods")
    if saved is None:
        return settings.enabled_methods
    return [name for name in ("youtube", "direct_search", "linkedin") if name in saved.split(",")]


def model_config() -> dict:
    data = load()
    return {"base_url": data.get("model_base_url") or settings.model_base_url,
            "model": data.get("model_name") or settings.model_name,
            "timeout_sec": settings.model_timeout_sec,
            "stream": settings.model_stream,
            "api_key_set": bool(settings.model_api_key and settings.model_api_key != "not-needed")}


def validate_endpoint(value: str) -> str:
    value = value.strip().rstrip("/")
    url = urlparse(value)
    if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ValueError("Use an HTTP(S) model URL without credentials, query parameters or fragments.")
    return value


def update_workflow(data: dict) -> dict:
    changes = {}
    if "search_engine" in data:
        if data["search_engine"] not in SEARCH_CHOICES:
            raise ValueError("Invalid search engine")
        changes["search_engine"] = data["search_engine"]
    if "methods" in data:
        methods = data["methods"]
        if not isinstance(methods, list) or not methods or any(m not in ("youtube", "direct_search", "linkedin") for m in methods):
            raise ValueError("Choose at least one supported discovery method.")
        changes["methods"] = ",".join(methods)
    if "model_base_url" in data:
        changes["model_base_url"] = validate_endpoint(data["model_base_url"])
    if "model_name" in data:
        value = str(data["model_name"]).strip()
        if not value:
            raise ValueError("Model name is required.")
        changes["model_name"] = value
    if "model_prompt" in data:
        value = str(data["model_prompt"]).strip()
        if "{object}" not in value:
            raise ValueError("The image prompt must include {object}.")
        changes["model_prompt"] = value
    save(**changes)
    return changes
