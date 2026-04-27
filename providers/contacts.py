"""Extract specific sales contacts (name + title + email) from team/about pages.

Strategies:
1. Schema.org Person structured data (most reliable)
2. Sales / team page heuristic extraction (pattern matching)
3. "Bio card" patterns (name near title near email)
4. LinkedIn profile pages linked to a specific person
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

from selectolax.parser import HTMLParser

logger = logging.getLogger(__name__)


@dataclass
class SalesContact:
    name: str = ""
    title: str = ""
    role_category: str = "other"
    email: str = ""
    phone: str = ""
    linkedin_url: str = ""
    source_url: str = ""
    confidence: float = 0.5


# Titles that indicate valuable sales/BD contacts
ROLE_CATEGORY_KEYWORDS = {
    "sales": (
        "sales", "account executive", "account manager", "business development",
        "bd manager", "sdr", "bdr", "revenue",
    ),
    "partnerships": (
        "partnership", "partner manager", "alliances", "affiliate manager",
        "channel manager", "partner success",
    ),
    "marketing": (
        "marketing", "growth", "demand gen", "cmo", "brand", "content lead",
        "marketing manager", "marketing director",
    ),
    "executive": (
        "ceo", "founder", "co-founder", "cofounder", "cto", "cfo", "coo",
        "president", "managing director", "owner",
    ),
    "editorial": (
        "editor", "editor-in-chief", "editorial", "journalist", "writer",
        "contributor", "head of content",
    ),
    "support": (
        "support", "customer success", "customer service", "help desk",
    ),
}

TITLE_WORDS = [
    "ceo", "cto", "cfo", "coo", "founder", "cofounder", "co-founder",
    "president", "director", "manager", "head of", "vp", "vice president",
    "lead", "specialist", "analyst", "coordinator", "associate",
    "editor", "journalist", "writer", "reporter", "contributor",
    "sales", "marketing", "partnerships", "business development",
    "growth", "success", "strategy",
]

# Regex for finding person cards in HTML text
EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")

# Name pattern: 2-3 capitalized words
NAME_RE = re.compile(
    r"\b([A-Z][a-zA-Z']{1,30}(?:\s[A-Z][a-zA-Z']{1,30}){1,3})\b"
)


def _classify_role(title: str) -> str:
    """Categorize role based on title text."""
    t = (title or "").lower()
    for category, keywords in ROLE_CATEGORY_KEYWORDS.items():
        for kw in keywords:
            if kw in t:
                return category
    return "other"


NON_NAME_WORDS = {
    # Common UI/content words that look name-like but aren't
    "register", "now", "sign", "up", "login", "logout", "click", "here",
    "read", "more", "learn", "see", "all", "new", "old", "fresh",
    "work", "service", "services", "product", "products", "solution",
    "solutions", "platform", "tool", "tools", "feature", "features",
    "case", "study", "studies", "customer", "customers", "client",
    "jira", "confluence", "trello", "slack", "gmail", "outlook",
    "convince", "manager", "section", "get", "started", "buy", "price",
    "help", "center", "page", "home", "blog", "about", "contact",
    "company", "team", "our", "your", "the", "and", "of", "for",
    "with", "about", "from", "support", "free", "trial",
    "emmy", "award", "oscar", "grammy", "tony",
    # Role labels that get extracted as names
    "admin", "administrator", "staff", "editor", "author",
    "contributing", "writer", "reporter", "correspondent",
}


# Full-string names that are definitely NOT real people
# (uses exact match after normalization)
GARBAGE_FULL_NAMES = {
    "admin", "administrator", "staff", "team", "the team",
    "our team", "customer service", "sales team", "support team",
    "contact us", "email us", "read more", "learn more",
    "register now", "sign up", "work new", "get started",
}


def _looks_like_name(text: str) -> bool:
    """Check if a string looks like a person's name (2-4 words, capitalized)."""
    if not text:
        return False

    # Reject known garbage full strings
    text_lower = text.lower().strip()
    if text_lower in GARBAGE_FULL_NAMES:
        return False

    words = text.split()
    if len(words) < 2 or len(words) > 4:
        return False
    # Each word must be capitalized & reasonable length
    for w in words:
        if not w or not w[0].isupper():
            return False
        if len(w) < 2 or len(w) > 25:
            return False
        # Must be alphabetic
        clean = w.strip(".,;:!?")
        if clean.lower() in NON_NAME_WORDS:
            return False
    # Must contain only letters / apostrophes / hyphens (no digits, symbols)
    if not re.match(r"^[A-Za-z\s''\-\.]+$", text):
        return False
    # At least one word must be 3+ chars (initials OK for first name)
    if not any(len(w) >= 3 for w in words):
        return False
    return True


def _clean_text(text: str) -> str:
    """Normalize whitespace."""
    return re.sub(r"\s+", " ", (text or "").strip())


# ─── 1. Schema.org Person extraction ──────────────────────────

def _extract_persons_from_jsonld(html: str, source_url: str) -> list[SalesContact]:
    """Extract persons from schema.org/Person JSON-LD blocks."""
    contacts: list[SalesContact] = []
    tree = HTMLParser(html)

    for script in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.text())
            _walk_jsonld(data, contacts, source_url)
        except Exception:
            continue

    return contacts


