"""Web-search-based leadership discovery (fully Apollo-independent).

Finds company leadership by searching the web for:
  - "{company} CEO founder"
  - "{company} leadership team linkedin"
  - "{company} executives"
  - Individual title searches

Extracts:
  - Names + titles from search result snippets
  - LinkedIn profile URLs found nearby
  - Email addresses if mentioned in results
"""
from __future__ import annotations

import json
import logging
import re

from ddgs import DDGS

from core import cache as file_cache

logger = logging.getLogger(__name__)

# Leadership titles to match
TITLE_KEYWORDS = [
    "CEO", "CTO", "CFO", "COO", "CMO", "CPO", "CHRO", "CRO",
    "Chief Executive Officer", "Chief Technology Officer",
    "Chief Financial Officer", "Chief Operating Officer",
    "Chief Marketing Officer", "Chief Product Officer",
    "Chief Revenue Officer",
    "Founder", "Co-Founder", "Co-founder", "Cofounder",
    "President", "Managing Director", "Managing Partner",
    "Principal",
    "VP Sales", "VP of Sales", "Vice President of Sales",
    "VP Marketing", "VP of Marketing", "Vice President of Marketing",
    "VP Engineering", "VP of Engineering",
    "SVP Sales", "SVP of Sales", "SVP Marketing",
    "Head of Sales", "Head of Marketing", "Head of Partnerships",
    "Head of Growth", "Head of Business Development",
    "Head of People", "Head of Product",
    "Director of Sales", "Director of Marketing",
    "Director of Business Development",
    "Sales Director", "Marketing Director",
    "Partner Manager", "Partnerships Manager",
    "General Manager", "Operations Manager",
    "Regional Sales Manager", "Territory Manager",
]

_TITLE_PAT = "|".join(
    sorted([re.escape(t) for t in TITLE_KEYWORDS], key=len, reverse=True)
)

# "Name, Title" or "Name - Title"
_NAME_TITLE_RE = re.compile(
    r"\b([A-Z][a-z]{1,20}(?:\s[A-Z][a-z]{1,20}){1,2})"
    r"\s*[,\-\u2013\u2014]\s*"
    r"(" + _TITLE_PAT + r")",
)
# "Title Name" or "Title at Name"
_TITLE_NAME_RE = re.compile(
    r"(" + _TITLE_PAT + r")\s+"
    r"([A-Z][a-z]{1,20}(?:\s[A-Z][a-z]{1,20}){1,2})\b",
)

# LinkedIn profile URL pattern
_LINKEDIN_RE = re.compile(
    r"https?://(?:www\.)?linkedin\.com/in/[a-zA-Z0-9_\-\.]+/?",
    re.I,
)

# Email extraction pattern for results
_EMAIL_AT_DOMAIN_RE = re.compile(
    r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}",
)


def _classify_role(title: str) -> str:
    t = (title or "").lower()
    if any(w in t for w in (
        "ceo", "cto", "cfo", "coo", "cmo", "cpo",
        "founder", "president", "owner", "managing director", "managing partner",
    )):
        return "executive"
    if any(w in t for w in (
        "sales", "business development", "bd manager", "revenue", "account exec",
    )):
        return "sales"
    if any(w in t for w in ("partner", "alliance", "channel")):
        return "partnerships"
    if any(w in t for w in ("marketing", "growth", "demand gen", "brand")):
        return "marketing"
    return "other"


