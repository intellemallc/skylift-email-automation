"""Input import, the CSV task queue, and result upserts."""
from __future__ import annotations

import csv
import hashlib
import io
import re
from datetime import datetime, timezone
from urllib.parse import urlparse

from config import settings
from core import csv_storage as store

# Task statuses
QUEUED, RUNNING, PAUSED, COMPLETED, FAILED = "queued", "running", "paused", "completed", "failed"
STATUSES = [QUEUED, RUNNING, PAUSED, COMPLETED, FAILED]

_YT_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com"}
_CHANNEL_PATH = re.compile(r"^/(@[^/]+|channel/UC[\w-]{10,}|c/[^/]+|user/[^/]+)", re.I)


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


# ---------------------------------------------------------------- URLs & ids

def normalize_youtube_url(url: str) -> str | None:
    """Return the canonical channel root URL, or None if it is not a channel URL.

    Accepts @handle, /channel/UC..., /c/name and /user/name forms, with or without
    scheme, trailing tabs (/videos, /about ...) or query strings.
    """
    url = (url or "").strip()
    if not url:
        return None
    if url.startswith("@"):
        url = "https://www.youtube.com/" + url
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    parsed = urlparse(url)
    if parsed.netloc.lower() not in _YT_HOSTS:
        return None
    m = _CHANNEL_PATH.match(parsed.path)
    if not m:
        return None
    part = m.group(1)
    if part.lower().startswith("channel/"):
        part = "channel/" + part.split("/", 1)[1]  # channel ids are case sensitive
    elif part.startswith("@"):
        part = part.lower()  # handles are case-insensitive
    return f"https://www.youtube.com/{part}"


def make_creator_id(normalized_url: str) -> str:
    return "cr_" + hashlib.sha1(normalized_url.lower().encode("utf-8")).hexdigest()[:10]


# ---------------------------------------------------------------- import

def import_csv_text(text: str) -> dict:
    """Merge uploaded CSV text into input.csv and create one task per new creator.

    Required columns: name, youtube_url (creator_id optional). Re-uploading the
    same channel never creates a duplicate creator or task.
    """
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    headers = [h.strip().lower() for h in (reader.fieldnames or [])]
    if "youtube_url" not in headers or "name" not in headers:
        raise ValueError("CSV needs the columns name and youtube_url (creator_id is optional).")

    summary = {"added": 0, "duplicates": 0, "invalid": 0, "invalid_rows": []}
    with store.locked():
        inputs = store.read_rows("input")
        tasks = store.read_rows("tasks")
        known_urls = {normalize_youtube_url(r["youtube_url"]) or r["youtube_url"] for r in inputs}
        known_ids = {r["creator_id"] for r in inputs}
        tasked = {t["creator_id"] for t in tasks}

        for line_no, raw in enumerate(reader, start=2):
            row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()}
            name, url = row.get("name", ""), row.get("youtube_url", "")
            if not name and not url:
                continue
            norm = normalize_youtube_url(url)
            if not norm:
                summary["invalid"] += 1
                summary["invalid_rows"].append({"line": line_no, "name": name, "youtube_url": url,
                                                "reason": "not a YouTube channel URL"})
                continue
            if norm in known_urls:
                summary["duplicates"] += 1
                continue
            creator_id = row.get("creator_id") or make_creator_id(norm)
            if creator_id in known_ids:
                summary["duplicates"] += 1
                continue
            inputs.append({"creator_id": creator_id, "name": name, "youtube_url": norm})
            known_urls.add(norm)
            known_ids.add(creator_id)
            if creator_id not in tasked:
                tasks.append(_new_task(creator_id))
                tasked.add(creator_id)
            summary["added"] += 1

        store.write_rows("input", inputs)
        store.write_rows("tasks", tasks)
    return summary


def add_creator(name: str, youtube_url: str) -> dict:
    """Add one creator typed in by the operator. Re-adding the same channel reuses its task.

    Returns {"added": bool, "creator_id", "task_id", "name", "status"}.
    """
    name = (name or "").strip()
    norm = normalize_youtube_url(youtube_url)
    if not name:
        raise ValueError("Enter the creator's name.")
    if not norm:
        raise ValueError("That isn't a YouTube channel link. Use one like https://www.youtube.com/@handle")
    with store.locked():
        inputs = store.read_rows("input")
        tasks = store.read_rows("tasks")
        existing = next((r for r in inputs
                         if (normalize_youtube_url(r["youtube_url"]) or r["youtube_url"]) == norm), None)
        added = existing is None
        if added:
            creator_id = make_creator_id(norm)
            inputs.append({"creator_id": creator_id, "name": name, "youtube_url": norm})
            store.write_rows("input", inputs)
        else:
            creator_id, name = existing["creator_id"], existing["name"]
        task = next((t for t in tasks if t["creator_id"] == creator_id), None)
        if task is None:
            task = _new_task(creator_id)
            tasks.append(task)
            store.write_rows("tasks", tasks)
    return {"added": added, "creator_id": creator_id, "task_id": task["task_id"], "name": name,
            "status": task["status"]}


