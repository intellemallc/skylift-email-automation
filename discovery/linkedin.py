"""LinkedIn + ContactOut / SalesQL extensions.

1. Find the creator's LinkedIn profile: first from links the channel publishes,
   otherwise from a web search (site:linkedin.com/in "name").
2. Open the profile in the operator's signed-in browser, where the ContactOut and
   SalesQL extensions load their panels.
3. Open ContactOut, collect its emails, then do the same with SalesQL. Each panel
   is opened at most once per profile and each reveal button is clicked once.
   Opens and reveal clicks are recorded separately; reveals may spend credits.
Set LINKEDIN_REVEAL=handoff for manual reveals, or off for profile lookup only.
"""
from __future__ import annotations

import random
import re
import time

from config import settings
from core import observability as obs
from core import browser_manager as bm
from discovery import common as c

CONFIRMED = {"channel_linked_profile", "profile_links_channel"}
_PROFILE_RE = re.compile(r"^https?://([a-z]{2,3}\.)?(www\.)?linkedin\.com/(in|pub)/[^/?#]+", re.I)


def _profile_url(url: str) -> str | None:
    m = _PROFILE_RE.match(url or "")
    return m.group(0).replace("http://", "https://") if m else None


def _blocked(page) -> tuple[str, str] | None:
    url = page.url
    if any(p in url for p in ("/authwall", "/login", "/uas/login", "/signup")):
        return "auth", "LinkedIn wants you to sign in. Sign in in the browser (or in the setup browser)."
    if "/checkpoint/" in url:
        return "captcha", "LinkedIn is showing a security check. Complete it in the browser."
    return None


def _extension_names() -> dict[str, str]:
    return {e["id"]: e["name"] for e in bm.extensions_on_disk(obs.context()["profile_id"])}


def _source_for(frame_url: str, names: dict[str, str]) -> str:
    if re.match(r"https://(?:[\w-]+\.)?contactout\.com/extension/", frame_url):
        return "linkedin_contactout"
    if frame_url.startswith("chrome-extension://"):
        name = names.get(frame_url.split("/")[2], "").lower()
        if "contactout" in name:
            return "linkedin_contactout"
        if "salesql" in name:
            return "linkedin_salesql"
    return "linkedin_extension"


_ON_SCREEN_JS = """el => {
  const r = el.getBoundingClientRect();
  return el.checkVisibility() && r.width > 0 && r.height > 0 &&
    r.right > 0 && r.bottom > 0 && r.left < innerWidth && r.top < innerHeight;
}"""
_PANEL_EMAILS_JS = """root => {
  const chunks = [];
  const visit = node => {
    if (!node) return;
    for (const el of node.querySelectorAll('*')) {
      if (el.shadowRoot) visit(el.shadowRoot);
      const r = el.getBoundingClientRect();
      if (!el.checkVisibility() || r.width <= 0 || r.height <= 0 ||
          r.right <= 0 || r.bottom <= 0 || r.left >= innerWidth || r.top >= innerHeight) continue;
      if (el.tagName === 'A' && el.getAttribute('href')?.startsWith('mailto:'))
        chunks.push(el.getAttribute('href').slice(7).split('?')[0]);
      if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') chunks.push(el.value || '');
      // Direct text nodes avoid reading hidden account menus and collapsed sections.
      for (const child of el.childNodes) if (child.nodeType === 3) chunks.push(child.textContent);
    }
  };
  visit(root);
  return chunks;
}"""
_REVEAL_LABEL = re.compile(
    r"^(?:(?:reveal|show|find|get|unlock|access|view)\s+"
    r"(?:(?:the|all|work|personal|business|verified)\s+)*(?:e-?mails?(?:\s+addresses?)?|"
    r"contact(?:\s+(?:info|details|information))?|info|details)(?:\s*(?:&|and)\s*add)?"
    r"|reveal\s*(?:&|and)\s*add)(?:\s*\([^)]*\))?$", re.I)


def _wait_extension(page, hooks, condition):
    deadline = time.monotonic() + max(0.0, settings.linkedin_extension_timeout_sec)
    while True:
        hooks.check_stop()
        value = condition()
        if value:
            return value
        if time.monotonic() >= deadline:
            return None
        page.wait_for_timeout(250)


