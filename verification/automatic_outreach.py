"""Hand eligible addresses from one completed Discovery run to Gmail."""
from __future__ import annotations

import json

from core import csv_storage as store, observability as obs, task_manager as tm
from discovery import email_guessing
from verification import email_verifier as verifier, gmail_monitor as gmail


def send_for_tasks(task_ids: set[str], enqueue) -> None:
    finished = {task["creator_id"]: task for task in store.read_rows("tasks")
                if task["task_id"] in task_ids and task["status"] in {tm.COMPLETED, tm.PARTIAL}}
    if not finished:
        return

    results = store.read_rows("results")
    recipients: dict[str, str] = {}
    for result in results:
        if result["creator_id"] in finished:
            email = tm.normalize_email(result["email"])
            if verifier.EMAIL_FORMAT.fullmatch(email):
                recipients.setdefault(email, result["creator_id"])

    for row in store.read_rows("evidence"):
        cid = row["creator_id"]
        if row["method"] != email_guessing.METHOD or cid not in finished:
            continue
        source = tm.source_status(finished[cid]).get(email_guessing.METHOD, {})
        if source.get("status") != "completed":
            continue
        for value in json.loads(row["payload"]).get("emails", []):
            email = tm.normalize_email(value)
            if verifier.EMAIL_FORMAT.fullmatch(email):
                recipients.setdefault(email, cid)

    if not recipients:
        return

    verifier.enroll_discovery_recipients(recipients, results)
    conflicts = {row["email"]: ("skipped", "This address is linked to another creator in Outreach.")
                 for row in store.read_rows("emails") if row["email"] in recipients and row["creator_id"]
                 and row["creator_id"] != recipients[row["email"]]}
    verifier.record_automatic_outreach(conflicts)
    candidates = [email for email in recipients if email not in conflicts]
    if not candidates:
        obs.event("Automatic outreach skipped addresses linked to another creator.", "warn",
                  method="gmail", step="auto_outreach")
        return
    try:
        template = gmail.load_template(require_saved=True)
        plan = enqueue(template["subject"], template["body"], candidates)
    except (RuntimeError, ValueError) as exc:
        reason = obs.redact(exc)
        verifier.record_automatic_outreach({email: ("skipped", reason) for email in candidates})
        obs.event(f"Automatic outreach skipped: {reason}", "warn", method="gmail", step="auto_outreach")
        return
    obs.event(f"Automatic outreach queued {len(plan['send'])} email(s), skipped {len(plan['skipped']) + len(conflicts)}.",
              method="gmail", step="auto_outreach")