def _walk_jsonld(obj, contacts: list[SalesContact], source_url: str) -> None:
    if isinstance(obj, dict):
        t = obj.get("@type") or obj.get("type")
        types = [t] if isinstance(t, str) else (t or [])
        if any(x and "Person" in str(x) for x in types):
            c = SalesContact(source_url=source_url, confidence=0.95)
            name = obj.get("name")
            if isinstance(name, str):
                c.name = _clean_text(name)
            title = obj.get("jobTitle") or obj.get("title")
            if isinstance(title, str):
                c.title = _clean_text(title)
                c.role_category = _classify_role(c.title)
            email = obj.get("email")
            if isinstance(email, str):
                c.email = email.replace("mailto:", "").strip().lower()
            phone = obj.get("telephone") or obj.get("phone")
            if isinstance(phone, str) and phone.strip():
                c.phone = phone.strip()[:64]
            url = obj.get("sameAs") or obj.get("url")
            if isinstance(url, list):
                for u in url:
                    if isinstance(u, str) and "linkedin.com/in/" in u:
                        c.linkedin_url = u
                        break
            elif isinstance(url, str) and "linkedin.com/in/" in url:
                c.linkedin_url = url
            if c.name or c.email:
                contacts.append(c)
        for value in obj.values():
            _walk_jsonld(value, contacts, source_url)
    elif isinstance(obj, list):
        for item in obj:
            _walk_jsonld(item, contacts, source_url)


# ─── 2. Team/About page heuristic extraction ──────────────────

TEAM_CARD_SELECTORS = [
    ".team-member", ".team-card", ".team", ".staff", ".staff-member",
    ".person", ".people", ".member", ".bio", ".bio-card",
    ".author", ".author-card", ".profile", ".profile-card",
    ".employee", ".executive", ".leadership", ".founder",
    "[class*='team']", "[class*='staff']", "[class*='member']",
    "[class*='bio']", "[class*='author']", "[class*='profile']",
]


def _extract_from_team_cards(html: str, source_url: str) -> list[SalesContact]:
    """Extract person cards from team/about pages."""
    contacts: list[SalesContact] = []
    tree = HTMLParser(html)
    seen = set()

    # Strategy A: Known CSS patterns
    for selector in TEAM_CARD_SELECTORS:
        try:
            nodes = tree.css(selector)
        except Exception:
            continue

        for node in nodes:
            contact = _parse_card(node, source_url)
            if not contact:
                continue
            key = (contact.name.lower(), contact.email.lower())
            if key in seen:
                continue
            seen.add(key)
            contacts.append(contact)

    # Strategy B: Find person cards by LinkedIn proximity
    # Any container with a linkedin.com/in/ link is very likely a team member card
    try:
        for link in tree.css("a[href]"):
            href = link.attributes.get("href", "")
            if "linkedin.com/in/" not in href:
                continue
            # Walk up to find a reasonable container (up to 4 levels)
            container = link
            for _ in range(4):
                parent = container.parent
                if parent is None:
                    break
                container = parent
                # Stop at a reasonably-sized container
                text = container.text(separator=" ", strip=True)
                if 10 < len(text) < 600:
                    break

            contact = _parse_card(container, source_url)
            if not contact:
                continue
            # Ensure we got this LinkedIn URL
            if not contact.linkedin_url:
                contact.linkedin_url = href
            key = (contact.name.lower(), contact.email.lower())
            if key in seen:
                continue
            seen.add(key)
            contact.confidence = 0.8  # LinkedIn proximity = high confidence
            contacts.append(contact)
    except Exception:
        pass

    # Strategy C: Find person cards by mailto proximity
    try:
        for link in tree.css('a[href^="mailto:"]'):
            href = link.attributes.get("href", "")
            email = href[7:].split("?")[0].strip().lower()
            if not email or "@" not in email:
                continue
            # Walk up to find a reasonable container
            container = link
            for _ in range(3):
                parent = container.parent
                if parent is None:
                    break
                container = parent
                text = container.text(separator=" ", strip=True)
                if 10 < len(text) < 400:
                    break

            contact = _parse_card(container, source_url)
            if not contact:
                continue
            if not contact.email:
                contact.email = email
            key = (contact.name.lower(), contact.email.lower())
            if key in seen:
                continue
            seen.add(key)
            contact.confidence = 0.8
            contacts.append(contact)
    except Exception:
        pass

    return contacts


