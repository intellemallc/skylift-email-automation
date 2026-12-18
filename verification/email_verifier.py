"""Free pre-send checks for the Emails page. Nothing is sent to the address.

* format  - syntax of the address
* domain  - DNS: does the domain exist and accept mail (MX, or an A record fallback)?
* flags   - role address (info@...), disposable domain, free webmail

verification_status:
  invalid  bad format, domain doesn't exist, or domain refuses mail (null MX)
  risky    disposable domain
  unknown  domain accepts mail, mailbox not verified (no free way to know without sending)
"""
from __future__ import annotations

import re
from threading import Lock

import dns.exception
import dns.resolver

from core import csv_storage as store
from core.task_manager import normalize_email, now_iso

EMAIL_FORMAT = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@(?=.{4,253}$)"
                          r"([A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,24}$")
ROLE_LOCALS = {"info", "contact", "hello", "business", "admin", "support", "sales", "team", "office",
               "press", "media", "marketing", "partnerships", "collab", "booking", "management", "help"}
DISPOSABLE = {"mailinator.com", "10minutemail.com", "guerrillamail.com", "tempmail.com", "temp-mail.org",
              "yopmail.com", "trashmail.com", "getnada.com", "dispostable.com", "sharklasers.com",
              "maildrop.cc", "throwawaymail.com", "fakeinbox.com", "mailnesia.com", "emailondeck.com"}
FREE_WEBMAIL = {"gmail.com", "googlemail.com", "yahoo.com", "outlook.com", "hotmail.com", "live.com",
                "icloud.com", "me.com", "aol.com", "proton.me", "protonmail.com", "gmx.com", "zoho.com"}

_resolver = dns.resolver.Resolver()
_resolver.lifetime = 8.0
_domain_cache: dict[str, str] = {}
_import_lock = Lock()


def domain_status(domain: str) -> str:
    """mx_ok | a_record_only | null_mx | no_mail_server | domain_not_found | dns_error"""
    if domain in _domain_cache:
        return _domain_cache[domain]
    try:
        answers = _resolver.resolve(domain, "MX")
        hosts = [str(r.exchange).rstrip(".") for r in answers]
        status = "null_mx" if hosts == [""] or hosts == ["."] else "mx_ok"
    except dns.resolver.NXDOMAIN:
        status = "domain_not_found"
    except (dns.resolver.NoAnswer, dns.resolver.NoNameservers):
        try:
            _resolver.resolve(domain, "A")
            status = "a_record_only"  # RFC 5321: mail may still be delivered to the A record
        except dns.resolver.NXDOMAIN:
            status = "domain_not_found"
        except dns.exception.DNSException:
            status = "no_mail_server"
    except dns.exception.DNSException:
        status = "dns_error"
    if status != "dns_error":
        _domain_cache[domain] = status
    return status


def check(email: str) -> dict:
    email = normalize_email(email)
    local, _, domain = email.partition("@")
    out = {"format_ok": "false", "domain_status": "", "flags": "", "verification_status": "invalid",
           "checked_at": now_iso()}
    if not EMAIL_FORMAT.match(email):
        return out
    out["format_ok"] = "true"
    flags = []
    if local.split("+")[0] in ROLE_LOCALS:
        flags.append("role")
    if domain in DISPOSABLE:
        flags.append("disposable")
    if domain in FREE_WEBMAIL:
        flags.append("free_webmail")
    out["flags"] = ";".join(flags)
    ds = domain_status(domain)
    out["domain_status"] = ds
    if ds in ("domain_not_found", "null_mx", "no_mail_server"):
        out["verification_status"] = "invalid"
    elif ds == "dns_error":
        out["verification_status"] = "pending"  # try again later
    elif "disposable" in flags:
        out["verification_status"] = "risky"
    else:
        out["verification_status"] = "unknown"
    return out


# ---------------------------------------------------------------- emails.csv

def mailbox_key(address: str) -> str:
    email = normalize_email(address)
    local, _, domain = email.rpartition("@")
    if domain in {"gmail.com", "googlemail.com"}:
        return local.partition("+")[0].replace(".", "") + "@gmail.com"
    return email


def visible_rows() -> list[dict]:
    return [row for row in store.read_rows("emails") if not row["removed_at"]]


