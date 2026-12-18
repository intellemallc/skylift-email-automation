"""Helpers shared by the discovery methods: page scanning, web search, evidence files."""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from urllib.parse import parse_qs, quote_plus, urlparse

from config import settings
from discovery.youtube import SkipTask, StopRun, extract_emails

SOCIAL_DOMAINS = {
    "youtube.com", "youtu.be", "instagram.com", "twitter.com", "x.com", "tiktok.com", "facebook.com",
    "fb.com", "twitch.tv", "discord.gg", "discord.com", "reddit.com", "patreon.com", "spotify.com",
    "open.spotify.com", "podcasts.apple.com", "apple.com", "threads.net", "snapchat.com", "pinterest.com",
    "t.me", "telegram.me", "whatsapp.com", "wa.me", "amazon.com", "amzn.to", "linkedin.com", "google.com",
    "goo.gl", "play.google.com", "apps.apple.com", "github.com", "medium.com", "soundcloud.com",
    "kick.com", "rumble.com", "vimeo.com", "bsky.app", "tumblr.com", "onlyfans.com", "cameo.com",
}
LINK_IN_BIO_DOMAINS = {"linktr.ee", "beacons.ai", "stan.store", "campsite.bio", "carrd.co", "bio.link",
                       "linkin.bio", "solo.to", "taplink.cc", "hoo.be", "msha.ke", "lnk.bio", "komi.io"}
CONTACT_HINT = re.compile(r"contact|about|business|press|media|collab|work-with|workwith|sponsor|partner|"
                          r"inquir|enquir|booking|management|hire", re.I)

_JUNK_DOMAINS = {"example.com", "example.org", "domain.com", "email.com", "yourdomain.com", "sentry.io",
                 "wixpress.com", "sentry-next.wixpress.com", "mysite.com", "yoursite.com", "company.com",
                 "test.com", "godaddy.com", "squarespace.com", "shopify.com"}
_JUNK_LOCAL = re.compile(r"^(no-?reply|donotreply|do-not-reply|abuse|postmaster|mailer-daemon|privacy|dmca|"
                         r"copyright|unsubscribe|bounce[s]?|webmaster)$", re.I)

# Collects visible text (including open shadow roots), mailto links, Cloudflare
# protected emails and anchors from one document.
_SCAN_JS = r"""
() => {
  const texts = [], mailtos = [], cf = [], links = [];
  const visit = (root) => {
    root.querySelectorAll('*').forEach((el) => {
      if (el.shadowRoot) { texts.push(el.shadowRoot.textContent || ''); visit(el.shadowRoot); }
      if (el.tagName === 'A' && el.href) {
        if (el.href.startsWith('mailto:')) mailtos.push(el.href);
        else if (links.length < 400) links.push({href: el.href, text: (el.innerText || '').trim().slice(0, 80)});
        const m = el.href.match(/email-protection#([0-9a-f]+)/i);
        if (m) cf.push(m[1]);
      }
      if (el.dataset && el.dataset.cfemail) cf.push(el.dataset.cfemail);
      if ((el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') && el.value && el.value.includes('@')) texts.push(el.value);
    });
  };
  if (document.body) { texts.push(document.body.innerText || ''); visit(document); }
  return {texts, mailtos, cf, links, html: document.documentElement ? document.documentElement.outerHTML.slice(0, 400000) : ''};
}
"""


