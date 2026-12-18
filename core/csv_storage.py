"""CSV storage for workflow data, settings and observability records.

All reads and writes go through one process-wide lock, and tasks.csv /
results.csv are rewritten atomically (temp file + os.replace) so a crash or a
concurrent reader never sees a half-written file.
"""
from __future__ import annotations

import csv
import io
import os
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterable

from config import settings

SCHEMAS: dict[str, list[str]] = {
    "settings": ["key", "value"],
    "profiles": ["profile_id", "name", "created_at", "session_check"],
    "runs": ["run_id", "profile_id", "started_at", "finished_at", "status", "task_count", "processed", "failed", "duration_ms"],
    "events": ["event_id", "timestamp", "run_id", "profile_id", "task_id", "creator_id", "attempt", "method", "step", "level", "message"],
    "timings": ["timing_id", "timestamp", "run_id", "profile_id", "task_id", "creator_id", "attempt", "method", "step", "kind", "status", "duration_ms", "detail"],
    "model_requests": ["request_id", "timestamp", "run_id", "profile_id", "task_id", "creator_id", "attempt", "image_file", "object", "model", "endpoint", "prompt", "response", "status", "duration_ms", "error"],
    "evidence": ["creator_id", "method", "updated_at", "payload"],
    "input": ["creator_id", "name", "youtube_url"],
    "tasks": ["task_id", "creator_id", "status", "assigned_profile", "current_step",
              "attempts", "updated_at", "error", "review_issues", "reviewed_at", "preferred_profile", "source_status"],
    "usage": ["timestamp", "task_id", "profile_id", "provider", "event", "searches",
              "credits_used", "remaining_credits", "cost_usd"],
    # Emails page: addresses the operator manages, their checks and Gmail delivery tracking.
    "emails": ["email", "creator_id", "name", "added_at", "format_ok", "domain_status", "flags",
               "verification_status", "subject", "gmail_message_id", "gmail_thread_id",
               "sent_at", "delivery_status", "bounce_code", "bounce_reason", "checked_at", "removed_at",
               "automatic_outreach_status", "automatic_outreach_reason"],
    "results": ["creator_id", "email", "source", "source_url", "inferred", "identity_status",
                "verification_status", "delivery_status", "gmail_message_id", "checked_at",
                "notes"],
}

_lock = threading.RLock()


def path_for(name: str) -> Path:
    if name not in SCHEMAS:
        raise KeyError(f"Unknown CSV file: {name}")
    return settings.data_dir / f"{name}.csv"


def ensure_files() -> None:
    """Create data/ and any missing CSV with its header row."""
    with _lock:
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        settings.raw_dir.mkdir(parents=True, exist_ok=True)
        for name, fields in SCHEMAS.items():
            p = path_for(name)
            if not p.exists() or p.stat().st_size == 0:
                _atomic_write(p, fields, [])


@contextmanager
def locked():
    """Hold the storage lock across a read-modify-write sequence."""
    with _lock:
        yield


def read_rows(name: str) -> list[dict[str, str]]:
    fields = SCHEMAS[name]
    with _lock:
        p = path_for(name)
        if not p.exists():
            return []
        with p.open("r", encoding="utf-8-sig", newline="") as f:
            rows = []
            for row in csv.DictReader(f):
                rows.append({k: (row.get(k) or "") for k in fields})
            return rows


def write_rows(name: str, rows: Iterable[dict]) -> None:
    with _lock:
        _atomic_write(path_for(name), SCHEMAS[name], rows)


def append_row(name: str, row: dict) -> None:
    fields = SCHEMAS[name]
    with _lock:
        p = path_for(name)
        new_file = not p.exists() or p.stat().st_size == 0
        with p.open("a", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
            if new_file:
                w.writeheader()
            w.writerow({k: _clean(row.get(k, "")) for k in fields})


def update_rows(name: str, fn: Callable[[list[dict[str, str]]], list[dict[str, str]]]) -> list[dict[str, str]]:
    """Read all rows, let `fn` return the new list, write it back atomically."""
    with _lock:
        rows = fn(read_rows(name))
        write_rows(name, rows)
        return rows


def to_csv_text(name: str, rows: Iterable[dict] | None = None) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=SCHEMAS[name], extrasaction="ignore")
    w.writeheader()
    for row in read_rows(name) if rows is None else rows:
        w.writerow(row)
    return buf.getvalue()


def _clean(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _atomic_write(path: Path, fields: list[str], rows: Iterable[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.stem}-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
            w.writeheader()
            for row in rows:
                w.writerow({k: _clean(row.get(k, "")) for k in fields})
        # On Windows os.replace fails while another program (e.g. Excel) has the file open.
        for attempt in range(10):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 9:
                    raise PermissionError(
                        f"Cannot write {path.name}: it is open in another program (close Excel?)")
                time.sleep(0.3)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
