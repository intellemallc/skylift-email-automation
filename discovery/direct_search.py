"""Direct search: official websites, link-in-bio pages and contact pages.

Starts from the links the channel itself lists (strongest evidence), then from
web search results for the creator's name. Opens each page in the operator's
browser and collects publicly listed emails.

Identity of each email:
  channel_linked_site  page reached from a link the channel publishes
  site_links_channel   page found by search that links back to this exact channel
  unconfirmed          found by name search only (never treated as the creator's)
"""
from __future__ import annotations

from urllib.parse import urljoin

from config import settings
from discovery import common as c

SOURCE = "direct_search"
CONFIRMED = {"channel_linked_site", "site_links_channel"}


def discover(page, creator: dict, hooks, yt_evidence: dict | None) -> dict:
    markers = c.channel_markers(creator["youtube_url"])
    queue: list[tuple[str, str, int]] = []  # (url, origin, depth); origin: channel | search
    seen: set[str] = set()

    def push(url: str, origin: str, depth: int) -> None:
        url = url.split("#")[0]
        key = url.rstrip("/").lower()
        if not url.startswith("http") or key in seen:
            return
        seen.add(key)
        queue.append((url, origin, depth))

    # 1. Websites the channel links to.
    hooks.step("channel_links")
    for link in (yt_evidence or {}).get("links", []):
        url = link.get("url", "")
        if url.startswith("http") and (not c.is_social(url) or c.is_link_in_bio(url)):
            push(url, "channel", 0)

    # 2. Web search for the creator's own site.
    searches = []
    if c.search_enabled():
        hooks.step("web_search")
        name = creator["name"]
        for query in (f'"{name}" youtube contact email', f'"{name}" official website'):
            hooks.check_stop()
            results = c.web_search(page, query, hooks)
            searches.append({"query": query, "results": results})
            for url in results:
                if not c.is_social(url):
                    push(url, "search", 0)

    # 3. Visit pages, following contact-like links on the same site.
    hooks.step("visit_pages")
    found: dict[str, dict] = {}
    pages = []
    visited = 0
    while queue and visited < settings.direct_search_max_pages:
        hooks.check_stop()
        url, origin, depth = queue.pop(0)
        visited += 1
        hooks.record_usage("web", "page_visit")
        entry = {"url": url, "origin": origin, "emails": [], "error": ""}
        pages.append(entry)
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=20000)
            page.wait_for_timeout(1200)
        except Exception as exc:
            entry["error"] = str(exc).splitlines()[0][:200]
            continue
        scan = c.scan_page(page)
        final_url = page.url
        links_channel = c.mentions_channel(scan["html"], markers)
        identity = ("channel_linked_site" if origin == "channel"
                    else "site_links_channel" if links_channel else "unconfirmed")
        entry.update(final_url=final_url, links_channel=links_channel, emails=scan["emails"])
        for email in scan["emails"]:
            prev = found.get(email)
            if prev is None or (prev["identity"] not in CONFIRMED and identity in CONFIRMED):
                found[email] = {"email": email, "url": final_url, "identity": identity, "origin": origin}

        if depth >= 1:
            continue
        site = c.domain_of(final_url)
        bio = c.is_link_in_bio(final_url)
        for link in scan["links"]:
            href = urljoin(final_url, link["href"])
            target = c.domain_of(href)
            key = href.split("#")[0].rstrip("/").lower()
            if target == site and _is_contact_link(href, link["text"]):
                if key not in seen:  # contact pages of this site go to the front of the queue
                    seen.add(key)
                    queue.insert(0, (href.split("#")[0], origin, depth + 1))
            elif bio and target != site and not c.is_social(href):
                push(href, origin, depth + 1)  # a link-in-bio page pointing at the creator's own site

    return {"creator_id": creator["creator_id"], "completed": True, "searches": searches,
            "pages": pages, "found": list(found.values())}


def _is_contact_link(href: str, text: str) -> bool:
    return bool(c.CONTACT_HINT.search(href) or c.CONTACT_HINT.search(text or ""))
