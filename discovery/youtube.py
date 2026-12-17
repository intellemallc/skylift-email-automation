"""YouTube channel discovery (Phase 1).

Opens a channel's About panel in the operator's headed browser and collects
publicly available business contact information:

* emails written in the channel description,
* the external links the channel lists (saved as evidence for later phases),
* the hidden business email behind "View email address", using automatic
  checkbox/image-challenge handling or an explicitly selected manual mode.

Automatic mode records failures without operator pauses. Sign-in and YouTube
limits are reported separately from CAPTCHA failures.
"""
from __future__ import annotations

import json
import random
import re
import time
from typing import Protocol
from urllib.parse import parse_qs, urlparse

from config import settings
from discovery import recaptcha
from playwright.sync_api import Error as PlaywrightError

SOURCE_DESCRIPTION = "youtube_description"
SOURCE_BUSINESS = "youtube_business_email"
IDENTITY_CHANNEL_LISTED = "channel_listed"  # published by the channel itself

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,24}")
_NOT_TLDS = {"png", "jpg", "jpeg", "gif", "webp", "svg", "mp4", "mov"}
_AT = re.compile(r"\s*[\[\(\{<]\s*(?:at|@)\s*[\]\)\}>]\s*", re.I)
_DOT = re.compile(r"\s*[\[\(\{<]\s*(?:dot|\.)\s*[\]\)\}>]\s*", re.I)


class ChannelNotFound(Exception):
    pass


class StopRun(Exception):
    """Operator pressed Stop, or an intervention timed out."""


class SkipTask(Exception):
    """Operator chose to skip a task that cannot continue without them."""


class Hooks(Protocol):
    def step(self, name: str) -> None: ...
    def log(self, message: str) -> None: ...
    def intervene(self, kind: str, message: str, resolved=None) -> str: ...
    def reveal_allowed(self) -> tuple[bool, str]: ...
    def note_reveal(self) -> None: ...
    def check_stop(self) -> None: ...
    def note_captcha(self, event: str, cost: str) -> None: ...


# ---------------------------------------------------------------- text helpers

def extract_emails(text: str) -> list[str]:
    """Emails in free text, including simple '[at]' / '(dot)' obfuscation."""
    if not text:
        return []
    text = _DOT.sub(".", _AT.sub("@", text))
    seen, out = set(), []
    for m in EMAIL_RE.findall(text):
        email = m.strip(".").lower()
        if email.rsplit(".", 1)[-1] in _NOT_TLDS or email in seen:
            continue
        seen.add(email)
        out.append(email)
    return out


def decode_link(href: str) -> str:
    """Unwrap youtube.com/redirect?q=... links to the real destination."""
    parsed = urlparse(href)
    if parsed.netloc.endswith("youtube.com") and parsed.path == "/redirect":
        q = parse_qs(parsed.query).get("q")
        if q:
            return q[0]
    return href


def about_url(channel_url: str) -> str:
    return channel_url.rstrip("/") + "/about?hl=en"


# ---------------------------------------------------------------- page checks

def _pace(page, hooks: Hooks, before: str) -> None:
    """Pause between YouTube actions while keeping Stop responsive."""
    hooks.check_stop()
    low, high = sorted((max(0.0, settings.yt_step_delay_min), max(0.0, settings.yt_step_delay_max)))
    if high <= 0:
        return
    seconds = random.uniform(low, high)
    hooks.log(f"YouTube: waiting {seconds:.1f}s before {before}")
    deadline = time.monotonic() + seconds
    while True:
        hooks.check_stop()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        page.wait_for_timeout(min(250, max(1, int(remaining * 1000))))


def detect_block(page) -> tuple[str, str] | None:
    """A page state only the operator can resolve, as (kind, message)."""
    url = page.url
    if "consent.youtube.com" in url or "consent.google.com" in url:
        return "consent", "YouTube is showing a cookie consent page. Choose an option in the browser."
    if "google.com/sorry" in url:
        return "captcha", "Google is showing an 'unusual traffic' CAPTCHA. Solve it in the browser."
    if "accounts.google.com" in url:
        return "auth", "Google is asking you to sign in. Sign in in the browser."
    try:
        if page.locator("iframe[src*='recaptcha']:visible").count() > 0 \
                and page.locator("ytd-about-channel-renderer").count() == 0:
            return "captcha", "A CAPTCHA is showing. Solve it in the browser."
    except Exception:
        pass
    return None


def _about(page):
    return page.locator("ytd-about-channel-renderer").first


