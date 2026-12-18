"""Suggest business email addresses using existing creator evidence and Groq."""
from __future__ import annotations

import json
from urllib.parse import urlsplit

from openai import APIConnectionError, APIError, APIStatusError, RateLimitError

from config import settings
from core import csv_storage as store, model_service, task_manager as tm
from discovery import common
from verification.email_verifier import EMAIL_FORMAT, mailbox_key

METHOD = "email_guessing"
CONFIRMED_SOURCE = "manual_email_guess"
NO_DOMAIN = "No creator business domain was found."
NO_EMAIL = "Discovery found no email to use for guessing."
_GROQ_URL = "https://api.groq.com/openai/v1"
_MODEL = "openai/gpt-oss-20b"
_SCHEMA = {
    "name": "email_suggestions", "strict": True,
    "schema": {"type": "object", "properties": {"emails": {"type": "array", "items": {"type": "string"}}},
               "required": ["emails"], "additionalProperties": False},
}


def suggest(creator: dict, hooks) -> dict:
    """Run one request after discovery and persist suggestions outside results.csv."""
    cid = creator["creator_id"]
    known = {email for row in store.read_rows("results") if row["creator_id"] == cid
             and EMAIL_FORMAT.fullmatch(email := tm.normalize_email(row["email"]))}
    outcome = {"status": "skipped", "message": NO_EMAIL, "emails": []}
    if known:
        hooks.step("request_suggestions")
        try:
            emails = _request(creator, known)
            outcome = {"status": "completed", "message": "", "emails": emails}
        except RuntimeError as exc:
            previous = common.load_evidence(cid, METHOD) or {}
            retained = previous.get("emails", [])
            outcome = {"status": "failed", "message": str(exc), "emails": retained[:settings.email_guess_count]}
    hooks.check_stop()
    common.save_evidence(cid, METHOD, outcome)
    return outcome


def _request(creator: dict, known: set[str]) -> list[str]:
    if not settings.groq_api_key:
        raise RuntimeError("Save a Groq API key in Settings to suggest emails.")
    limit = settings.email_guess_count
    messages = [
        {"role": "system", "content": (
            "Suggest plausible public business contact address candidates for a YouTube creator. "
            "Use the supplied addresses as evidence and keep their domains. "
            "On public webmail use creator-specific names or handles, and omit generic aliases. "
            "Return only a list of distinct new email addresses, up to the requested maximum. Omit weak guesses."
        )},
        {"role": "user", "content": json.dumps({
            "creator_name": creator["name"], "youtube_link": creator["youtube_url"], "known_emails": sorted(known),
            "maximum_guesses": limit,
        }, ensure_ascii=False)},
    ]
    try:
        data = model_service.structured_text(_GROQ_URL, settings.groq_api_key, _MODEL, messages, _SCHEMA)
    except RateLimitError as exc:
        raise RuntimeError("Groq's request limit was reached. Try discovery again later.") from exc
    except APIConnectionError as exc:
        raise RuntimeError("Could not reach Groq or the request timed out.") from exc
    except APIStatusError as exc:
        if exc.status_code in {401, 403}:
            raise RuntimeError("Groq rejected the API key or model access. Check Email guessing in Settings.") from exc
        raise RuntimeError(f"Groq could not generate email suggestions (HTTP {exc.status_code}).") from exc
    except (APIError, ValueError) as exc:
        raise RuntimeError("Groq returned an incomplete or invalid email suggestion list.") from exc
    if not isinstance(data, dict) or not isinstance(data.get("emails"), list):
        raise RuntimeError("Groq returned an invalid email suggestion list.")

    emails = []
    domains = {email.rpartition("@")[2] for email in known}
    seen = {mailbox_key(email) for email in known}
    for value in data["emails"]:
        if not isinstance(value, str):
            continue
        email = tm.normalize_email(value)
        mailbox = mailbox_key(email)
        if (mailbox not in seen and EMAIL_FORMAT.fullmatch(email) and not common.is_junk(email)
                and email.rpartition("@")[2] in domains):
            seen.add(mailbox)
            emails.append(email)
            if len(emails) == limit:
                break
    return emails


def details(cid: str, discovered: set[str]) -> dict:
    record = common.load_evidence(cid, METHOD) or {}
    return {**record, "emails": [email for email in record.get("emails", []) if email not in discovered]}


def source_summary(outcome: dict) -> dict:
    message = outcome.get("message", "")
    return {"status": outcome["status"], "emails": len(outcome.get("emails", [])), "message": message,
            "reason": {NO_DOMAIN: "no_domain", NO_EMAIL: "no_email"}.get(message, "")}


def saved_summaries(creator_ids: set[str]) -> dict:
    """Read outcomes written before the fourth source had its own task status."""
    summaries = {}
    if creator_ids:
        for row in store.read_rows("evidence"):
            if row["method"] == METHOD and row["creator_id"] in creator_ids:
                summaries[row["creator_id"]] = source_summary(json.loads(row["payload"]))
    return summaries


def confirm(cid: str, email: str, source_url: str) -> None:
    """Record an operator-confirmed suggestion as a manually sourced contact."""
    email = tm.normalize_email(email)
    try:
        source = urlsplit(source_url)
        valid_source = source.scheme in {"http", "https"} and source.hostname and source.username is None
    except ValueError:
        valid_source = False
    if not valid_source or any(char.isspace() for char in source_url):
        raise ValueError("Enter the public page where you confirmed the email address.")
    if not EMAIL_FORMAT.fullmatch(email) or email not in details(cid, set())["emails"]:
        raise ValueError("That email is no longer an available suggestion.")
    tm.upsert_result(cid, email, CONFIRMED_SOURCE, source_url, "unconfirmed",
                     notes="Guess confirmed manually from a public source")
