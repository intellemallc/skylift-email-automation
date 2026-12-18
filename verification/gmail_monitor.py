"""Gmail API: send the operator's outreach from their own mailbox and track bounces.

Setup: put the OAuth client file (Desktop app) from Google Cloud at
secrets/gmail_credentials.json, then click Connect Gmail on the Emails page.
The token is stored in secrets/gmail_token.json (never in CSV files).

Sending rules:
  * selected recipients or recipients from an enabled automatic outreach run
  * an address is sent to once unless "send again" is chosen
  * daily cap (GMAIL_DAILY_SEND_LIMIT) and a pause between messages (GMAIL_SEND_DELAY_SEC)

Delivery status (separate from verification status):
  not_sent | no_bounce_yet | bounced | delayed | rejected
  bounced  = permanent address failure (mailbox/domain doesn't exist, 5.1.x / 5.2.1)
  rejected = refused by policy (spam/blocked, 5.7.x and other 5.x)
  delayed  = temporary failure, Gmail is still retrying (4.x.x)
No bounce does not prove the mailbox exists or that the right person reads it.
"""
from __future__ import annotations

import base64
import email
import email.policy
import re
import threading
import time
from collections import deque
from datetime import datetime
from email.message import EmailMessage

from config import ROOT_DIR, settings
from core import observability as obs
from core import csv_storage as store
from core import usage_tracker as usage
from core.task_manager import now_iso
from verification import email_verifier as verifier

SCOPES = ["https://www.googleapis.com/auth/gmail.send", "https://www.googleapis.com/auth/gmail.readonly"]
SECRETS = ROOT_DIR / "secrets"
CLIENT_FILE = SECRETS / "gmail_credentials.json"
TOKEN_FILE = SECRETS / "gmail_token.json"
BOUNCE_QUERY = "from:(mailer-daemon OR postmaster) newer_than:30d"
SENDABLE_DOMAIN = {"mx_ok", "a_record_only"}


# ---------------------------------------------------------------- auth

def _credentials():
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    if not TOKEN_FILE.exists():
        return None
    creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except Exception:
            return None  # refresh token expired (Testing-mode apps: about weekly) -> reconnect
        TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")
    return creds if creds and creds.valid else None


def _service():
    from googleapiclient.discovery import build

    creds = _credentials()
    if creds is None:
        raise RuntimeError("Gmail isn't connected. Click Connect Gmail first.")
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


_connect_state = {"running": False, "error": ""}


def connect() -> None:
    """Open Google's consent screen in the default browser (runs in the background)."""
    if not CLIENT_FILE.exists():
        raise RuntimeError(f"Put your OAuth client file at {CLIENT_FILE} first (see README: Gmail setup).")
    if _connect_state["running"]:
        return

    def run():
        from google_auth_oauthlib.flow import InstalledAppFlow
        _connect_state.update(running=True, error="")
        try:
            flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_FILE), SCOPES)
            creds = flow.run_local_server(port=0, open_browser=True, timeout_seconds=300,
                                          authorization_prompt_message="",
                                          success_message="Gmail connected. You can close this tab.")
            SECRETS.mkdir(exist_ok=True)
            TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")
            _profile_cache.clear()  # show the newly connected account
        except Exception as exc:
            _connect_state["error"] = f"Gmail connection didn't finish: {exc}"
        finally:
            _connect_state["running"] = False

    threading.Thread(target=run, name="gmail-connect", daemon=True).start()


def disconnect() -> None:
    _profile_cache.clear()
    if TOKEN_FILE.exists():
        TOKEN_FILE.unlink()


_profile_cache: dict[str, str] = {}


def status() -> dict:
    out = {"client_file": CLIENT_FILE.exists(), "connected": False, "address": "",
           "connecting": _connect_state["running"], "error": _connect_state["error"],
           "sent_today": sends_today(), "daily_limit": settings.gmail_daily_send_limit,
           "delay_sec": settings.gmail_send_delay_sec, "outbox": outbox.snapshot()}
    try:
        if _credentials() is not None:
            out["connected"] = True
            if "address" not in _profile_cache:
                _profile_cache["address"] = _service().users().getProfile(userId="me").execute()["emailAddress"]
            out["address"] = _profile_cache["address"]
    except Exception as exc:
        out["error"] = out["error"] or str(exc)
    return out


def sends_today() -> int:
    return usage.count_today("gmail", "send", "gmail")


# ---------------------------------------------------------------- sending