def _panel_scopes(page, provider: str, names: dict[str, str]) -> list:
    scopes = []
    for frame in page.frames:
        if frame is page.main_frame or _source_for(frame.url, names) != f"linkedin_{provider}":
            continue
        if provider == "contactout" and "/extension/app" not in frame.url and not frame.url.startswith("chrome-extension://"):
            continue  # the narrow ContactOut action-button frame is only a launcher
        try:
            element = frame.frame_element()
            if element.evaluate(_ON_SCREEN_JS) and element.bounding_box()["width"] > 180:
                scopes.append(frame.locator("body"))
        except Exception:
            continue
    if provider == "salesql":
        # Installed SalesQL renders its Vue panel beside this draggable badge.
        badge = page.locator('[data-v-step="0"]:has(img[alt="SalesQL"])')
        if badge.count():
            scopes.append(badge.first.locator("xpath=../../.."))
    return scopes


def _panel_emails(page, provider: str, names: dict[str, str]) -> list[str]:
    emails = set()
    for scope in _panel_scopes(page, provider, names):
        try:
            for chunk in scope.evaluate(_PANEL_EMAILS_JS):
                emails.update(e for e in c.extract_emails(chunk) if not c.is_junk(e))
        except Exception:
            continue
    return sorted(emails)


def _panel_open(page, provider: str, names: dict[str, str]) -> bool:
    scopes = _panel_scopes(page, provider, names)
    if provider == "contactout":
        return bool(scopes)
    for scope in scopes:
        for item in scope.locator('.sql-button, [data-v-step="1"], a[href^="mailto:"]').all():
            try:
                if item.evaluate(_ON_SCREEN_JS):
                    return True
            except Exception:
                continue
    return False


def _launcher(page, provider: str, names: dict[str, str]):
    if provider == "contactout":
        # ContactOut's visible vertical tab is itself a cross-origin iframe.
        for frame in page.frames:
            if _source_for(frame.url, names) == "linkedin_contactout" and "/extension/action_button/" in frame.url:
                try:
                    element = frame.frame_element()
                    if element.evaluate(_ON_SCREEN_JS):
                        return element
                except Exception:
                    continue
    selector = ('[data-v-step="0"]:has(img[alt="SalesQL"]), '
                'button[aria-label*="SalesQL" i]' if provider == "salesql" else
                'button[aria-label*="ContactOut" i], [role="button"][title*="ContactOut" i]')
    for item in page.locator(selector).all():
        if item.is_visible():
            return item
    return None


def _reveal_button(page, provider: str, names: dict[str, str]):
    for scope in _panel_scopes(page, provider, names):
        for item in scope.locator('button, [role="button"], input[type="button"]').all():
            try:
                label = item.inner_text().strip() or item.get_attribute("aria-label") or item.get_attribute("value") or ""
                if _REVEAL_LABEL.fullmatch(label) and item.is_enabled() and item.evaluate(_ON_SCREEN_JS):
                    return item
            except Exception:
                continue
    return None


def _minimize_contactout(page, hooks, names: dict[str, str]) -> None:
    # Avoid leaving ContactOut in front of SalesQL's panel.
    for scope in _panel_scopes(page, "contactout", names):
        for item in scope.locator('button, [role="button"]').all():
            try:
                label = (item.get_attribute("aria-label") or item.get_attribute("title") or item.inner_text()).strip()
                if not re.fullmatch(r"(?:close|minimize|hide)(?:\s+(?:panel|sidebar|contactout))?|[\u00d7\u2715]", label, re.I):
                    continue
                if not item.evaluate(_ON_SCREEN_JS):
                    continue
            except Exception:
                continue
            _pace(page, hooks, "minimizing ContactOut before SalesQL")
            try:
                item.click(timeout=2500)
            except Exception:
                return
            hooks.record_usage("contactout", "panel_close_click")
            return