def _new_task(creator_id: str) -> dict:
    return {"task_id": "t_" + creator_id.removeprefix("cr_"), "creator_id": creator_id,
            "status": QUEUED, "assigned_profile": "", "current_step": "", "attempts": "0",
            "updated_at": now_iso(), "error": ""}


# ---------------------------------------------------------------- queue

def recover_interrupted() -> int:
    """On startup: tasks left 'running' by a crash go back to the queue."""
    count = 0

    def fix(rows):
        nonlocal count
        for t in rows:
            if t["status"] == RUNNING:
                t.update(status=QUEUED, current_step=f"interrupted at {t['current_step'] or 'start'}",
                         updated_at=now_iso())
                count += 1
        return rows

    store.update_rows("tasks", fix)
    return count


def runnable_task_ids(include_failed: bool = False, limit: int | None = None) -> list[str]:
    wanted = {QUEUED, PAUSED} | ({FAILED} if include_failed else set())
    ids = []
    for t in store.read_rows("tasks"):
        if t["status"] not in wanted:
            continue
        if t["status"] == FAILED and int(t["attempts"] or 0) >= settings.max_attempts:
            continue
        ids.append(t["task_id"])
    return ids[:limit] if limit else ids


def update_task(task_id: str, **fields) -> dict | None:
    found = None

    def fix(rows):
        nonlocal found
        for t in rows:
            if t["task_id"] == task_id:
                t.update({k: ("" if v is None else str(v)) for k, v in fields.items()})
                t["updated_at"] = now_iso()
                found = dict(t)
        return rows

    store.update_rows("tasks", fix)
    return found


def requeue(task_ids: list[str] | None = None, statuses: set[str] | None = None) -> int:
    """Put tasks back in the queue (by id, or every task in the given statuses)."""
    count = 0

    def fix(rows):
        nonlocal count
        for t in rows:
            if t["status"] == RUNNING:
                continue
            by_id = bool(task_ids) and t["task_id"] in task_ids
            if by_id or (statuses and t["status"] in statuses):
                t.update(status=QUEUED, error="", updated_at=now_iso())
                if by_id:
                    t["attempts"] = "0"  # explicit operator retry resets the attempt budget
                count += 1
        return rows

    store.update_rows("tasks", fix)
    return count


def get_task(task_id: str) -> dict | None:
    return next((t for t in store.read_rows("tasks") if t["task_id"] == task_id), None)


def get_creator(creator_id: str) -> dict | None:
    return next((r for r in store.read_rows("input") if r["creator_id"] == creator_id), None)


def counts() -> dict:
    c = {s: 0 for s in STATUSES}
    rows = store.read_rows("tasks")
    for t in rows:
        c[t["status"]] = c.get(t["status"], 0) + 1
    c["total"] = len(rows)
    return c


# ---------------------------------------------------------------- results

def normalize_email(email: str) -> str:
    return (email or "").strip().strip(".,;:<>()[]\"'").lower()


def upsert_result(creator_id: str, email: str, source: str, source_url: str,
                  identity_status: str, inferred: bool = False, notes: str = "") -> bool:
    """Insert or merge one result row per creator_id + normalized email.

    Returns True when a new email row was created.
    """
    email = normalize_email(email)
    created = False

    def merge(existing: str, new: str) -> str:
        parts = [p for p in existing.split(";") if p]
        if new and new not in parts:
            parts.append(new)
        return ";".join(parts)

    def fix(rows):
        nonlocal created
        for r in rows:
            if r["creator_id"] == creator_id and r["email"] == email:
                r["source"] = merge(r["source"], source)
                r["source_url"] = merge(r["source_url"], source_url)
                r["notes"] = merge(r["notes"], notes)
                return rows
        rows.append({"creator_id": creator_id, "email": email, "source": source,
                     "source_url": source_url, "inferred": "true" if inferred else "false",
                     "identity_status": identity_status, "verification_status": "pending",
                     "delivery_status": "not_sent", "gmail_message_id": "", "checked_at": "",
                     "approved": "false", "notes": notes})
        created = True
        return rows

    store.update_rows("results", fix)
    return created