DEFAULT_SUBJECT = "Collaboration idea for {name|your channel}"
DEFAULT_BODY = """Hi {first_name|there},

I came across your YouTube channel and really enjoy the content you're putting out. I'm reaching out because we'd love to explore a paid collaboration with you.

Would you be open to a quick chat this week? If someone else handles your business enquiries, I'd be grateful if you could point me to them.

Best regards,
{sender_name}

P.S. If you'd rather not hear from me, just reply and let me know and I won't contact you again."""

_PLACEHOLDER = re.compile(r"\{(name|first_name|email|sender_name)(?:\|([^{}]*))?\}")


def _render(template: str, row: dict) -> str:
    """Fill {name}, {first_name}, {email}, {sender_name}; {first_name|there} = fallback if empty."""
    name = (row.get("name") or "").strip()
    values = {"name": name, "first_name": name.split()[0] if name else "", "email": row["email"],
              "sender_name": sender_name()}
    return _PLACEHOLDER.sub(lambda m: values[m.group(1)] or (m.group(2) or ""), template)


def sender_name() -> str:
    from core import ui_settings
    return (ui_settings.load().get("sender_name") or settings.outreach_sender_name).strip()


def load_template(*, require_saved=False) -> dict:
    from core import ui_settings
    data = ui_settings.load()
    if require_saved and not (str(data.get("email_subject") or "").strip()
                              and str(data.get("email_body") or "").strip()):
        raise RuntimeError("Save an outreach subject and message before using automatic sending.")
    return {"subject": data.get("email_subject") or DEFAULT_SUBJECT,
            "body": data.get("email_body") or DEFAULT_BODY,
            "default_subject": DEFAULT_SUBJECT, "default_body": DEFAULT_BODY,
            "sender_name": sender_name()}


def save_template(subject: str, body: str, sender: str | None = None) -> dict:
    from core import ui_settings
    changes = {"email_subject": subject, "email_body": body}
    if sender is not None:
        changes["sender_name"] = sender.strip()
    ui_settings.save(**changes)
    return {"ok": True}