def _automatic_extensions(page, hooks, names: dict[str, str]) -> tuple[dict[str, str], list[dict]]:
    fresh, attempts = {}, []
    for provider in ("contactout", "salesql"):
        hooks.step(f"open_{provider}")
        attempt = {"provider": provider, "opens": 0, "reveal_clicks": 0, "emails": [], "status": ""}
        attempts.append(attempt)
        if provider == "salesql":
            _minimize_contactout(page, hooks, names)
        _pace(page, hooks, f"opening {provider}")
        available = _wait_extension(page, hooks, lambda: (
            "open" if _panel_open(page, provider, names) else _launcher(page, provider, names)))
        if available is None:
            attempt["status"] = "launcher_not_found"
            hooks.log(f"LinkedIn {provider}: tab not found; continuing")
            continue
        if available != "open":
            try:
                if provider == "salesql":
                    box = available.bounding_box()
                    # ContactOut's panel ends 15px from the right edge. Use the
                    # outer edge of SalesQL's badge if ContactOut lacks a close control.
                    available.click(timeout=2500, position={"x": max(1, box["width"] - 2),
                                                            "y": box["height"] / 2})
                else:
                    available.click(timeout=2500)
            except Exception as exc:
                attempt["status"] = "open_failed"
                hooks.log(f"LinkedIn {provider}: could not click tab ({type(exc).__name__})")
                hooks.review(f"The {provider} extension could not be opened.")
                continue
            hooks.record_usage(provider, "panel_open_click")
            if not _wait_extension(page, hooks, lambda: _panel_open(page, provider, names)):
                attempt["status"] = "panel_not_opened"
                hooks.review(f"The {provider} panel did not finish opening.")
                continue
            attempt["opens"] = 1
            hooks.record_usage(provider, "panel_open")
            hooks.log(f"LinkedIn {provider}: panel opened (1 time on this profile)")
        else:
            hooks.log(f"LinkedIn {provider}: panel already open; reusing it")
        _pace(page, hooks, f"reading {provider}")
        # Read cached contacts too; they may already be present before the click.
        ready = _wait_extension(page, hooks, lambda: (
            _panel_emails(page, provider, names) or _reveal_button(page, provider, names)))
        emails = ready if isinstance(ready, list) else []
        if ready is not None and not emails:
            hooks.step(f"reveal_{provider}")
            _pace(page, hooks, f"revealing the email in {provider}")
            # An asynchronous cached response may have arrived during the pause.
            emails = _panel_emails(page, provider, names)
        if ready is not None and not emails:
            try:
                ready.click(timeout=2500)
            except Exception as exc:
                attempt["status"] = "reveal_click_failed"
                hooks.log(f"LinkedIn {provider}: reveal click failed ({type(exc).__name__})")
                hooks.review(f"The {provider} email reveal did not complete.")
                continue
            attempt["reveal_clicks"] = 1
            hooks.record_usage(provider, "email_reveal_click")
            _pace(page, hooks, f"reading the revealed email in {provider}")
            emails = _wait_extension(page, hooks, lambda: _panel_emails(page, provider, names)) or []
        attempt["emails"] = emails
        attempt["status"] = "revealed" if emails else "no_email_visible"
        if emails:
            hooks.record_usage(provider, "email_collected")
        for email in emails:
            fresh.setdefault(email, f"linkedin_{provider}")
        hooks.log(f"LinkedIn {provider}: {len(emails)} email(s), {attempt['opens']} open(s), "
                  f"{attempt['reveal_clicks']} reveal click(s)")
    return fresh, attempts


def _pace(page, hooks, before: str) -> None:
    """Wait a random LINKEDIN_STEP_DELAY_MIN..MAX seconds before the next LinkedIn action."""
    low, high = sorted((settings.linkedin_step_delay_min, settings.linkedin_step_delay_max))
    if high <= 0:
        return
    seconds = random.uniform(max(0.0, low), high)
    hooks.log(f"LinkedIn: waiting {seconds:.1f}s before {before}")
    with obs.span("linkedin", "pacing", kind="wait", detail=before):
        end = time.time() + seconds
        while time.time() < end:
            hooks.check_stop()  # Stop still works during the pause
            page.wait_for_timeout(min(250, max(1, int((end - time.time()) * 1000))))


