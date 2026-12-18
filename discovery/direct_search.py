"""Discover publicly listed creator contact emails through Exa or browser search."""
from __future__ import annotations

from urllib.parse import urljoin

from config import settings
from discovery import common as c

SOURCE = "direct_search"
CONFIRMED = {"channel_linked_site", "site_links_channel"}


def discover(page, creator: dict, hooks, yt_evidence: dict | None) -> dict:
    links = [
        url for link in (yt_evidence or {}).get("links", [])
        if (url := link.get("url", "")).startswith(("http://", "https://"))
        and (not c.is_social(url) or c.is_link_in_bio(url))
    ]
    evidence = {"creator_id": creator["creator_id"], "completed": True,
                "searches": [], "pages": [], "found": []}
    engines = c.search_engines()
    for engine in engines or [None]:
        hooks.check_stop()
        if engine == "exa":
            hooks.step("exa_email_lookup")
            try:
                contact = _exa_contact(creator, links, hooks)
            except c.ExaRequestError as exc:
                if len(engines) == 1:
                    raise
                hooks.log(str(exc))
                evidence["searches"].append({"provider": "exa", "error": str(exc)})
                continue
            evidence["searches"].append({"provider": "exa", "email": contact["email"] if contact else ""})
            if contact:
                evidence["found"].append(contact)
        else:
            found, pages, searches = _browse(page, creator, links, hooks, google=engine == "google")
            evidence["searches"].extend(searches)
            evidence["pages"].extend(pages)
            evidence["found"].extend(found)
        if evidence["found"]:
            break
    return evidence


def _exa_contact(creator: dict, links: list[str], hooks) -> dict | None:
    query = (
        f"Find one publicly listed business contact email for the YouTube creator "
        f"{creator['name']!r} ({creator['youtube_url']}). Use the exact channel to disambiguate. "
        "Prefer the creator's official contact page or management page. "
        "Return the published email address verbatim, without other text. "
        "If no source explicitly publishes a business contact email for this creator, return an empty string."
    )
    if links:
        query += " Websites listed by the channel: " + ", ".join(links[:5])
    data = c.exa_request("answer", {
        "query": query,
        "text": True,
        "outputSchema": {
            "type": "object",
            "properties": {"email": {"type": "string"}},
            "required": ["email"],
            "additionalProperties": False,
        },
    }, hooks)
    answer = data.get("answer")
    if not isinstance(answer, dict) or not isinstance(answer.get("email"), str):
        raise c.ExaRequestError("Exa returned an unexpected email answer.")
    email = answer["email"].strip().lower()
    if not email:
        hooks.log("Exa found no publicly listed business email.")
        return None
    if c.extract_emails(email) != [email] or c.is_junk(email):
        hooks.log("Exa returned an unusable email address.")
        return None
    citations = data.get("citations")
    if not isinstance(citations, list):
        raise c.ExaRequestError("Exa returned an email without source evidence.")
    for citation in citations:
        url = citation.get("url") or ""
        if url.startswith(("http://", "https://")) and email in c.extract_emails(citation.get("text") or ""):
            return {"email": email, "url": url, "identity": "unconfirmed",
                    "origin": "Exa Answer", "source": "exa_answer"}
    hooks.log("Exa's cited pages did not contain the returned email address.")
    return None


def _browse(page, creator: dict, links: list[str], hooks, *, google: bool) -> tuple[list[dict], list[dict], list[dict]]:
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
    for url in links:
        push(url, "channel", 0)

    # 2. Web search for the creator's own site.
    searches = []
    if google:
        hooks.step("web_search")
        name = creator["name"]
        for query in (f'"{name}" youtube contact email', f'"{name}" official website'):
            hooks.check_stop()
            results = c.google_search(page, query, hooks)
            searches.append({"provider": "google", "query": query, "results": results})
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

    return list(found.values()), pages, searches


def _is_contact_link(href: str, text: str) -> bool:
    return bool(c.CONTACT_HINT.search(href) or c.CONTACT_HINT.search(text or ""))