class Outbox:
    """Sends queued messages one by one in a background thread, with a pause between them."""

    def __init__(self) -> None:
        self._queue: deque[dict] = deque()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = False
        self.current = ""
        self.last_error = ""
        self.sent_this_batch = 0

    def snapshot(self) -> dict:
        with self._lock:
            return {"queued": len(self._queue), "sending": self.current, "running": self.running(),
                    "last_error": self.last_error, "sent_this_batch": self.sent_this_batch}

    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def recipient_states(self) -> dict[str, str]:
        with self._lock:
            return {**{job["email"]: "queued" for job in self._queue},
                    **({self.current: "sending"} if self.current else {})}

    def stop(self) -> None:
        with self._lock:
            self._queue.clear()
            self._stop = True

    def plan(self, emails: list[str], allow_resend: bool) -> dict:
        """Which of the chosen addresses would be sent, and why the others are skipped."""
        with self._lock:
            return self._plan(emails, allow_resend)

    @staticmethod
    def _blocked(row, allow_resend):
        if row is None or row.get("removed_at"):
            return "not in the list"
        if row["format_ok"] != "true" or row["domain_status"] not in SENDABLE_DOMAIN:
            return "domain can't receive mail"
        if row["delivery_status"] in {"bounced", "rejected", "delayed"}:
            return f"delivery is {row['delivery_status']}"
        if (row["sent_at"] or row.get("gmail_message_id") or row["delivery_status"] == "no_bounce_yet") and not allow_resend:
            return "already sent"
        return ""

    def _plan(self, emails: list[str], allow_resend: bool, *, automatic=False) -> dict:
        if not isinstance(emails, list) or any(not isinstance(email, str) for email in emails):
            raise ValueError("Select recipients before sending.")
        rows = {r["email"]: r for r in store.read_rows("emails")}
        reserved = {job["email"] for job in self._queue} | {self.current}
        used_mailboxes = set()
        if automatic:
            used_mailboxes.update(verifier.mailbox_key(email) for email in reserved)
            used_mailboxes.update(verifier.mailbox_key(email) for email, row in rows.items()
                                  if row["sent_at"] or row["gmail_message_id"] or row.get("removed_at")
                                  or row["automatic_outreach_status"] in {"submitting", "uncertain"}
                                  or row["delivery_status"] in {"no_bounce_yet", "bounced", "rejected", "delayed"})
        send, skipped = [], []
        for e in dict.fromkeys(email.strip().lower() for email in emails):
            reason = "already scheduled" if e in reserved else self._blocked(rows.get(e), allow_resend)
            if automatic and not reason:
                if rows[e]["verification_status"] == "risky":
                    reason = "address was flagged as risky"
                elif rows[e]["automatic_outreach_status"] in {"submitting", "uncertain"}:
                    reason = "previous Gmail submission could not be confirmed"
                elif verifier.mailbox_key(e) in used_mailboxes:
                    reason = "mailbox already contacted, removed, or selected"
            if reason:
                skipped.append({"email": e, "reason": reason})
            else:
                send.append(e)
                if automatic:
                    used_mailboxes.add(verifier.mailbox_key(e))
        room = max(0, settings.gmail_daily_send_limit - sends_today() - len(self._queue) - bool(self.current))
        for e in send[room:]:
            skipped.append({"email": e, "reason": "over today's send limit"})
        return {"send": send[:room], "skipped": skipped}

    def enqueue(self, subject: str, body: str, emails: list[str], allow_resend: bool, *, automatic=False) -> dict:
        subject, body = (subject or "").strip(), (body or "").strip()
        if not subject or not body:
            raise ValueError("Write a subject and a message first.")
        if not emails:
            raise ValueError("Select recipients before sending.")
        if _credentials() is None:
            raise RuntimeError("Gmail isn't connected. Click Connect Gmail first.")
        with self._lock:
            plan = self._plan(emails, allow_resend, automatic=automatic)
            if automatic:
                verifier.record_automatic_outreach({
                    **{entry["email"]: ("skipped", entry["reason"]) for entry in plan["skipped"]},
                    **{address: ("queued", "") for address in plan["send"]},
                })
            for e in plan["send"]:
                self._queue.append({"email": e, "subject": subject, "body": body,
                                    "allow_resend": allow_resend, "automatic": automatic})
            self._stop = False
            if plan["send"] and not self.running():
                self.sent_this_batch = 0
                self.last_error = ""
                self._thread = threading.Thread(target=self._loop, name="gmail-outbox", daemon=True)
                self._thread.start()
        return plan

    def _loop(self) -> None:
        obs.bind(profile_id="gmail")
        service = None
        first = True
        while True:
            with self._lock:
                if self._stop or not self._queue:
                    self.current = ""
                    self._thread = None
                    return
                job = self._queue.popleft()
                self.current = job["email"]
            if not first:
                end = time.time() + settings.gmail_send_delay_sec
                while time.time() < end and not self._stop:
                    time.sleep(0.5)
                if self._stop:
                    continue
            first = False
            try:
                service = service or _service()
                with obs.span("gmail", "send"):
                    sent = self._send_one(service, job)
                if not sent:
                    continue
                obs.event(f"Outreach sent to {job['email']}", method="gmail", step="send")
                self.sent_this_batch += 1
            except Exception as exc:
                self.last_error = f"{job['email']}: {exc}"
                obs.event(self.last_error, "error", method="gmail", step="send")
                with self._lock:  # stop the batch on errors (quota, auth) rather than hammering
                    self._queue.clear()
                if job.get("automatic"):
                    outcome = ("uncertain", "Check Gmail Sent before resending this address.") if job.get("submitted") else (
                        "failed", "Gmail stopped sending. See Outreach activity.")
                    verifier.record_automatic_outreach({job["email"]: outcome})

    def _send_one(self, service, job: dict) -> bool:
        row = next((r for r in store.read_rows("emails") if r["email"] == job["email"]), None)
        if reason := self._blocked(row, job["allow_resend"]):
            obs.event(f"Skipped {job['email']}: {reason}", "warn", method="gmail", step="send")
            if job.get("automatic"):
                verifier.record_automatic_outreach({job["email"]: ("skipped", reason)})
            return False
        msg = EmailMessage()
        msg["To"] = row["email"]
        msg["Subject"] = _render(job["subject"], row)
        msg.set_content(_render(job["body"], row))
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
        if job.get("automatic"):
            verifier.record_automatic_outreach({job["email"]: ("submitting", "")})
            job["submitted"] = True
        sent = service.users().messages().send(userId="me", body={"raw": raw}).execute()
        _update_email(row["email"], subject=msg["Subject"], gmail_message_id=sent["id"],
                      gmail_thread_id=sent.get("threadId", ""), sent_at=now_iso(),
                      delivery_status="no_bounce_yet", bounce_code="", bounce_reason="",
                      automatic_outreach_status="", automatic_outreach_reason="")
        usage.record("gmail", "send", "", "gmail", searches=1)
        return True


outbox = Outbox()