def find_leadership_via_search(
    company_name: str,
    domain: str,
    *,
    max_contacts: int = 8,
) -> list[dict]:
    """Find company leadership via web search.

    Returns: [{"name", "title", "role_category", "linkedin_url", "email", "source"}]
    """
    if not company_name or not domain:
        return []

    cache_key = f"web_leadership_{domain}"
    cached = file_cache.get("web", cache_key, ttl_hours=168)
    if cached is not None:
        try:
            return json.loads(cached)
        except Exception:
            pass

    from providers.contact_emails import _is_clean_name, _is_garbage_name

    # 3 highest-yield queries in priority order. We exit early once we
    # have enough candidates — each DDG call is 2-20s (rate-limited).
    queries = [
        f'"{company_name}" CEO founder leadership',
        f'"{company_name}" executives linkedin',
        f'{company_name} founder site:linkedin.com',
    ]

    try:
        ddgs = DDGS()
    except Exception:
        return []

    found: dict[str, dict] = {}
    ddg_failures = 0

    for query in queries:
        if len(found) >= max_contacts:
            break
        # If DDG keeps failing, bail out — likely rate-limited
        if ddg_failures >= 2:
            logger.debug("DDG rate-limited for %s, stopping early", domain)
            break
        try:
            results = ddgs.text(query, max_results=8)
        except Exception:
            ddg_failures += 1
            continue

        for r in results:
            hay = (r.get("title", "") or "") + ". " + (r.get("body", "") or "")
            href = r.get("href", "") or ""

            # Also capture any LinkedIn URL visible in this result
            linkedin_urls_in_snippet = _LINKEDIN_RE.findall(hay + " " + href)

            # Pattern 1: Name - Title
            for m in _NAME_TITLE_RE.finditer(hay):
                _add_candidate(
                    m.group(1), m.group(2), hay, href,
                    linkedin_urls_in_snippet, found, company_name, domain,
                )
            # Pattern 2: Title Name
            for m in _TITLE_NAME_RE.finditer(hay):
                _add_candidate(
                    m.group(2), m.group(1), hay, href,
                    linkedin_urls_in_snippet, found, company_name, domain,
                )

            # Also: if result URL IS a LinkedIn profile, extract name from title
            if "linkedin.com/in/" in href:
                # Title format: "Name - Title - Company | LinkedIn"
                li_title = r.get("title", "") or ""
                # Split on em/en-dashes and hyphens
                parts = re.split(r"\s*[-\u2013\u2014]\s*", li_title)
                # Expect [Name, Title, Company, "LinkedIn"] or [Name, Title, Company]
                if len(parts) >= 2:
                    potential_name = parts[0].strip()
                    potential_title = parts[1].strip() if len(parts) > 1 else ""
                    # Strip "| LinkedIn" suffix from title if present
                    potential_title = re.sub(r"\s*\|\s*LinkedIn\s*$", "", potential_title, flags=re.I)
                    if potential_name and potential_title:
                        _add_candidate(
                            potential_name,
                            potential_title[:80],
                            hay, href,
                            [href],  # The result URL IS the linkedin url
                            found, company_name, domain,
                        )

    contacts = list(found.values())[:max_contacts]

    try:
        file_cache.put("web", cache_key, json.dumps(contacts))
    except Exception:
        pass

    logger.info("Web leadership search: %d contacts for %s", len(contacts), domain)
    return contacts


def _add_candidate(
    name: str, title: str, snippet: str, source_url: str,
    linkedin_urls: list, found: dict, company_name: str, domain: str,
) -> None:
    from providers.contact_emails import _is_clean_name, _is_garbage_name

    name = name.strip()
    title = (title or "").strip()

    if not _is_clean_name(name):
        return
    if _is_garbage_name(name, domain):
        return
    if company_name.lower() in name.lower():
        return

    key = name.lower()
    if key in found:
        # Enrich existing entry with LinkedIn if we have one
        if linkedin_urls and not found[key]["linkedin_url"]:
            # Pick the most relevant LinkedIn URL (prefer ones matching the name)
            name_tokens = name.lower().replace(" ", "-")
            best_li = None
            for li in linkedin_urls:
                if name_tokens.split("-")[0] in li.lower():
                    best_li = li
                    break
            if not best_li:
                best_li = linkedin_urls[0]
            found[key]["linkedin_url"] = best_li
        return

    # Pick best LinkedIn URL for this name (prefer one containing first name)
    linkedin_url = ""
    if linkedin_urls:
        name_first = name.lower().split()[0] if name else ""
        for li in linkedin_urls:
            if name_first and name_first in li.lower():
                linkedin_url = li
                break
        if not linkedin_url:
            linkedin_url = linkedin_urls[0]

    # Also check for email mentioned in this snippet
    email = ""
    for m in _EMAIL_AT_DOMAIN_RE.finditer(snippet):
        e = m.group(0).lower()
        # Must be at target domain
        e_domain = e.split("@")[-1]
        target = domain.replace("www.", "").lower()
        if target in e_domain:
            # Skip obviously bad
            local = e.split("@")[0]
            if local not in ("noreply", "no-reply", "postmaster", "webmaster"):
                email = e
                break

    found[key] = {
        "name": name,
        "title": title[:200],
        "role_category": _classify_role(title),
        "linkedin_url": linkedin_url,
        "email": email,
        "source": source_url or "web search",
    }
