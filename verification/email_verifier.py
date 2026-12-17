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

def add_emails(text: str, creator_id: str = "", name: str = "", approved: bool = False) -> dict:
    """Add addresses (any separators) to emails.csv and run the free checks on new ones.

    `approved` is True when the operator typed the addresses in themselves.
    """
    from discovery.youtube import EMAIL_RE

    found = []
    for m in EMAIL_RE.findall(text or ""):
        e = normalize_email(m)
        if e not in found:
            found.append(e)
    bad_tokens = [t for t in re.split(r"[\s,;]+", text or "") if t and "@" in t
                  and normalize_email(t) not in found]
    added, existing = [], 0
    with store.locked():
        rows = store.read_rows("emails")
        known = {r["email"] for r in rows}
        for e in found:
            if e in known:
                existing += 1
                continue
            row = {"email": e, "creator_id": creator_id, "name": name, "added_at": now_iso(),
                   "approved": "true" if approved else "false", "delivery_status": "not_sent"}
            row.update(check(e))
            rows.append(row)
            known.add(e)
            added.append(e)
        store.write_rows("emails", rows)
    return {"added": len(added), "existing": existing, "unreadable": bad_tokens[:20]}


def import_from_results() -> dict:
    """Copy discovered emails (results.csv) to the Emails page, keeping creator links."""
    creators = {c["creator_id"]: c["name"] for c in store.read_rows("input")}
    added = 0
    for r in store.read_rows("results"):
        added += add_emails(r["email"], r["creator_id"], creators.get(r["creator_id"], ""))["added"]
    return {"added": added}


def recheck(emails: list[str] | None = None) -> int:
    count = 0

    def fix(rows):
        nonlocal count
        for r in rows:
            if emails and r["email"] not in emails:
                continue
            r.update(check(r["email"]))
            count += 1
        return rows

    store.update_rows("emails", fix)
    return count


def set_approved(emails: list[str], approved: bool) -> int:
    count = 0

    def fix(rows):
        nonlocal count
        for r in rows:
            if r["email"] in emails:
                r["approved"] = "true" if approved else "false"
                count += 1
        return rows

    store.update_rows("emails", fix)
    return count


def remove(emails: list[str]) -> int:
    before = len(store.read_rows("emails"))
    rows = store.update_rows("emails", lambda rows: [r for r in rows if r["email"] not in emails])
    return before - len(rows)
