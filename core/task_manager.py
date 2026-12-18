"""Input import, the CSV task queue, and result upserts."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from contextlib import ExitStack
from datetime import datetime, timezone
from urllib.parse import urlparse

from config import settings
from core import csv_storage as store

# Task statuses
QUEUED, RUNNING, PAUSED, COMPLETED, PARTIAL, FAILED = "queued", "running", "paused", "completed", "partial", "failed"
STATUSES = [QUEUED, RUNNING, PAUSED, COMPLETED, PARTIAL, FAILED]
METHODS = ("youtube", "direct_search", "linkedin")

_YT_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com"}
_CHANNEL_PATH = re.compile(r"^/(@[^/\s]+|channel/UC[\w-]{10,}|c/[^/\s]+|user/[^/\s]+)(?:/|$)", re.I)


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
    try:
        parsed = urlparse(url)
    except ValueError:
        return None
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
    return "cr_" + hashlib.sha1(normalized_url.encode("utf-8")).hexdigest()[:10]


# ---------------------------------------------------------------- import

def _read_creator_rows(text: str):
    reader = csv.reader(io.StringIO(text.removeprefix("\ufeff"), newline=""), strict=True)
    try:
        def numbered():
            while True:
                line = reader.line_num + 1
                cells = next(reader, None)
                if cells is None:
                    break
                yield line, cells
        yield from _map_creator_rows(numbered())
    except csv.Error as exc:
        raise ValueError(f"The CSV could not be read near line {reader.line_num}. Check the commas and quotation marks.") from exc


def _map_creator_rows(numbered, sheet=""):
    aliases = {"creator_name": "name", "youtube_link": "youtube_url"}
    rows = ((line, [str(cell).strip() if cell is not None else "" for cell in cells]) for line, cells in numbered)
    rows = ((line, cells) for line, cells in rows if any(cells))
    header = next(rows, None)
    if header is None and sheet:
        return
    keys = [re.sub(r"\s+", "_", cell.casefold()) for cell in header[1]] if header else []
    headers = [aliases.get(key, key) for key in keys]
    location = f" in worksheet '{sheet}'" if sheet else ""
    missing = [label for key, label in (("name", "Creator Name"), ("youtube_url", "YouTube Link")) if key not in headers]
    if missing:
        raise ValueError(f"Missing required columns{location}. Add {' and '.join(missing)}. Use the sample CSV to check the format.")
    if len({name for name in headers if name}) != sum(bool(name) for name in headers):
        raise ValueError(f"Remove repeated column headers{location}.")
    for line, cells in rows:
        yield line, dict(zip(headers, cells)), any(cells[len(headers):]), sheet


def import_csv_text(text: str) -> dict:
    return _import_creators(list(_read_creator_rows(text)))


def import_excel(content: bytes, *, legacy=False) -> dict:
    """Read used cells across the workbook before writing any creator records."""
    if legacy:
        import xlrd
        try:
            book = xlrd.open_workbook(file_contents=content)
        except (xlrd.XLRDError, OSError, ValueError) as exc:
            raise ValueError("Could not read this .xls workbook. Save it as .xlsx and try again.") from exc
        try:
            rows = [row for sheet in book.sheets()
                    for row in _map_creator_rows(((i + 1, sheet.row_values(i)) for i in range(sheet.nrows)), sheet.name)]
        finally:
            book.release_resources()
    else:
        from zipfile import BadZipFile, ZipFile
        from openpyxl import load_workbook
        from openpyxl.utils.exceptions import InvalidFileException
        from xml.etree.ElementTree import ParseError

        try:
            with ZipFile(io.BytesIO(content)) as archive:
                if sum(item.file_size for item in archive.infolist()) > 128 * 1024 * 1024:
                    raise ValueError("The expanded workbook exceeds 128 MB. Split it into smaller files.")
            book = load_workbook(io.BytesIO(content), read_only=True, data_only=True, keep_links=False)
        except (BadZipFile, InvalidFileException, KeyError, OSError, ParseError) as exc:
            raise ValueError("Could not read this Excel workbook. Save it as .xlsx and try again.") from exc
        try:
            rows = []
            for sheet in book.worksheets:
                sheet.reset_dimensions()
                rows.extend(_map_creator_rows(enumerate(sheet.iter_rows(values_only=True), 1), sheet.title))
        except ParseError as exc:
            raise ValueError("A worksheet contains invalid Excel data.") from exc
        finally:
            book.close()
    return _import_creators(rows)


def _import_creators(rows) -> dict:
    """Merge creators and tasks, deduplicated by normalized channel URL and ID."""
    summary = {"added": 0, "duplicates": 0, "invalid": 0, "invalid_rows": []}
    with store.locked():
        inputs = store.read_rows("input")
        tasks = store.read_rows("tasks")
        known_urls = {(normalize_youtube_url(r["youtube_url"]) or r["youtube_url"]): r["creator_id"] for r in inputs}
        known_ids = {r["creator_id"] for r in inputs}
        tasked = {t["creator_id"] for t in tasks}

        original_task_count = len(tasks)
        for line_no, row, extra_cells, sheet in rows:
            name, url = row.get("name", ""), row.get("youtube_url", "")
            supplied_id = row.get("creator_id", "")
            norm = normalize_youtube_url(url)
            issues = []
            if extra_cells:
                issues.append("Remove extra columns or quote any values that contain commas.")
            if not name:
                issues.append("Enter a creator name.")
            if not norm:
                issues.append("Enter a YouTube channel link, such as https://www.youtube.com/@handle.")
            if supplied_id and not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", supplied_id):
                issues.append("Use letters, digits, underscores, or hyphens for the optional creator ID.")
            if issues:
                summary["invalid"] += 1
                summary["invalid_rows"].append({"line": line_no, "name": name, "youtube_url": url,
                                                "reason": " ".join(issues), "sheet": sheet})
                continue
            creator_id = known_urls.get(norm) or supplied_id or make_creator_id(norm)
            if creator_id in known_ids:
                summary["duplicates"] += 1
            else:
                inputs.append({"creator_id": creator_id, "name": name, "youtube_url": norm})
                known_urls[norm] = creator_id
                known_ids.add(creator_id)
                summary["added"] += 1
            if creator_id not in tasked:
                tasks.append(_new_task(creator_id))
                tasked.add(creator_id)

        if summary["added"]:
            store.write_rows("input", inputs)
        if len(tasks) != original_task_count:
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
    ids = [t["task_id"] for t in store.read_rows("tasks")
           if t["status"] in {QUEUED, PAUSED} or (include_failed and _retryable(t))]
    return ids[:limit] if limit else ids


def _retryable(task: dict) -> bool:
    return task["status"] == FAILED and int(task["attempts"] or 0) < settings.max_attempts


def review_issues(task: dict) -> list[dict]:
    raw = task.get("review_issues")
    if raw:
        try:
            issues = json.loads(raw)
            if isinstance(issues, list):
                return [issue for issue in issues if isinstance(issue, dict)
                        and isinstance(issue.get("method"), str) and isinstance(issue.get("message"), str)]
        except ValueError:
            pass
    if task.get("status") == FAILED:
        message = task.get("error") or "The previous discovery attempt failed."
        method = task.get("current_step", "").split(":", 1)[0]
        if method not in {"youtube", "direct_search", "linkedin"}:
            method = "youtube" if message.casefold().startswith("youtube") else "discovery"
        return [{"method": method, "message": message}]
    return []


def pending_review(task: dict) -> list[dict]:
    if task.get("reviewed_at") or task.get("status") not in {COMPLETED, PARTIAL, FAILED}:
        return []
    return review_issues(task)


def source_status(task: dict) -> dict:
    try:
        parsed = json.loads(task.get("source_status") or "{}")
        if isinstance(parsed, dict):
            return parsed
    except ValueError:
        pass
    return {}


def assign_profile(task_ids: set[str], profile_id: str) -> None:
    def update(rows):
        if not task_ids.issubset({row["task_id"] for row in rows}):
            raise ValueError("One or more creators are unavailable.")
        for task in rows:
            if task["task_id"] in task_ids:
                task["preferred_profile"] = profile_id
        return rows
    store.update_rows("tasks", update)


def delete_creators(task_ids: set[str]) -> int:
    """Remove the selected creators and their Discovery data."""
    from discovery.common import evidence_path

    with store.locked(), ExitStack() as rollback:
        tasks = store.read_rows("tasks")
        selected = [task for task in tasks if task["task_id"] in task_ids]
        if not selected or len(selected) != len(task_ids):
            raise ValueError("The creator selection changed. Refresh the list and select the creators again.")
        if any(task["status"] == RUNNING for task in selected):
            raise RuntimeError("Wait for the selected creators to finish discovery before deleting them.")
        creator_ids = {task["creator_id"] for task in selected}

        raw_dir = settings.raw_dir.resolve()
        legacy_names = {evidence_path(cid, method).name for cid in creator_ids
                        if re.fullmatch(r"[A-Za-z0-9_-]{1,128}", cid) for method in METHODS}
        for path in raw_dir.iterdir() if raw_dir.is_dir() else ():
            if path.name not in legacy_names:
                continue
            if path.is_symlink() or path.resolve().parent != raw_dir:
                raise ValueError("A legacy evidence file is outside the expected folder.")
            previous = path.read_bytes()
            path.unlink()
            rollback.callback(path.write_bytes, previous)

        for table in ("results", "evidence", "tasks", "input"):
            rows = tasks if table == "tasks" else store.read_rows(table)
            remaining = [row for row in rows if row["creator_id"] not in creator_ids]
            if len(remaining) != len(rows):
                store.write_rows(table, remaining)
                rollback.callback(store.write_rows, table, rows)
        rollback.pop_all()
        return len(selected)


def resolve_source(task_id: str, method: str, *, email="", verification=None, url="") -> None:
    """Save a manual outcome and close that source, leaving other reviews open."""
    with store.locked():
        task = get_task(task_id)
        issues = pending_review(task) if task else []
        remaining = [issue for issue in issues if issue["method"] != method]
        if len(remaining) == len(issues):
            raise ValueError("This source is no longer waiting for review.")
        if email:
            upsert_result(task["creator_id"], email, f"manual_{method}", url, "unconfirmed", verification=verification)
        sources = source_status(task)
        previous = sources.get(method, {})
        sources[method] = {"status": "completed", "emails": max(previous.get("emails", 0), int(bool(email))),
                           "manual": True}
        update_task(task_id, status=PARTIAL if remaining else COMPLETED, reviewed_at="" if remaining else now_iso(),
                    error="; ".join(issue["message"] for issue in remaining), review_issues=json.dumps(remaining),
                    source_status=json.dumps(sources))

def mark_reviewed(task_id: str, updated_at: str) -> None:
    def fix(rows):
        for task in rows:
            if task["task_id"] != task_id:
                continue
            if task["updated_at"] != updated_at or not pending_review(task):
                raise ValueError("This review item changed. Refresh the page and check the current record.")
            task["reviewed_at"] = now_iso()
            return rows
        raise ValueError("Creator task not found.")

    store.update_rows("tasks", fix)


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
                t["review_issues"] = json.dumps(review_issues(t))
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
    c["retryable"] = sum(_retryable(t) for t in rows)
    c["review"] = sum(bool(pending_review(t)) for t in rows)
    return c


# ---------------------------------------------------------------- results

def normalize_email(email: str) -> str:
    return (email or "").strip().strip(".,;:<>()[]\"'").lower()


def upsert_result(creator_id: str, email: str, source: str, source_url: str,
                  identity_status: str, inferred: bool = False, notes: str = "", verification: dict | None = None) -> bool:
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
                if verification:
                    r.update(verification_status=verification["verification_status"], checked_at=verification["checked_at"])
                return rows
        rows.append({"creator_id": creator_id, "email": email, "source": source,
                     "source_url": source_url, "inferred": "true" if inferred else "false",
                     "identity_status": identity_status, "verification_status": "pending",
                     "delivery_status": "not_sent", "gmail_message_id": "", "checked_at": "",
                     "notes": notes})
        if verification:
            rows[-1].update(verification_status=verification["verification_status"], checked_at=verification["checked_at"])
        created = True
        return rows

    store.update_rows("results", fix)
    return created
