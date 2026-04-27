"""Extract emails + LinkedIn URLs from a domain's pages.

Strategy:
1. Fetch homepage + contact pages with browser-like User-Agent
2. Try both https:// and http:// (some sites don't have SSL)
3. Extract emails from: body text, mailto: links, JSON-LD, Cloudflare-encoded, obfuscated
4. Extract LinkedIn URLs from all scraped pages
5. Detect contact forms
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field

import httpx
from selectolax.parser import HTMLParser

logger = logging.getLogger(__name__)

# Pool of browser-like UAs for rotation / retry
BROWSER_UAS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:126.0) Gecko/20100101 Firefox/126.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15",
]
BROWSER_UA = BROWSER_UAS[0]


@dataclass
class ScrapedContact:
    email: str | None = None
    email_source: str | None = None
    email_confidence: float = 0.0
    linkedin_url: str | None = None
    contact_form_url: str | None = None
    all_emails: list[dict] = field(default_factory=list)
    # Business details
    business_name: str | None = None
    business_description: str | None = None
    industry: str | None = None
    # Phone
    phone: str | None = None
    phone_source: str | None = None
    # Specific people found on team/about pages
    sales_contacts: list = field(default_factory=list)


# Pages to scrape — trimmed to highest-yield paths for speed
SCRAPE_PATHS = [
    "/",
    "/contact",
    "/contact-us",
    "/about",
    "/about-us",
    "/team",
    "/our-team",
    "/leadership",
    "/company",
    "/company/contact",
    "/press",
    "/partners",
    "/partnerships",
    "/advertise",
    "/affiliate",
    "/careers",
    "/privacy",
    "/legal",
    "/imprint",
    "/sales",
    "/support",
    "/help",
    "/reach-us",
    "/get-in-touch",
    "/call-us",
    "/locations",
    "/offices",
]

PREFERRED_PREFIXES = {
    # Premium outreach targets (0.85-0.95)
    "editor": 0.95, "editorial": 0.95,
    "partnerships": 0.95, "partner": 0.92,
    "outreach": 0.92, "press": 0.88, "media": 0.88,
    "pitches": 0.88, "advertise": 0.88, "sponsor": 0.88,
    "collab": 0.88, "business": 0.82, "marketing": 0.82,
    # Good general contacts (0.70-0.80)
    "contact": 0.80, "hello": 0.78, "info": 0.72,
    "team": 0.72, "hi": 0.72, "sales": 0.72,
    # Founder-like (typically first names)
    "tips": 0.70, "ceo": 0.85, "founder": 0.85,
    # Low-priority but KEEP as fallback (0.20-0.40)
    # These are returned only if nothing better is found.
    "support": 0.35, "help": 0.35, "helpdesk": 0.30,
    "customercare": 0.35, "customerservice": 0.35,
    "service": 0.30, "billing": 0.25, "care": 0.30,
    # Privacy/legal/security — low priority
    "privacy": 0.20, "security": 0.20, "legal": 0.25,
    "dpo": 0.20, "compliance": 0.20,
}

# ONLY these prefixes are completely rejected (automated / never monitored)
SKIP_PREFIXES = {
    "noreply", "no-reply", "donotreply", "do-not-reply",
    "postmaster", "mailer-daemon", "bounce", "bounces",
    "unsubscribe", "abuse", "spam", "phishing",
    "webmaster", "hostmaster", "admin", "administrator",
    "root", "system", "daemon",
}

SKIP_DOMAINS = {
    "sentry.io", "wixpress.com", "example.com", "example.org",
    "cloudflare.com", "googleadservices.com", "googleapis.com",
    "gravatar.com", "wp.com", "wordpress.com", "w3.org",
    "schema.org", "facebook.com", "twitter.com", "google.com",
    "gstatic.com", "bootstrapcdn.com", "jsdelivr.net",
    "sentry-next.wixpress.com", "cloudflareinsights.com",
}

EMAIL_REGEX = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")

OBFUSCATED_PATTERNS = [
    (re.compile(r"\b([a-zA-Z0-9._%+-]+)\s*\[at\]\s*([a-zA-Z0-9.-]+)\s*\[dot\]\s*([a-zA-Z]{2,})\b", re.I),
     lambda m: f"{m.group(1)}@{m.group(2)}.{m.group(3)}"),
    (re.compile(r"\b([a-zA-Z0-9._%+-]+)\s*\(at\)\s*([a-zA-Z0-9.-]+)\s*\(dot\)\s*([a-zA-Z]{2,})\b", re.I),
     lambda m: f"{m.group(1)}@{m.group(2)}.{m.group(3)}"),
    (re.compile(r"\b([a-zA-Z0-9._%+-]+)\s+at\s+([a-zA-Z0-9.-]+)\s+dot\s+([a-zA-Z]{2,})\b", re.I),
     lambda m: f"{m.group(1)}@{m.group(2)}.{m.group(3)}"),
]

LINKEDIN_RE = re.compile(
    r'https?://(?:www\.)?linkedin\.com/(?:in|company)/[a-zA-Z0-9_-]+/?',
    re.I,
)

# ── Phone extraction ─────────────────────────────────────────────────────────

# North American: (555) 555-5555 / 555-555-5555 / +1 555 555 5555 / 1.555.555.5555
_PHONE_NA = (
    r'\+?1?[\s.\-]?\(?\d{3}\)?[\s.\-]\d{3}[\s.\-]\d{4}'
    r'(?:[\s]?(?:ext|x|ext\.)[\s]?\d{1,6})?'
)
# International: +44 20 7946 0958 / +49 30 1234567 / +61 2 9999 9999 etc.
_PHONE_INTL = r'\+[1-9]\d{0,2}[\s.\-]\d{2,4}[\s.\-]\d{2,4}(?:[\s.\-]\d{2,6})?'
# Compact digit strings: 0800-123-4567, 1800123456 (freephone patterns)
_PHONE_FREEPHONE = r'(?:0800|0808|0844|0845|0870|1800|1300|1900)\s?[\d\s\-\.]{6,12}'

PHONE_RE = re.compile(
    r'(?<!\d)(?:' + _PHONE_NA + r'|' + _PHONE_INTL + r'|' + _PHONE_FREEPHONE + r')(?!\d)',
    re.I,
)
# tel: href — captures everything after "tel:" including + and digits
TEL_LINK_RE = re.compile(r'href=["\']tel:([\+\d\s().\/\-]{7,30})["\']', re.I)
# itemprop="telephone" microdata
ITEMPROP_TEL_RE = re.compile(
    r'itemprop=["\']telephone["\'][^>]*content=["\']([^"\']{7,30})["\']'
    r'|content=["\']([^"\']{7,30})["\'][^>]*itemprop=["\']telephone["\']',
    re.I,
)
# aria-label / data-phone attributes
DATA_PHONE_RE = re.compile(
    r'(?:data-phone|data-tel|data-number|aria-label=["\'][^"\']*phone[^"\']*)["\']([+\d\s().\/\-]{7,25})["\']',
    re.I,
)


def extract_phone_from_html(html: str, page_url: str) -> tuple[str, str] | tuple[None, None]:
    """Return (phone, source_url) or (None, None).

    Only returns phones from high-confidence structural sources — never raw
    body text regex, which produces too many false positives (zip codes,
    dates, account numbers, etc.).

    Priority:
    1. tel: href links         — most reliable (site explicitly linked it)
    2. JSON-LD telephone       — structured business data
    3. itemprop=telephone      — schema.org microdata
    4. data-phone/data-tel     — explicit data attributes
    5. <address> tag text      — semantic HTML for contact info
    6. Context-aware section   — number preceded by phone/tel/call keyword
    """
    # 1. tel: links
    for m in TEL_LINK_RE.finditer(html):
        raw = m.group(1).strip()
        cleaned = _normalize_phone(raw)
        if cleaned:
            return cleaned, page_url

    tree = HTMLParser(html)

    # 2. JSON-LD structured data
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.text())
            phone = _walk_jsonld_phone(data)
            if phone:
                return phone, page_url
        except Exception:
            pass

    # 3. itemprop="telephone" microdata (attribute form)
    for m in ITEMPROP_TEL_RE.finditer(html):
        raw = (m.group(1) or m.group(2) or "").strip()
        cleaned = _normalize_phone(raw)
        if cleaned:
            return cleaned, page_url

    # itemprop nodes (node text / content attr)
    for node in tree.css('[itemprop="telephone"]'):
        raw = (node.attributes.get("content") or node.text(strip=True) or "").strip()
        cleaned = _normalize_phone(raw)
        if cleaned:
            return cleaned, page_url

    # 4. data-phone / data-tel attributes
    for m in DATA_PHONE_RE.finditer(html):
        raw = m.group(1).strip()
        cleaned = _normalize_phone(raw)
        if cleaned:
            return cleaned, page_url

    body = tree.body
    if body is None:
        return None, None

    # 5. <address> tags — semantic contact blocks
    for node in tree.css("address"):
        ph = _first_valid_phone(node.text(separator=" "))
        if ph:
            return ph, page_url

    # 6. Context-aware: number only accepted when a phone-label keyword
    #    appears within 80 characters before it in the same text block.
    PHONE_CONTEXT_RE = re.compile(
        r'(?:phone|telephone|tel|call us|mobile|cell|direct|hotline|fax|reach us)'
        r'.{0,80}?' +
        r'(?:' + _PHONE_NA + r'|' + _PHONE_INTL + r'|' + _PHONE_FREEPHONE + r')',
        re.I | re.S,
    )
    high_signal_selectors = (
        "header, .header, #header",
        "footer, .footer, #footer",
        "[class*='contact'], [id*='contact']",
        "[class*='phone'], [id*='phone'], [class*='tel'], [id*='tel']",
        ".site-info, .company-info, .business-info",
    )
    for selector in high_signal_selectors:
        try:
            for node in tree.css(selector):
                text = node.text(separator=" ")
                m = PHONE_CONTEXT_RE.search(text)
                if m:
                    ph = _first_valid_phone(m.group(0))
                    if ph:
                        return ph, page_url
        except Exception:
            pass

    return None, None


def _walk_jsonld_phone(obj) -> str | None:
    if isinstance(obj, dict):
        # Direct telephone fields
        for key in ("telephone", "phone", "faxNumber"):
            val = obj.get(key)
            if isinstance(val, str) and val.strip():
                cleaned = _normalize_phone(val.strip())
                if cleaned:
                    return cleaned
        # contactPoint sub-object
        cp = obj.get("contactPoint")
        if cp:
            result = _walk_jsonld_phone(cp)
            if result:
                return result
        # Recurse into all values
        for value in obj.values():
            result = _walk_jsonld_phone(value)
            if result:
                return result
    elif isinstance(obj, list):
        for item in obj:
            result = _walk_jsonld_phone(item)
            if result:
                return result
    return None


def _first_valid_phone(text: str) -> str | None:
    for m in PHONE_RE.finditer(text):
        cleaned = _normalize_phone(m.group(0))
        if cleaned:
            return cleaned
    return None


# Example/placeholder numbers to reject
_FAKE_NUMBERS = {
    "5555555555", "1234567890", "0000000000", "9999999999",
    "1112223333", "5551234567", "1231231234", "0123456789",
    "1111111111", "2222222222", "3333333333", "4444444444",
    "6666666666", "7777777777", "8888888888",
}

# Prefixes that indicate test / example numbers
_FAKE_PREFIXES = ("555-01", "555-02", "555-03", "555-04", "555-05",
                  "555-06", "555-07", "555-08", "555-09")


def _normalize_phone(raw: str) -> str | None:
    """Normalize a phone string; return None if it looks fake or malformed."""
    cleaned = raw.strip().strip(".,;:").strip()
    # Collapse excess whitespace
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    # Must have 7–15 digits
    digits = re.sub(r"\D", "", cleaned)
    if len(digits) < 7 or len(digits) > 15:
        return None
    if digits in _FAKE_NUMBERS:
        return None
    # Reject all-same-digit strings (e.g. 0000000000)
    if len(set(digits)) <= 2:
        return None
    # Reject Hollywood 555-0xxx numbers
    for fp in _FAKE_PREFIXES:
        if fp in cleaned:
            return None
    # Must start with digit, +, (, or space — not a letter
    if cleaned and cleaned[0].isalpha():
        return None
    return cleaned


def score_email(email: str) -> float:
    """Score an email by outreach value. Score 0 = skip, higher = better.

    We keep low-quality emails (support@, privacy@, etc.) with low scores
    so they serve as FALLBACK when a site doesn't expose better ones.
    """
    local = email.split("@", 1)[0].lower()
    domain = email.split("@", 1)[1].lower() if "@" in email else ""

    # Hard rejects
    if local in SKIP_PREFIXES:
        return 0.0
    if any(skip in domain for skip in SKIP_DOMAINS):
        return 0.0
    if any(ext in domain for ext in (".png", ".jpg", ".svg", ".gif", ".css", ".js")):
        return 0.0

    # Exact prefix match (most specific wins)
    if local in PREFERRED_PREFIXES:
        return PREFERRED_PREFIXES[local]

    # Prefix start-with match (for cases like "salesops@...")
    for prefix, score in PREFERRED_PREFIXES.items():
        if local.startswith(prefix):
            return score

    # Short alphabetic local = likely first name (founder's email)
    if len(local) <= 15 and local.isalpha():
        return 0.70

    # Short with separator = likely "first.last" or "first-last" = direct person
    if len(local) <= 25 and re.match(r"^[a-z]+[._-][a-z]+$", local):
        return 0.75

    # Generic fallback - keep it but score low
    return 0.50


def extract_emails_from_text(text: str) -> set[str]:
    """Extract emails from plain text including obfuscated patterns."""
    emails: set[str] = set()
    for match in EMAIL_REGEX.finditer(text):
        emails.add(match.group(0).lower())
    for pattern, builder in OBFUSCATED_PATTERNS:
        for match in pattern.finditer(text):
            try:
                emails.add(builder(match).lower())
            except Exception:
                pass
    return emails


def _decode_cf_email(encoded: str) -> str | None:
    """Decode Cloudflare email obfuscation."""
    try:
        r = int(encoded[:2], 16)
        return "".join(chr(int(encoded[i:i + 2], 16) ^ r) for i in range(2, len(encoded), 2))
    except Exception:
        return None


def _extract_jsonld_emails(html: str) -> set[str]:
    """Extract emails from JSON-LD structured data."""
    emails: set[str] = set()
    tree = HTMLParser(html)
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.text())
            _walk_jsonld(data, emails)
        except Exception:
            pass
    return emails


def _walk_jsonld(obj, emails: set[str]) -> None:
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key.lower() in ("email", "contactpoint"):
                if isinstance(value, str) and "@" in value:
                    emails.add(value.replace("mailto:", "").strip().lower())
            _walk_jsonld(value, emails)
    elif isinstance(obj, list):
        for item in obj:
            _walk_jsonld(item, emails)


def _extract_business_info(tree: HTMLParser) -> dict:
    """Extract business name, description, and signals from HTML."""
    info = {"name": None, "description": None, "industry": None}

    # Business name: prefer og:site_name, then <title>, then <h1>
    og_site = tree.css_first('meta[property="og:site_name"]')
    if og_site and og_site.attributes.get("content"):
        info["name"] = og_site.attributes["content"].strip()[:200]

    if not info["name"]:
        title = tree.css_first("title")
        if title:
            text = title.text(strip=True)
            # Clean common suffixes
            for sep in (" | ", " - ", " – ", " — ", " :: "):
                if sep in text:
                    parts = text.split(sep)
                    # Heuristic: shortest part is usually the brand
                    parts = [p.strip() for p in parts if p.strip()]
                    if parts:
                        text = min(parts, key=len) if len(parts) > 1 else parts[0]
                    break
            info["name"] = text[:200]

    if not info["name"]:
        h1 = tree.css_first("h1")
        if h1:
            info["name"] = h1.text(strip=True)[:200]

    # Description: prefer og:description, then meta description
    og_desc = tree.css_first('meta[property="og:description"]')
    if og_desc and og_desc.attributes.get("content"):
        info["description"] = og_desc.attributes["content"].strip()[:500]

    if not info["description"]:
        meta_desc = tree.css_first('meta[name="description"]')
        if meta_desc and meta_desc.attributes.get("content"):
            info["description"] = meta_desc.attributes["content"].strip()[:500]

    return info


def _extract_contact_form(tree: HTMLParser, page_url: str) -> str | None:
    """Detect if page has a contact form."""
    for form in tree.css("form"):
        action = form.attributes.get("action") or ""
        inputs = form.css("input, textarea")
        parts = []
        for inp in inputs:
            n = inp.attributes.get("name") or ""
            t = inp.attributes.get("type") or ""
            parts.append((n + " " + t).lower())
        field_names = " ".join(parts)
        if any(kw in field_names for kw in ("email", "message", "contact", "subject")):
            if action and action.startswith("http"):
                return action
            return page_url
    return None


async def _fetch_page(client: httpx.AsyncClient, url: str) -> str | None:
    """Fetch a page. Smart retry — only retry 403 or network errors.

    404/410/etc: accept failure immediately (page doesn't exist).
    403: retry once with different UA (site may be blocking).
    Network error: retry once with HTTP fallback.
    """
    # Attempt 1: default client settings
    try:
        resp = await client.get(url)
        if resp.status_code == 200 and len(resp.text) > 200:
            return resp.text
        # 403 — site blocking, retry with different UA
        if resp.status_code == 403:
            try:
                alt_ua = BROWSER_UAS[1]
                resp = await client.get(url, headers={"User-Agent": alt_ua})
                if resp.status_code == 200 and len(resp.text) > 200:
                    return resp.text
            except Exception:
                pass
        # 404/410/etc: accept failure, don't waste more time
        return None
    except Exception:
        pass

    # Network exception: try HTTP fallback once (for cert issues)
    if url.startswith("https://"):
        try:
            http_url = "http://" + url[8:]
            resp = await client.get(http_url)
            if resp.status_code == 200 and len(resp.text) > 200:
                return resp.text
        except Exception:
            pass

    return None


def _extract_all_from_html(html: str, page_url: str, best_emails: dict, linkedin_urls: set, phones: list | None = None) -> str | None:
    """Extract emails, LinkedIn URLs, contact form, and phones from an HTML page.
    Returns contact_form_url if found, else None.
    """
    tree = HTMLParser(html)
    body = tree.body
    if body is None:
        return None

    # Collect all text sources — body text, attributes, structured data
    text_parts = [body.text(separator=" ")]

    # Cloudflare email-protection
    for node in tree.css(".__cf_email__"):
        encoded = node.attributes.get("data-cfemail", "")
        if encoded:
            decoded = _decode_cf_email(encoded)
            if decoded:
                text_parts.append(decoded)
    # Also check data-cfemail on any element
    for node in tree.css("[data-cfemail]"):
        encoded = node.attributes.get("data-cfemail", "")
        if encoded:
            decoded = _decode_cf_email(encoded)
            if decoded:
                text_parts.append(decoded)

    # mailto: links — check ALL href-bearing elements
    for node in tree.css("[href]"):
        href = node.attributes.get("href") or ""
        if href and href.startswith("mailto:"):
            email_raw = href[7:].split("?")[0].strip()
            if email_raw:
                text_parts.append(email_raw)

    # Footer: explicitly extract text from footer elements
    for footer in tree.css("footer, .footer, #footer, [class*='footer']"):
        text_parts.append(footer.text(separator=" "))

    # Meta tags
    for meta in tree.css("meta[content]"):
        content = meta.attributes.get("content") or ""
        if content and "@" in content:
            text_parts.append(content)

    # data-* attributes
    for node in tree.css("[data-email], [data-contact], [data-mail]"):
        for attr in ("data-email", "data-contact", "data-mail"):
            v = node.attributes.get(attr) or ""
            if v and "@" in v:
                text_parts.append(v)

    # Image alt text
    for img in tree.css("img[alt]"):
        alt = img.attributes.get("alt") or ""
        if alt and "@" in alt:
            text_parts.append(alt)

    # JSON-LD structured data
    for e in _extract_jsonld_emails(html):
        text_parts.append(e)

    # Merge all text sources
    text = " ".join(text_parts)

    # Extract and score emails
    for email in extract_emails_from_text(text):
        sc = score_email(email)
        if sc > 0:
            if email not in best_emails or sc > best_emails[email]["score"]:
                best_emails[email] = {"score": sc, "source": page_url}

    # LinkedIn URLs — check both in HTML and attribute values
    for match in LINKEDIN_RE.finditer(html):
        linkedin_urls.add(match.group(0))

    # Phone — extract and add to phones list if provided
    if phones is not None:
        ph, _ = extract_phone_from_html(html, page_url)
        if ph:
            phones.append((ph, page_url))

    # Contact form
    return _extract_contact_form(tree, page_url)


async def scrape_contacts(domain: str) -> ScrapedContact:
    """Scrape a domain's public pages for contact information.

    Fetches pages in parallel (all paths concurrently) for speed.
    Also tries common subdomains (blog., www.) for additional coverage.
    """
    import asyncio as _asyncio

    result = ScrapedContact()
    best_emails: dict[str, dict] = {}
    linkedin_urls: set[str] = set()
    phones: list[tuple[str, str]] = []

    # Build URL list: main domain + common subdomains for key paths
    urls = [f"https://{domain}{path}" for path in SCRAPE_PATHS]
    # Add blog subdomain if main domain doesn't already have 'blog' in it
    if "blog" not in domain.split(".")[0]:
        urls.append(f"https://blog.{domain}/")
        urls.append(f"https://blog.{domain}/about")

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(connect=5.0, read=8.0, write=5.0, pool=10.0),
        headers={
            "User-Agent": BROWSER_UA,
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "en-US,en;q=0.9",
        },
        follow_redirects=True,
        verify=False,
        limits=httpx.Limits(max_connections=4, max_keepalive_connections=4),
        http2=False,
    ) as client:
        # Throttle concurrency — hitting the same host with 19 simultaneous
        # requests often results in server-side rate limiting. Limit to 4 at a time.
        sem = _asyncio.Semaphore(4)

        async def _fetch_with_sem(u):
            async with sem:
                return await _fetch_page(client, u)

        tasks = [_fetch_with_sem(u) for u in urls]
        results_html = await _asyncio.gather(*tasks, return_exceptions=True)

        # Lazy import to avoid circular dep
        from providers.contacts import extract_contacts_from_html, SalesContact

        all_sales_contacts = []
        seen_contact_keys = set()
        team_page_htmls = []  # collect for AI fallback

        # Process each result
        for url, html in zip(urls, results_html):
            if not html or isinstance(html, Exception):
                continue
            form_url = _extract_all_from_html(html, url, best_emails, linkedin_urls, phones)
            if form_url and not result.contact_form_url:
                result.contact_form_url = form_url

            # Extract business info from homepage
            if url.endswith(f"{domain}/") or url == f"https://{domain}":
                if not result.business_name or not result.business_description:
                    tree = HTMLParser(html)
                    info = _extract_business_info(tree)
                    if info["name"] and not result.business_name:
                        result.business_name = info["name"]
                    if info["description"] and not result.business_description:
                        result.business_description = info["description"]

            # Extract sales contacts from team/about/contact-type pages
            is_team_page = any(p in url.lower() for p in (
                "team", "about", "staff", "people", "leadership",
                "contact", "bio", "author", "press", "sales",
                "partners", "advertise",
            ))
            if is_team_page:
                try:
                    page_contacts = extract_contacts_from_html(html, url)
                    for pc in page_contacts:
                        key = (pc.name.lower(), pc.email.lower())
                        if key == ("", "") or key in seen_contact_keys:
                            continue
                        seen_contact_keys.add(key)
                        all_sales_contacts.append(pc)
                except Exception as e:
                    logger.debug("Contact extraction failed for %s: %s", url, e)

                # Save page text for AI fallback if regex found nothing
                try:
                    tree = HTMLParser(html)
                    body = tree.body
                    if body:
                        page_text = body.text(separator=" ", strip=True)
                        if 100 < len(page_text) < 20000:
                            team_page_htmls.append((url, page_text))
                except Exception:
                    pass

        # ── AI contact extraction: ALWAYS run on team pages for richer data ──
        if team_page_htmls:
            try:
                from core.ai import extract_contacts_ai, is_ai_enabled
                if is_ai_enabled():
                    def _team_priority(u):
                        u_lower = u.lower()
                        for i, kw in enumerate(("leadership", "team", "our-team", "about", "people", "staff")):
                            if kw in u_lower:
                                return i
                        return 99
                    sorted_pages = sorted(team_page_htmls, key=lambda x: _team_priority(x[0]))

                    for url, page_text in sorted_pages[:2]:
                        ai_contacts = extract_contacts_ai(page_text, url)
                        from providers.contact_emails import _is_garbage_name, _is_clean_name
                        for ac in ai_contacts:
                            name = ac.get("name", "").strip()
                            email = ac.get("email", "").strip().lower()
                            if not name or len(name) < 3:
                                continue
                            if _is_garbage_name(name, domain):
                                continue
                            if not _is_clean_name(name):
                                continue
                            key = (name.lower(), email)
                            if key in seen_contact_keys:
                                continue
                            seen_contact_keys.add(key)
                            sc = SalesContact(
                                name=name[:200],
                                title=ac.get("title", "")[:200],
                                role_category=ac.get("role_category", "other"),
                                email=email[:200],
                                linkedin_url="",
                                source_url=url,
                                confidence=0.85,
                            )
                            all_sales_contacts.append(sc)
            except Exception as e:
                logger.debug("AI contact extraction failed for %s: %s", domain, e)

        # Web leadership search runs in the task runner (AFTER this function)
        # so it doesn't block scrape_contacts timeout.

        # ── Per-contact email discovery via web search ──
        # For contacts with names but no emails, search "Name @domain"
        # (NO pattern generation — user wants only real emails from real sources)
        if all_sales_contacts:
            for sc in all_sales_contacts:
                if sc.email or not sc.name:
                    continue
                try:
                    from providers.contact_emails import find_email_via_search
                    guesses = find_email_via_search(sc.name, domain)
                    if guesses:
                        best = guesses[0]
                        sc.email = best.email
                        sc.source_url = best.source
                        sc.confidence = min(sc.confidence, best.confidence)
                except Exception:
                    pass

        # ── FINAL FILTER ──
        # Keep contacts with a valid name. Contact method (email/LinkedIn)
        # is preferred but not required — name + title alone is useful for
        # lookup (Google/LinkedIn search).
        # NO pattern-inferred emails (user request).
        try:
            from providers.contact_emails import _is_clean_name, _is_garbage_name
            cleaned = []
            for sc in all_sales_contacts:
                if not sc.name:
                    continue
                if _is_garbage_name(sc.name, domain):
                    continue
                if not _is_clean_name(sc.name):
                    continue
                # Reject pattern-inferred emails (but keep the contact)
                if "pattern" in (sc.source_url or "").lower():
                    sc.email = ""
                cleaned.append(sc)
            all_sales_contacts = cleaned
        except Exception as e:
            logger.debug("Final contact filter failed: %s", e)

        result.sales_contacts = all_sales_contacts

        # ── FALLBACK CHAIN (only runs if regex found no emails) ──────

        # 1. Web search — fast, reliable, works even on blocked domains
        if not best_emails:
            try:
                from providers.email_search import discover_emails_via_search
                search_results = discover_emails_via_search(domain, max_emails=8)
                for sr in search_results:
                    email = sr["email"].strip().lower()
                    if not email or "@" not in email:
                        continue
                    if email.split("@")[1] != domain:
                        continue
                    sc = score_email(email)
                    if sc <= 0:
                        continue
                    sc = max(sc - 0.1, 0.2)
                    if email not in best_emails or sc > best_emails[email]["score"]:
                        best_emails[email] = {
                            "score": sc,
                            "source": sr.get("source") or f"web search for @{domain}",
                        }
                if best_emails:
                    logger.info("Search fallback found %d email(s) for %s",
                                len(best_emails), domain)
            except Exception as e:
                logger.debug("Search-based email fallback failed for %s: %s", domain, e)

        # 2. AI extraction from team/contact page text — slower, more flaky
        if not best_emails and team_page_htmls:
            try:
                from core.ai import extract_emails_ai, is_ai_enabled
                if is_ai_enabled():
                    for url, page_text in team_page_htmls[:1]:  # just 1 page to save time
                        ai_emails = extract_emails_ai(page_text, domain)
                        for ae in ai_emails:
                            email = ae.get("email", "").strip().lower()
                            if not email or "@" not in email:
                                continue
                            if domain not in email.split("@")[1]:
                                continue
                            sc = score_email(email)
                            if sc <= 0:
                                continue
                            if email not in best_emails or sc > best_emails[email]["score"]:
                                best_emails[email] = {"score": sc, "source": url}
                        if best_emails:
                            break
            except Exception as e:
                logger.debug("AI email fallback failed for %s: %s", domain, e)

        # 3. MX-verified pattern fallback — if site truly has NO email anywhere,
        # try common patterns and verify they at least have MX records
        if not best_emails:
            try:
                from providers.email_patterns import discover_pattern_emails
                pattern_emails = discover_pattern_emails(domain)
                for pe in pattern_emails:
                    email = pe["email"]
                    sc = score_email(email)
                    if sc <= 0:
                        continue
                    # Pattern emails are lower confidence than scraped
                    sc = min(sc, 0.4)
                    best_emails[email] = {
                        "score": sc,
                        "source": f"pattern: {pe['reason']}",
                    }
                if best_emails:
                    logger.info("Pattern fallback suggested %d email(s) for %s",
                                len(best_emails), domain)
            except Exception as e:
                logger.debug("Pattern email fallback failed for %s: %s", domain, e)

    # Build final result
    if best_emails:
        sorted_emails = sorted(best_emails.items(), key=lambda x: -x[1]["score"])
        best_email, best_data = sorted_emails[0]
        result.email = best_email
        result.email_source = best_data["source"]
        result.email_confidence = best_data["score"]
        result.all_emails = [
            {"email": e, "score": d["score"], "source": d["source"]}
            for e, d in sorted_emails
        ]

    if linkedin_urls:
        # Prefer company pages over personal profiles
        for li_url in linkedin_urls:
            if "/company/" in li_url:
                result.linkedin_url = li_url
                break
        if not result.linkedin_url:
            result.linkedin_url = next(iter(linkedin_urls))

    # Best phone — prefer contact/homepage sources over others
    if phones:
        preferred_paths = ("/contact", "/about", "/")
        for ph, src in phones:
            if any(p in src for p in preferred_paths):
                result.phone = ph
                result.phone_source = src
                break
        if not result.phone:
            result.phone, result.phone_source = phones[0]

    logger.info(
        "Scraped %s: %d emails, phone=%s, linkedin=%s, form=%s",
        domain, len(best_emails),
        bool(result.phone), bool(result.linkedin_url), bool(result.contact_form_url),
    )
    return result


