"""Quick enrichment fallback — minimal scrape when full scraper times out.

Only fetches the domain's homepage with a tight 10s timeout, extracts:
 - Business name (from og:site_name, <title>, <h1>)
 - Description (from og:description, meta description)
 - Any visible emails on the homepage (regex only, no AI/fallback chain)

This runs when the full scrape_contacts() times out — ensures leads are
never completely empty.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass

import httpx
from selectolax.parser import HTMLParser

logger = logging.getLogger(__name__)

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)

EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")


@dataclass
class QuickResult:
    business_name: str = ""
    business_description: str = ""
    email: str = ""
    linkedin_url: str = ""


async def quick_enrich(domain: str, *, timeout: float = 10.0) -> QuickResult | None:
    """Fetch just the homepage, extract basics. Fast fallback when full scrape fails."""
    result = QuickResult()
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(connect=3.0, read=timeout - 3, write=3.0, pool=5.0),
            headers={"User-Agent": BROWSER_UA, "Accept": "text/html"},
            follow_redirects=True,
            verify=False,
        ) as client:
            resp = await client.get(f"https://{domain}/")
            if resp.status_code != 200 or len(resp.text) < 200:
                return None
            html = resp.text
    except Exception as e:
        logger.debug("Quick enrich %s failed: %s", domain, e)
        return None

    tree = HTMLParser(html)

    # Business name
    og_site = tree.css_first('meta[property="og:site_name"]')
    if og_site and (og_site.attributes.get("content") or "").strip():
        result.business_name = og_site.attributes["content"].strip()[:200]
    if not result.business_name:
        title = tree.css_first("title")
        if title:
            t = title.text(strip=True)
            for sep in (" | ", " - ", " – ", " :: "):
                if sep in t:
                    parts = [p.strip() for p in t.split(sep) if p.strip()]
                    if parts:
                        t = min(parts, key=len) if len(parts) > 1 else parts[0]
                    break
            result.business_name = t[:200]

    # Description
    og_desc = tree.css_first('meta[property="og:description"]')
    if og_desc and (og_desc.attributes.get("content") or "").strip():
        result.business_description = og_desc.attributes["content"].strip()[:500]
    if not result.business_description:
        meta = tree.css_first('meta[name="description"]')
        if meta and (meta.attributes.get("content") or "").strip():
            result.business_description = meta.attributes["content"].strip()[:500]

    # Emails (only at target domain)
    body = tree.body
    if body:
        text = body.text(separator=" ")
        # mailto links
        for a in tree.css("a[href]"):
            href = a.attributes.get("href") or ""
            if href.startswith("mailto:"):
                text += " " + href[7:].split("?")[0]
        # footer
        for footer in tree.css("footer, .footer, #footer"):
            text += " " + footer.text(separator=" ")

        target = domain.split(".")[0].lower()
        best_score = 0
        for m in EMAIL_RE.finditer(text):
            email = m.group(0).lower()
            # Must be at target domain
            if target not in email.split("@")[-1]:
                continue
            # Skip system addresses
            local = email.split("@")[0]
            if local in ("noreply", "no-reply", "donotreply", "postmaster",
                          "abuse", "bounce", "mailer-daemon"):
                continue
            # Prefer contact/info/sales over support
            score = 3
            if local.startswith(("contact", "hello", "info", "sales",
                                  "partnerships", "press", "media", "marketing")):
                score = 10
            elif local.startswith(("support", "help", "customerservice")):
                score = 2
            if score > best_score:
                best_score = score
                result.email = email

    # LinkedIn
    for match in re.finditer(
        r'https?://(?:www\.)?linkedin\.com/company/[a-zA-Z0-9_-]+/?',
        html, re.I,
    ):
        result.linkedin_url = match.group(0)
        break

    return result
