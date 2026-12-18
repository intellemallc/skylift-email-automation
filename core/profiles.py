"""Named local browser profiles with session metadata stored in CSV."""
from __future__ import annotations

import json
import re

from config import settings
from core import csv_storage as store, ui_settings
from core.observability import timestamp


def validate(profile_id: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", profile_id or ""):
        raise ValueError("Profile ID must contain 1–64 letters, numbers, underscores or hyphens.")
    return profile_id


def list_profiles() -> list[dict]:
    recorded = {row["profile_id"]: row for row in store.read_rows("profiles")}
    if settings.profiles_dir.exists():
        for folder in settings.profiles_dir.iterdir():
            if folder.is_dir() and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", folder.name):
                recorded.setdefault(folder.name, {"profile_id": folder.name, "name": folder.name,
                                                   "created_at": "", "session_check": ""})
    recorded.setdefault(settings.profile_id, {"profile_id": settings.profile_id, "name": settings.profile_id,
                                               "created_at": "", "session_check": ""})
    return sorted(recorded.values(), key=lambda row: row["profile_id"])


def create(profile_id: str, name: str) -> dict:
    validate(profile_id)
    with store.locked():
        rows = list_profiles()
        if any(row["profile_id"].casefold() == profile_id.casefold() for row in rows):
            raise ValueError("A profile with that ID already exists.")
        try:
            (settings.profiles_dir / profile_id).mkdir(parents=True)
        except FileExistsError:
            raise ValueError("A profile folder with that ID already exists.") from None
        row = {"profile_id": profile_id, "name": name.strip() or profile_id,
               "created_at": timestamp(), "session_check": ""}
        store.write_rows("profiles", rows + [row])
    return row


def display_name(profile_id: str) -> str:
    return next((row["name"] or profile_id for row in store.read_rows("profiles")
                 if row["profile_id"] == profile_id), profile_id)


def require_known(profile_id: str) -> str:
    validate(profile_id)
    if profile_id not in {row["profile_id"] for row in list_profiles()}:
        raise ValueError("Unknown profile.")
    return profile_id


def activate(profile_id: str) -> None:
    require_known(profile_id)
    ui_settings.save(active_profile=profile_id)
    object.__setattr__(settings, "profile_id", profile_id)


def load_session(profile_id: str | None = None) -> dict | None:
    row = next((r for r in list_profiles() if r["profile_id"] == (profile_id or settings.profile_id)), None)
    if row and row.get("session_check"):
        try:
            return json.loads(row["session_check"])
        except ValueError:
            pass
    return None


def save_session(result: dict) -> None:
    with store.locked():
        rows = list_profiles()
        for row in rows:
            if row["profile_id"] == settings.profile_id:
                row["session_check"] = json.dumps(result)
        store.write_rows("profiles", rows)