def add_emails(text: str, creator_id: str = "", name: str = "") -> dict:
    """Add addresses and run the free checks on new ones."""
    from discovery.youtube import EMAIL_RE

    found = []
    for m in EMAIL_RE.findall(text or ""):
        e = normalize_email(m)
        if e not in found:
            found.append(e)
    bad_tokens = [t for t in re.split(r"[\s,;]+", text or "") if t and "@" in t
                  and normalize_email(t) not in found]
    added = _add_entries(((email, creator_id, name) for email in found), restore_removed=True)
    return {"added": added, "existing": len(found) - added, "unreadable": bad_tokens[:20]}


def _add_entries(entries, *, restore_removed=False, history=None) -> int:
    history = history or {}
    known = {row["email"] for row in store.read_rows("emails") if not (restore_removed and row["removed_at"])}
    checked = []
    for email, creator_id, name in entries:
        if email in known:
            continue
        known.add(email)
        checked.append((email, creator_id, name, check(email)))
    if not checked:
        return 0
    with store.locked():
        rows = store.read_rows("emails")
        existing = {row["email"]: row for row in rows}
        added = 0
        for email, creator_id, name, verification in checked:
            current = existing.get(email)
            if current is None:
                rows.append({"email": email, "creator_id": creator_id, "name": name, "added_at": now_iso(),
                             "delivery_status": "not_sent", **history.get(email, {}), **verification})
            elif restore_removed and current["removed_at"]:
                current.update(verification, removed_at="", creator_id=creator_id or current["creator_id"],
                               name=name or current["name"])
            else:
                continue
            added += 1
        if added:
            store.write_rows("emails", rows)
    return added


def import_from_results() -> dict:
    """Reconcile saved discovery contacts without restoring removed recipients."""
    if not _import_lock.acquire(blocking=False):
        return {"added": 0}
    try:
        results = store.read_rows("results")
        recipients = {}
        for row in results:
            email = normalize_email(row["email"])
            if email:
                recipients.setdefault(email, row["creator_id"])
        return {"added": enroll_discovery_recipients(recipients, results)}
    finally:
        _import_lock.release()


def enroll_discovery_recipients(recipients: dict[str, str], results: list[dict]) -> int:
    known = {row["email"] for row in store.read_rows("emails")}
    pending = recipients.keys() - known
    if not pending:
        return 0
    history = {}
    for row in results:
        email = normalize_email(row["email"])
        if email in pending and (row["gmail_message_id"] or row["delivery_status"] not in {"", "not_sent"}):
            if row["checked_at"] >= history.get(email, {}).get("checked_at", ""):
                history[email] = {key: row[key] for key in ("delivery_status", "gmail_message_id", "checked_at")}
    creators = {row["creator_id"]: row["name"] for row in store.read_rows("input")}
    entries = [(email, cid, creators.get(cid, "")) for email, cid in recipients.items() if email in pending]
    batch_size = 10
    return sum(_add_entries(entries[i:i + batch_size], history=history)
               for i in range(0, len(entries), batch_size))


def record_automatic_outreach(outcomes: dict[str, tuple[str, str]]) -> None:
    if not outcomes:
        return

    def update(rows):
        for row in rows:
            if row["email"] in outcomes:
                status, reason = outcomes[row["email"]]
                if status == "skipped" and row["automatic_outreach_status"] in {"submitting", "uncertain"}:
                    continue
                row.update(automatic_outreach_status=status, automatic_outreach_reason=reason)
        return rows

    store.update_rows("emails", update)


def recheck(emails: list[str] | None = None) -> int:
    chosen = set(emails or ())
    checks = {row["email"]: check(row["email"]) for row in visible_rows()
              if not chosen or row["email"] in chosen}

    def fix(rows):
        for r in rows:
            if r["email"] in checks:
                r.update(checks[r["email"]])
        return rows

    store.update_rows("emails", fix)
    return len(checks)


def remove(emails: list[str]) -> int:
    chosen = set(emails)
    removed = 0
    with store.locked():
        rows = store.read_rows("emails")
        for row in rows:
            if row["email"] in chosen and not row["removed_at"]:
                row["removed_at"] = now_iso()
                removed += 1
        if removed:
            store.write_rows("emails", rows)
    return removed