def _open_about_panel(page, hooks: Hooks) -> bool:
    """Make sure the About panel is visible; returns False if it never appears."""
    _pace(page, hooks, "opening the About panel")
    try:
        page.wait_for_selector("ytd-about-channel-renderer", state="visible", timeout=12000)
        return True
    except Exception:
        pass
    hooks.log("About panel did not open by itself; clicking the channel description")
    for locator in (
        page.locator("yt-description-preview-view-model button").first,
        page.locator("#channel-tagline").first,
        page.get_by_role("button", name=re.compile(r"more about this channel|\.\.\.more", re.I)).first,
    ):
        try:
            if not locator.count() or not locator.is_visible():
                continue
        except Exception:
            continue
        # Keep cancellation outside the layout fallback's exception handler.
        _pace(page, hooks, "clicking the channel description")
        try:
            locator.click()
            page.wait_for_selector("ytd-about-channel-renderer", state="visible", timeout=8000)
            return True
        except Exception:
            continue
    return False


def _about_emails(page) -> set[str]:
    about = _about(page)
    if not about.count():
        return set()
    emails = set(extract_emails(about.inner_text()))
    for href in about.locator("a[href^='mailto:']").evaluate_all("els => els.map(e => e.href)"):
        emails.update(extract_emails(href.removeprefix("mailto:")))
    return emails


# ---------------------------------------------------------------- main flow

def discover(page, creator: dict, hooks: Hooks) -> dict:
    """Run the YouTube steps for one creator; returns the evidence dict."""
    url = about_url(creator["youtube_url"])

    # Step 1: open the channel's About panel.
    hooks.step("open_channel")
    _pace(page, hooks, "opening the channel")
    response = page.goto(url, wait_until="domcontentloaded")
    if response is not None and response.status == 404:
        raise ChannelNotFound("YouTube returned 404 for this channel URL.")
    _wait_out_blocks(page, hooks, url)
    if page.locator("ytd-channel-renderer, #channel-header, yt-page-header-renderer").count() == 0 \
            and "This page isn't available" in (page.title() + page.locator("body").inner_text()[:2000]):
        raise ChannelNotFound("YouTube says this channel page isn't available.")

    hooks.step("open_about")
    if not _open_about_panel(page, hooks):
        raise RuntimeError("Could not open the channel's About panel (page layout may have changed).")

    # Step 2: read the description, links and details.
    hooks.step("extract_about")
    _pace(page, hooks, "reading the About panel")
    about = _about(page)
    texts = about.locator("#about-container yt-attributed-string")
    description = texts.first.inner_text() if texts.count() else ""
    links = []
    for item in about.locator("#link-list-container a[href]").evaluate_all(
            "els => els.map(e => ({text: e.innerText.trim(), href: e.href}))"):
        dest = decode_link(item["href"])
        if dest not in [l["url"] for l in links]:
            links.append({"title": item["text"], "url": dest})
    details = about.locator("#additional-info-container").inner_text() \
        if about.locator("#additional-info-container").count() else ""
    title = page.locator("meta[property='og:title']").get_attribute("content") \
        if page.locator("meta[property='og:title']").count() else ""

    description_emails = extract_emails(description)
    before_reveal = _about_emails(page)
    evidence = {
        "creator_id": creator["creator_id"],
        "about_url": url,
        "channel_title": title or "",
        "description": description,
        "description_emails": description_emails,
        "links": links,
        "details": details,
        "business_email": "",
        "business_email_status": "",
    }

    # Step 3: hidden business email ("View email address").
    hooks.step("business_email")
    status, email = _business_email(page, hooks, before_reveal)
    evidence["business_email_status"] = status
    evidence["business_email"] = email
    hooks.log(f"Business email: {status}" + (f" ({email})" if email else ""))
    return evidence


def _wait_out_blocks(page, hooks: Hooks, url: str) -> None:
    block = detect_block(page)
    if not block:
        return
    kind, message = block
    if settings.yt_reveal_email == "auto":
        raise SkipTask(f"Automatic run blocked ({kind}); saved browser session needs attention")
    decision = hooks.intervene(kind, message, resolved=lambda: detect_block(page) is None)
    if decision == "skip":
        raise SkipTask(f"Skipped by operator ({kind})")
    if decision in ("stop", "timeout"):
        raise StopRun(f"Run stopped while waiting for the operator ({kind})")
    if "/about" not in page.url:
        _pace(page, hooks, "reopening the channel after sign-in or verification")
        page.goto(url, wait_until="domcontentloaded")
    if detect_block(page):
        raise StopRun(f"Still blocked after intervention ({kind})")