def _parse_card(node, source_url: str) -> SalesContact | None:
    """Parse a single person card.

    A valid card needs a real name AND a structured title/role element
    AND (optionally) an email or LinkedIn profile.
    """
    text = node.text(separator=" ", strip=True)
    if not text or len(text) < 8:
        return None
    if len(text) > 600:
        return None  # Too big — probably a section, not a card

    contact = SalesContact(source_url=source_url, confidence=0.75)

    # Name: try structured selectors first (h1-h6, .name, strong)
    for tag in ["h1", "h2", "h3", "h4", "h5", "h6", ".name", "strong"]:
        try:
            name_node = node.css_first(tag)
        except Exception:
            continue
        if name_node:
            n = _clean_text(name_node.text())
            if _looks_like_name(n):
                contact.name = n
                break

    if not contact.name:
        return None  # No structured name = not a card

    # Title: MUST come from a structured selector (no fallback scanning)
    # This prevents us from grabbing random sentences as "titles"
    for sel in [".title", ".role", ".position", ".job-title", ".job",
                ".designation", "em", "small", "p"]:
        try:
            tn = node.css_first(sel)
        except Exception:
            continue
        if tn:
            t = _clean_text(tn.text())
            if t and 3 < len(t) < 100 and any(w in t.lower() for w in TITLE_WORDS):
                # Don't include the name in the title
                if contact.name.lower() in t.lower():
                    t = t.lower().replace(contact.name.lower(), "").strip(" -,;:")
                if t and 3 < len(t) < 100:
                    contact.title = t
                    contact.role_category = _classify_role(t)
                    break

    # Email: must appear anywhere in the card's text or mailto link
    email_match = EMAIL_RE.search(text)
    if email_match:
        email = email_match.group(0).lower()
        # Skip placeholder/example emails
        if not any(x in email for x in ("example.com", "domain.com", "email.com",
                                         "yoursite.com", "yourcompany.com", "test@",
                                         ".png", ".jpg", ".gif")):
            contact.email = email

    # Also check mailto: hrefs directly
    if not contact.email:
        try:
            for a in node.css("a[href]"):
                href = a.attributes.get("href", "")
                if href.startswith("mailto:"):
                    e = href[7:].split("?")[0].strip().lower()
                    if e and "@" in e:
                        contact.email = e
                        break
        except Exception:
            pass

    # LinkedIn
    try:
        for a in node.css("a[href]"):
            href = a.attributes.get("href", "")
            if "linkedin.com/in/" in href:
                contact.linkedin_url = href
                break
    except Exception:
        pass

    # Require: a real name AND (a structured title OR email OR linkedin)
    if not contact.title and not contact.email and not contact.linkedin_url:
        return None

    # Final strict check using the stronger clean-name validator
    try:
        from providers.contact_emails import _is_clean_name, _is_garbage_name
        if not _is_clean_name(contact.name):
            return None
        # Extract domain from source_url for garbage check
        from urllib.parse import urlparse
        try:
            src_domain = urlparse(source_url).netloc.lower().lstrip("www.")
            if src_domain and _is_garbage_name(contact.name, src_domain):
                return None
        except Exception:
            pass
    except Exception:
        pass

    return contact


# ─── 3. Inline text-pattern extraction (fallback) ─────────────

# "Name Name — Title" or "Name Name, Title"
TITLE_LINE_RE = re.compile(
    r"\b([A-Z][a-zA-Z']{1,30}(?:\s[A-Z][a-zA-Z']{1,30}){1,3})\s*[\-–—,]\s*"
    r"([A-Za-z][A-Za-z\s&/]{3,60})\b"
)


def _extract_from_text_patterns(text: str, source_url: str) -> list[SalesContact]:
    """Last-resort: look for 'Name - Title' patterns in plain text."""
    contacts: list[SalesContact] = []
    seen = set()

    for m in TITLE_LINE_RE.finditer(text):
        name = m.group(1).strip()
        title = m.group(2).strip()

        if not _looks_like_name(name):
            continue
        # Title must contain a recognizable role word
        if not any(w in title.lower() for w in TITLE_WORDS):
            continue

        key = name.lower()
        if key in seen:
            continue
        seen.add(key)

        c = SalesContact(
            name=name, title=title[:200],
            role_category=_classify_role(title),
            source_url=source_url, confidence=0.55,
        )
        contacts.append(c)

    return contacts


# ─── Top-level entry point ────────────────────────────────────

def extract_contacts_from_html(html: str, source_url: str) -> list[SalesContact]:
    """Extract all possible sales/team contacts from a single HTML page."""
    all_contacts: list[SalesContact] = []

    # Phase 1: Schema.org JSON-LD (highest confidence)
    all_contacts.extend(_extract_persons_from_jsonld(html, source_url))

    # Phase 2: Team card HTML structures
    all_contacts.extend(_extract_from_team_cards(html, source_url))

    # Phase 3 (text patterns) disabled — too noisy. JSON-LD + structured cards are reliable.

    # Dedupe by (name_lower, email_lower), keep highest confidence
    best: dict[tuple, SalesContact] = {}
    for c in all_contacts:
        key = (c.name.lower(), c.email.lower())
        if key == ("", ""):
            continue
        if key not in best or c.confidence > best[key].confidence:
            # Merge fields from lower-confidence versions
            if key in best:
                prev = best[key]
                if not c.title and prev.title:
                    c.title = prev.title
                if not c.linkedin_url and prev.linkedin_url:
                    c.linkedin_url = prev.linkedin_url
                if not c.email and prev.email:
                    c.email = prev.email
                if not c.name and prev.name:
                    c.name = prev.name
            best[key] = c

    return list(best.values())
