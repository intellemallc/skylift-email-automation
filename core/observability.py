"""Durable CSV events and monotonic latency measurements for the local workflow."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import math
import statistics
import time
from uuid import uuid4

from config import settings
from core import csv_storage as store
from core.task_manager import review_issues

_context = ContextVar("workflow_context", default={})


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def bind(**fields) -> None:
    _context.set({**_context.get(), **fields})


def context() -> dict:
    return {"profile_id": settings.profile_id, **_context.get()}


def redact(value) -> str:
    text = str(value)
    for secret in (settings.model_api_key, settings.captcha_api_key, settings.exa_api_key, settings.groq_api_key):
        if secret and secret != "not-needed":
            text = text.replace(secret, "[redacted]")
    return text


def event(message: str, level="info", **fields) -> dict:
    row = {**context(), **fields, "event_id": uuid4().hex, "timestamp": timestamp(),
           "level": level, "message": redact(message)}
    store.append_row("events", row)
    return row


def timing(method: str, step: str, started: float, *, kind="operation", status="completed", detail="", **fields) -> dict:
    row = {**context(), **fields, "timing_id": uuid4().hex, "timestamp": timestamp(),
           "method": method, "step": step, "kind": kind, "status": status,
           "duration_ms": round(max(0, time.perf_counter() - started) * 1000, 2), "detail": redact(detail)}
    store.append_row("timings", row)
    return row


@contextmanager
def span(method: str, step: str, *, kind="operation", detail=""):
    started = time.perf_counter()
    status = "completed"
    try:
        yield
    except BaseException as exc:
        status = "cancelled" if type(exc).__name__ in ("StopRun", "KeyboardInterrupt") else "failed"
        raise
    finally:
        timing(method, step, started, kind=kind, status=status, detail=detail)


def begin_run(task_ids: list[str]) -> str:
    run_id = "run_" + uuid4().hex[:12]
    bind(run_id=run_id, task_id="", creator_id="", attempt="", method="", step="")
    store.append_row("runs", {"run_id": run_id, "profile_id": context()["profile_id"],
                             "started_at": timestamp(), "status": "running", "task_count": len(task_ids)})
    return run_id


def finish_run(run_id: str, started: float, task_ids: list[str], *, stopped=False, error=False) -> None:
    tasks = [row for row in store.read_rows("tasks") if row["task_id"] in task_ids]
    failed = sum(row["status"] == "failed" for row in tasks)
    processed = sum(row["status"] in ("failed", "completed", "partial") for row in tasks)
    has_issues = any(review_issues(row) for row in tasks)
    state = "failed" if error else "stopped" if stopped else "completed_with_errors" if has_issues else "completed"
    def update(rows):
        for row in rows:
            if row["run_id"] == run_id:
                row.update(finished_at=timestamp(), status=state, processed=str(processed), failed=str(failed),
                           duration_ms=str(round((time.perf_counter() - started) * 1000, 2)))
        return rows
    store.update_rows("runs", update)


def recover() -> None:
    def update(rows):
        for row in rows:
            if row["status"] == "running":
                row.update(status="interrupted", finished_at=timestamp())
        return rows
    store.update_rows("runs", update)


def report(run_id="", task_id="", limit=150) -> dict:
    def selected(row):
        return (not run_id or row["run_id"] == run_id) and (not task_id or row.get("task_id") == task_id)
    timings = [r for r in store.read_rows("timings") if selected(r)]
    groups = {}
    for row in timings:
        key = (row["method"], row["step"], row["kind"])
        groups.setdefault(key, []).append(row)
    summary = []
    for (method, step, kind), rows in groups.items():
        values = sorted(float(row["duration_ms"]) for row in rows)
        summary.append({"method": method, "step": step, "kind": kind, "count": len(rows),
                        "failed": sum(row["status"] == "failed" for row in rows),
                        "avg_ms": round(statistics.mean(values), 2), "p50_ms": round(statistics.median(values), 2),
                        "p95_ms": values[max(0, math.ceil(len(values) * .95) - 1)],
                        "min_ms": values[0], "max_ms": values[-1], "last_ms": float(rows[-1]["duration_ms"])})
    return {"runs": store.read_rows("runs")[-100:][::-1],
            "events": [r for r in store.read_rows("events") if selected(r)][-limit:],
            "timings": timings[-limit:][::-1], "summary": summary,
            "model_requests": [r for r in store.read_rows("model_requests") if selected(r)][-30:][::-1]}