def _business_email(page, hooks: Hooks, before: set[str]) -> tuple[str, str]:
    """Returns (status, email). Status explains what happened for the task log."""
    about = _about(page)
    container = about.locator("#view-email-button-container")
    if container.count() == 0 or not container.inner_text().strip():
        return "not_listed", ""

    text = container.inner_text().strip()
    already = about.locator("a#email")
    if already.count() and EMAIL_RE.search(already.inner_text() or ""):
        return "revealed", extract_emails(already.inner_text())[0]

    mode = settings.yt_reveal_email
    if mode == "off":
        return "hidden_reveal_off", ""

    if re.search(r"sign in", text, re.I):
        if mode == "auto":
            return "hidden_sign_in_required", ""
        decision = hooks.intervene(
            "auth",
            "This channel hides its business email until you are signed in to YouTube. "
            "Sign in (use Open setup browser after stopping if Google refuses here), or skip.",
            resolved=lambda: not re.search(r"sign in", container.inner_text(), re.I),
        )
        if decision in ("stop", "timeout"):
            raise StopRun("Run stopped: YouTube sign-in needed for business emails")
        if decision == "skip" or re.search(r"sign in", container.inner_text(), re.I):
            return "hidden_sign_in_required", ""

    allowed, reason = hooks.reveal_allowed()
    if not allowed:
        return f"hidden_{reason}", ""

    captured_challenges: set[str] = set()

    def revealed() -> str:
        if mode in ("assist", "manual"):
            recaptcha.capture_image_challenge(page, hooks, captured_challenges)
        if about.locator("a#email").count():
            found = extract_emails(about.locator("a#email").inner_text())
            if found:
                return found[0]
        new = _about_emails(page) - before
        return sorted(new)[0] if new else ""

    if mode in ("assist", "auto"):
        button = container.locator("button, a").filter(has_text=re.compile(r"view email", re.I)).first
        if button.count() == 0:
            button = container.get_by_role("button").first
        if button.count() == 0:
            return "hidden_button_missing", ""
        _pace(page, hooks, "clicking View email address")
        button.click()
        hooks.note_reveal()
        if mode == "auto":
            try:
                return _automatic_reveal(page, hooks, revealed)
            except PlaywrightError:
                hooks.check_stop()
                hooks.log("CAPTCHA: browser interaction failed; continuing without a hidden email")
                return "hidden_captcha_browser_error", ""
        page.wait_for_timeout(1500)
        message = "Solve the CAPTCHA under 'View email address' in the browser and press Submit."
    else:
        message = ("Click 'View email address' in the browser, solve the CAPTCHA and press Submit. "
                   "The email is picked up automatically.")

    if _reveal_limited(about):
        return "hidden_youtube_limit", ""
    if not revealed():
        decision = hooks.intervene("captcha", message, resolved=lambda: bool(revealed()))
        if decision in ("stop", "timeout") and not revealed():
            raise StopRun("Run stopped while waiting for the business email CAPTCHA")
        if mode == "manual" and revealed():
            hooks.note_reveal()

    email = revealed()
    if email:
        return "revealed", email
    if _reveal_limited(about):
        return "hidden_youtube_limit", ""
    return "hidden_not_revealed", ""


def _reveal_limited(about) -> bool:
    return bool(re.search(r"(?:daily|viewing|email|reveal) limit|limit reached|too many|try again later",
                          about.inner_text(), re.I))


def _automatic_reveal(page, hooks: Hooks, revealed) -> tuple[str, str]:
    about = _about(page)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        hooks.check_stop()
        email = revealed()
        if email:
            return "revealed", email
        if _reveal_limited(about):
            return "hidden_youtube_limit", ""
        if recaptcha.widget_present(page):
            break
        page.wait_for_timeout(250)
    else:
        return "hidden_reveal_widget_missing", ""

    status = recaptcha.solve(page, hooks)
    if status != "solved":
        if _reveal_limited(about):
            return "hidden_youtube_limit", ""
        hooks.log(f"CAPTCHA: {status}; continuing without a hidden email")
        return f"hidden_captcha_{status}", ""
    hooks.check_stop()
    email = revealed()
    if email:
        return "revealed", email
    submit = about.get_by_role("button", name=re.compile(r"^submit$", re.I)).first
    if not submit.count():
        submit = about.locator("input[type='submit']").first
    if not submit.count():
        return "hidden_submit_missing", ""
    _pace(page, hooks, "submitting the business email verification")
    submit.click(timeout=5000)
    hooks.log("CAPTCHA: submitted automatically; waiting for the business email")
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        hooks.check_stop()
        email = revealed()
        if email:
            return "revealed", email
        if _reveal_limited(about):
            return "hidden_youtube_limit", ""
        page.wait_for_timeout(250)
    return "hidden_captcha_submit_rejected", ""


def save_evidence(evidence: dict) -> None:
    settings.raw_dir.mkdir(parents=True, exist_ok=True)
    path = settings.raw_dir / f"{evidence['creator_id']}.json"
    path.write_text(json.dumps(evidence, indent=2, ensure_ascii=False), encoding="utf-8")