def _update_email(address: str, **fields) -> None:
    def fix(rows):
        for r in rows:
            if r["email"] == address:
                r.update({k: str(v) for k, v in fields.items()})
        return rows

    store.update_rows("emails", fix)
    # Mirror delivery info onto the discovery results for the same address.
    mirror = {k: v for k, v in fields.items() if k in ("delivery_status", "gmail_message_id")}
    if mirror:
        def fix_results(rows):
            for r in rows:
                if r["email"] == address:
                    r.update({k: str(v) for k, v in mirror.items()}, checked_at=now_iso())
            return rows
        store.update_rows("results", fix_results)


# ---------------------------------------------------------------- bounces

def _classify(code: str, action: str, text: str) -> str:
    if action == "delayed" or code.startswith("4"):
        return "delayed"
    if re.match(r"5\.(1\.\d+|2\.1|4\.1)$", code):
        return "bounced"
    if code.startswith("5"):
        return "rejected"
    low = text.lower()
    if re.search(r"address not found|does not exist|user unknown|no such user|couldn.t be found|"
                 r"mailbox unavailable|recipient address rejected|invalid recipient", low):
        return "bounced"
    if re.search(r"blocked|spam|policy|rejected|denied", low):
        return "rejected"
    if re.search(r"delay|will retry|still trying|temporar", low):
        return "delayed"
    return "rejected"


def _parse_bounce(raw_bytes: bytes) -> list[dict]:
    """[{email, code, action, reason}] from one delivery-status notification."""
    msg = email.message_from_bytes(raw_bytes, policy=email.policy.default)
    found: dict[str, dict] = {}
    text = ""
    for part in msg.walk():
        ctype = part.get_content_type()
        if ctype == "message/delivery-status":
            for block in part.get_payload() or []:
                recipient = str(block.get("Final-Recipient", "") or block.get("Original-Recipient", ""))
                addr = recipient.split(";")[-1].strip().lower()
                if "@" in addr:
                    found[addr] = {"email": addr, "code": str(block.get("Status", "")).strip(),
                                   "action": str(block.get("Action", "")).strip().lower(),
                                   "reason": " ".join(str(block.get("Diagnostic-Code", "")).split())[:300]}
        elif ctype == "text/plain" and not text:
            try:
                text = part.get_content()
            except Exception:
                text = ""
    for addr in str(msg.get("X-Failed-Recipients", "")).split(","):
        addr = addr.strip().lower()
        if "@" in addr and addr not in found:
            found[addr] = {"email": addr, "code": "", "action": "", "reason": ""}
    subject = str(msg.get("Subject", ""))
    for item in found.values():
        context = " ".join([item["reason"], subject, text[:2000]])
        if not item["action"] and "delay" in subject.lower():
            item["action"] = "delayed"
        item["status"] = _classify(item["code"], item["action"], context)
        if not item["reason"]:
            line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
            item["reason"] = line[:300]
    return list(found.values())


_RANK = {"no_bounce_yet": 0, "delayed": 1, "rejected": 2, "bounced": 3}


def check_bounces() -> dict:
    """Read recent bounce notifications and update delivery status of sent addresses."""
    service = _service()
    rows = store.read_rows("emails")
    sent = {r["email"]: r for r in rows if r["sent_at"] or r["gmail_message_id"]}
    by_thread = {r["gmail_thread_id"]: r["email"] for r in sent.values() if r["gmail_thread_id"]}
    ids, token = [], None
    while len(ids) < 500:
        resp = service.users().messages().list(userId="me", q=BOUNCE_QUERY, pageToken=token,
                                               maxResults=100).execute()
        ids += [m["id"] for m in resp.get("messages", [])]
        token = resp.get("nextPageToken")
        if not token:
            break
    updates: dict[str, dict] = {}
    for mid in ids:
        data = service.users().messages().get(userId="me", id=mid, format="raw").execute()
        items = _parse_bounce(base64.urlsafe_b64decode(data["raw"]))
        thread_email = by_thread.get(data.get("threadId", ""))
        for item in items:
            address = item["email"] if item["email"] in sent else thread_email
            if not address:
                continue
            prev = updates.get(address)
            if prev is None or _RANK[item["status"]] > _RANK[prev["status"]]:
                updates[address] = item
    usage.record("gmail", "bounce_check", "", "gmail", searches=1)
    changed = 0
    for address, item in updates.items():
        if sent[address]["delivery_status"] != item["status"] or sent[address]["bounce_code"] != item["code"]:
            changed += 1
        _update_email(address, delivery_status=item["status"], bounce_code=item["code"],
                      bounce_reason=item["reason"], checked_at=now_iso())
    for address in sent:
        if address not in updates:
            _update_email(address, checked_at=now_iso())
    return {"bounce_messages": len(ids), "matched": len(updates), "changed": changed,
            "checked_at": datetime.now().strftime("%H:%M:%S")}