def domain_of(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def is_social(url: str) -> bool:
    d = domain_of(url)
    return any(d == s or d.endswith("." + s) for s in SOCIAL_DOMAINS)


def is_link_in_bio(url: str) -> bool:
    d = domain_of(url)
    return any(d == s or d.endswith("." + s) for s in LINK_IN_BIO_DOMAINS)


def decode_cfemail(hexstr: str) -> str:
    try:
        key = int(hexstr[:2], 16)
        return "".join(chr(int(hexstr[i:i + 2], 16) ^ key) for i in range(2, len(hexstr), 2))
    except ValueError:
        return ""


def operator_emails() -> set[str]:
    return {e.strip().lower() for e in re.split(r"[,;\s]+", settings.operator_emails) if e.strip()}


def is_junk(email: str) -> bool:
    local, _, domain = email.partition("@")
    if not domain or domain in _JUNK_DOMAINS or _JUNK_LOCAL.match(local):
        return True
    if re.fullmatch(r"[0-9a-f]{16,}", local):  # tracking ids, e.g. sentry
        return True
    return email in operator_emails()


def scan_document(frame) -> dict:
    """Emails + links of one frame. Empty result if the frame can't be read."""
    try:
        data = frame.evaluate(_SCAN_JS)
    except Exception:
        return {"emails": [], "links": [], "html": ""}
    emails: list[str] = []
    for chunk in data["texts"] + [m.removeprefix("mailto:").split("?")[0] for m in data["mailtos"]] \
            + [decode_cfemail(h) for h in data["cf"]]:
        for e in extract_emails(chunk):
            if e not in emails and not is_junk(e):
                emails.append(e)
    return {"emails": emails, "links": data["links"], "html": data["html"]}


def scan_page(page, include_frames: bool = False) -> dict:
    """Scan the main document and optionally every frame (extension panels live in frames)."""
    main = scan_document(page.main_frame)
    by_frame: dict[str, list[str]] = {"": main["emails"]}
    if include_frames:
        for frame in page.frames:
            if frame is page.main_frame:
                continue
            found = scan_document(frame)["emails"]
            if found:
                by_frame[frame.url] = found
    emails = []
    for lst in by_frame.values():
        emails += [e for e in lst if e not in emails]
    return {"emails": emails, "by_frame": by_frame, "links": main["links"], "html": main["html"]}


def channel_markers(channel_url: str) -> list[str]:
    """Strings that prove a page refers to this exact channel (handle / channel id / path)."""
    path = urlparse(channel_url).path.strip("/")
    markers = {path.lower()}
    last = path.split("/")[-1].lower()
    if last.startswith("@") or path.lower().startswith("channel/"):
        markers.add(last)
    return [m for m in markers if len(m) >= 4]


def mentions_channel(html: str, markers: list[str]) -> bool:
    low = (html or "").lower()
    return any(("youtube.com/" + m) in low or (m.startswith("@") and m in low) for m in markers)


# ---------------------------------------------------------------- web search
#
# SEARCH_ENGINE is a priority list, e.g. "google" or "google,exa": each engine is
# tried in order until one returns results.
#   google  normal Google search in the operator's browser (CAPTCHA -> operator)
#   exa     Exa search API (EXA_API_KEY), with daily search and budget limits

GOOGLE_RESULT = "#search a:has(h3), #rso a:has(h3)"


def search_engines() -> list[str]:
    from core import ui_settings  # the dashboard toggle overrides SEARCH_ENGINE in .env

    engines = []
    for name in ui_settings.search_engine().split(","):
        name = name.strip().lower()
        if name in ("duckduckgo", "bing"):  # older .env values
            name = "google"
        if name in ("google", "exa") and name not in engines:
            engines.append(name)
    return engines


def search_enabled() -> bool:
    return bool(search_engines())


def web_search(page, query: str, hooks, site: str | None = None) -> list[str]:
    """Result URLs for a query. `site` limits results to a site, e.g. "linkedin.com/in"."""
    for engine in search_engines():
        hooks.check_stop()
        if engine == "google":
            results = google_search(page, query, hooks, site)
        else:
            results = _exa_search(query, hooks, site)
        if results:
            return results
    return []


def _google_url(href: str) -> str:
    parsed = urlparse(href)
    if parsed.netloc.endswith("google.com") and parsed.path == "/url":
        qs = parse_qs(parsed.query)
        return (qs.get("q") or qs.get("url") or [href])[0]
    return href


def _google_block(page) -> tuple[str, str] | None:
    url = page.url
    if "consent.google." in url:
        return "consent", "Google is showing a cookie consent page. Choose an option in the browser."
    if "/sorry/" in url or page.locator("#captcha-form, iframe[src*='recaptcha']").count() > 0:
        return "captcha", "Google is asking you to prove you're human. Solve it in the browser."
    return None


def google_search(page, query: str, hooks, site: str | None = None) -> list[str]:
    q = f"site:{site} {query}" if site else query
    hooks.record_usage("google", "search")
    page.goto(f"https://www.google.com/search?q={quote_plus(q)}&hl=en&num=10", wait_until="domcontentloaded")
    block = _google_block(page)
    if block:
        kind, message = block
        decision = hooks.intervene(kind, message, resolved=lambda: _google_block(page) is None)
        if decision == "stop":
            raise StopRun("Run stopped while Google search was blocked")
        if decision in ("skip", "timeout") or _google_block(page):
            hooks.review(f"Google search was skipped because the browser check was incomplete ({kind}).")
            return []
        if "/search" not in page.url:
            page.goto(f"https://www.google.com/search?q={quote_plus(q)}&hl=en&num=10",
                      wait_until="domcontentloaded")
    try:
        page.wait_for_selector(GOOGLE_RESULT, timeout=8000)
    except Exception:
        return []
    out = []
    for href in page.locator(GOOGLE_RESULT).evaluate_all("els => els.map(e => e.href)"):
        real = _google_url(href)
        host = domain_of(real)
        if not real.startswith("http") or host.endswith("google.com") or real in out:
            continue
        if site and site.split("/")[0] not in host:
            continue
        out.append(real)
        if len(out) >= settings.search_results_per_query:
            break
    return out


class ExaRequestError(RuntimeError):
    """An Exa lookup could not be completed."""


def exa_request(endpoint: str, body: dict, hooks) -> dict:
    from core import observability as obs
    from core import usage_tracker as usage  # local import: keeps discovery free of runner state

    hooks.check_stop()
    if not settings.exa_api_key:
        raise ExaRequestError("Set EXA_API_KEY in .env to use Exa.")
    profile = obs.context()["profile_id"]
    limit, budget = settings.exa_daily_search_limit, settings.exa_daily_budget_usd
    if limit is not None and usage.count_today("exa", "search", profile) >= limit:
        raise ExaRequestError(f"Exa daily search limit ({limit}) reached.")
    if budget is not None and usage.cost_today("exa", profile) >= budget:
        raise ExaRequestError(f"Exa daily budget (${budget:.2f}) reached.")

    req = urllib.request.Request(
        f"https://api.exa.ai/{endpoint}", data=json.dumps(body).encode("utf-8"), method="POST",
        headers={"x-api-key": settings.exa_api_key, "Content-Type": "application/json",
                 "User-Agent": "email-automation/0.1"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        reason = {401: "API key rejected", 402: "out of credits", 429: "rate limited"}.get(exc.code, f"HTTP {exc.code}")
        hooks.record_usage("exa", "search_error")
        raise ExaRequestError(f"Exa lookup failed ({reason}).") from exc
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        hooks.record_usage("exa", "search_error")
        raise ExaRequestError("Exa could not return a response. Check your connection and retry.") from exc
    if not isinstance(data, dict):
        hooks.record_usage("exa", "search_error")
        raise ExaRequestError("Exa returned an unexpected response.")
    cost = (data.get("costDollars") or {}).get("total", "")
    hooks.record_usage("exa", "search", cost_usd=cost)
    hooks.check_stop()
    return data


def _exa_search(query: str, hooks, site: str | None) -> list[str]:
    body = {"query": query.replace('"', ""), "numResults": settings.search_results_per_query, "type": "auto"}
    if site:
        body["includeDomains"] = [site.split("/")[0]]
    try:
        data = exa_request("search", body, hooks)
    except ExaRequestError as exc:
        hooks.review(str(exc))
        return []
    out = []
    for item in data.get("results", []):
        url = item.get("url", "")
        if url.startswith("http") and url not in out and (not site or site in url):
            out.append(url)
    return out[:settings.search_results_per_query]


# ---------------------------------------------------------------- evidence files

def evidence_path(creator_id: str, method: str):
    name = f"{creator_id}.json" if method == "youtube" else f"{creator_id}.{method}.json"
    return settings.raw_dir / name


def load_evidence(creator_id: str, method: str) -> dict | None:
    from core import csv_storage as store
    row = next((r for r in store.read_rows("evidence") if r["creator_id"] == creator_id and r["method"] == method), None)
    if row:
        return json.loads(row["payload"])
    try:
        return json.loads(evidence_path(creator_id, method).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def save_evidence(creator_id: str, method: str, data: dict) -> None:
    from core import csv_storage as store
    from core.observability import timestamp
    def update(rows):
        rows = [r for r in rows if not (r["creator_id"] == creator_id and r["method"] == method)]
        rows.append({"creator_id": creator_id, "method": method, "updated_at": timestamp(),
                     "payload": json.dumps(data, ensure_ascii=False)})
        return rows
    store.update_rows("evidence", update)


__all__ = ["SkipTask", "StopRun"]
