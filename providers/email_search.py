"""Search-based email discovery — finds emails mentioned on OTHER sites.

When a domain's website blocks scrapers (403) or doesn't publish emails,
we can still find emails by searching the web for mentions of "@domain.com".
Third-party sites (review sites, directories, press releases) often quote
the target company's emails.
"""
from __future__ import annotations

import json
import logging
import re

from ddgs import DDGS

from core import cache as file_cache

logger = logging.getLogger(__name__)

# Queries that surface email mentions of a target domain
SEARCH_TEMPLATES = [
    '"@{domain}"',
    '"{domain}" contact email',
    '"{domain}" sales email',
    '"{domain}" email address',
    '{domain} "info@" OR "sales@" OR "contact@" OR "hello@"',
]


def discover_emails_via_search(domain: str, max_emails: int = 10) -> list[dict]:
    """Search the web for emails containing @{domain}.

    Returns list of dicts: [{"email": "sales@domain.com", "source": "https://..."}].
    Results are cached for 48 hours.
    """
    cache_key = f"email_search_{domain}"
    cached = file_cache.get("search", cache_key, ttl_hours=72)
    if cached is not None:
        try:
            return json.loads(cached)
        except Exception:
            pass

    pattern = re.compile(
        r"[a-zA-Z0-9._%+-]+@" + re.escape(domain),
        re.IGNORECASE,
    )

    found: dict[str, str] = {}  # email -> source URL

    try:
        ddgs = DDGS()
    except Exception as e:
        logger.warning("DDGS init failed: %s", e)
        return []

    for tmpl in SEARCH_TEMPLATES:
        if len(found) >= max_emails:
            break

        query = tmpl.format(domain=domain)
        try:
            results = ddgs.text(query, max_results=15)
        except Exception as e:
            logger.debug("Search failed for '%s': %s", query, e)
            continue

        for r in results:
            haystack = " ".join([
                r.get("title", "") or "",
                r.get("body", "") or "",
                r.get("href", "") or "",
            ])
            for match in pattern.findall(haystack):
                email = match.lower().strip()
                # Skip unreasonable matches
                if len(email) > 100 or ".." in email:
                    continue
                if email not in found:
                    found[email] = r.get("href", "") or ""

    results_list = [{"email": e, "source": src} for e, src in found.items()]
    file_cache.put("search", cache_key, json.dumps(results_list))
    logger.info("Search found %d email(s) for %s", len(results_list), domain)
    return results_list