def discover(page, creator: dict, hooks, yt_evidence: dict | None) -> dict:
    result = {"creator_id": creator["creator_id"], "completed": False, "profiles": [], "found": [],
              "status": ""}
    markers = c.channel_markers(creator["youtube_url"])

    # 1. Candidate profiles.
    hooks.step("find_profile")
    candidates: list[tuple[str, str]] = []  # (url, origin)
    for link in (yt_evidence or {}).get("links", []):
        url = _profile_url(link.get("url", ""))
        if url and url not in [u for u, _ in candidates]:
            candidates.append((url, "channel"))
    if not candidates and c.search_enabled():
        _pace(page, hooks, "searching for the profile")
        for url in c.web_search(page, f'"{creator["name"]}"', hooks, site="linkedin.com/in"):
            url = _profile_url(url)
            if url and url not in [u for u, _ in candidates]:
                candidates.append((url, "search"))
            if len(candidates) >= 2:
                break
    if not candidates:
        result.update(completed=True, status="no_profile_found")
        return result

    names = _extension_names()
    for url, origin in candidates:
        hooks.check_stop()
        allowed, why = hooks.linkedin_allowed()
        if not allowed:
            result["status"] = why
            break

        # 2. Open the profile.
        hooks.step("open_profile")
        _pace(page, hooks, "opening the profile")
        hooks.record_usage("linkedin", "profile_view")
        page.goto(url, wait_until="domcontentloaded")
        block = _blocked(page)
        if block:
            kind, message = block
            decision = hooks.intervene(kind, message, resolved=lambda: _blocked(page) is None)
            if decision == "stop":
                raise c.StopRun(f"Run stopped while LinkedIn needed you ({kind})")
            if decision in ("skip", "timeout") or _blocked(page):
                result["status"] = f"linkedin_{kind}_skipped"
                hooks.review(f"LinkedIn profile verification was incomplete ({kind}).")
                break
            if _profile_url(page.url) is None:
                _pace(page, hooks, "reopening the profile")
                page.goto(url, wait_until="domcontentloaded")
        _pace(page, hooks, "reading the page")  # also gives the extensions time to load their panels

        scan = c.scan_page(page, include_frames=True)
        links_channel = c.mentions_channel(scan["html"], markers)
        identity = ("channel_linked_profile" if origin == "channel"
                    else "profile_links_channel" if links_channel else "name_match_unconfirmed")
        profile = {"url": page.url, "origin": origin, "identity": identity, "emails": [], "status": ""}
        result["profiles"].append(profile)
        hooks.log(f"LinkedIn profile {page.url} ({identity.replace('_', ' ')})")

        if settings.linkedin_reveal == "off":
            profile["status"] = "reveal_off"
            continue
        if identity not in CONFIRMED and settings.linkedin_require_confirmed:
            profile["status"] = "skipped_unconfirmed"
            continue

        # 3. ContactOut first, then SalesQL, or explicit manual mode.
        if settings.linkedin_reveal == "auto":
            fresh, profile["extensions"] = _automatic_extensions(page, hooks, names)
            decision = "no_email"
        elif settings.linkedin_reveal == "handoff":
            hooks.step("extension_handoff")
            _pace(page, hooks, "handing over to you")
            baseline = set(scan["emails"])

            def new_emails() -> dict[str, str]:
                fresh = {}
                for frame_url, emails in c.scan_page(page, include_frames=True)["by_frame"].items():
                    for e in emails:
                        if e not in baseline and e not in fresh:
                            fresh[e] = _source_for(frame_url, names)
                return fresh

            warn = "" if identity in CONFIRMED else (
                "This profile was found by name search only. Check it's the right person before revealing. ")
            decision = hooks.intervene(
                "handoff",
                warn + "Reveal the email with ContactOut or SalesQL on this LinkedIn profile (uses your credits). "
                "It's saved automatically when it appears. Choose Skip if there's nothing to reveal.",
                resolved=lambda: bool(new_emails()))
            if decision == "stop":
                raise c.StopRun("Run stopped during the LinkedIn handoff")
            fresh = new_emails()
            if decision == "timeout" and not fresh:
                hooks.review("The LinkedIn extension handoff timed out.")
            for source in set(fresh.values()):
                hooks.record_usage(source.removeprefix("linkedin_"), "handoff_reveal")
        else:
            profile["status"] = "invalid_reveal_mode"
            continue
        for email, source in fresh.items():
            result["found"].append({"email": email, "url": page.url, "identity": identity, "source": source})
        profile["emails"] = sorted(fresh)
        profile["status"] = "revealed" if fresh else (
            "no_email_visible" if settings.linkedin_reveal == "auto" else f"handoff_{decision}")
        if fresh:
            break  # one profile with a revealed contact is enough

    result["completed"] = True
    result["status"] = result["status"] or ("revealed" if result["found"] else "no_email_revealed")
    return result
