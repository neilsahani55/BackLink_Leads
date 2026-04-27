"""Email discovery for specific people (sales contacts).

When a contact is found on a team page (name + title) but no email is listed,
we try to find their email through:
1. Pattern generation (first.last@domain, flast@domain) + MX verification
2. Web search ("John Smith" @domain.com email)

These are tiered — more confident methods first, fallback to pattern.
"""
from __future__ import annotations

import json
import logging
import re
import unicodedata
from dataclasses import dataclass

logger = logging.getLogger(__name__)


@dataclass
class EmailGuess:
    email: str
    confidence: float  # 0.0-1.0
    source: str        # e.g. "pattern: first.last", "search: article.com/bio"


# Email pattern templates (ordered by commonness in B2B)
EMAIL_PATTERNS = [
    ("{first}.{last}", 0.40),
    ("{first}", 0.35),
    ("{f}{last}", 0.30),
    ("{first}{last}", 0.25),
    ("{first}_{last}", 0.20),
    ("{first}-{last}", 0.18),
    ("{last}", 0.15),
    ("{last}.{first}", 0.15),
    ("{f}.{last}", 0.20),
    ("{last}{f}", 0.12),
]


def _normalize_name(name: str) -> tuple[str, str]:
    """Split 'Jane Smith' → ('jane', 'smith'). Strips accents + titles."""
    if not name:
        return "", ""

    # Remove titles like Dr., Mr., Mrs., Prof., etc.
    name = re.sub(r"\b(Dr|Mr|Mrs|Ms|Miss|Prof|Rev|Hon|Sir|Dame)\.?\s+", "", name, flags=re.I)

    # Strip non-name tokens at end (Jr., Sr., III, PhD, MBA)
    name = re.sub(r"\s+(Jr\.?|Sr\.?|III|II|IV|PhD|MBA|Esq)\.?$", "", name, flags=re.I)

    # Normalize unicode → ASCII (José → Jose)
    name = unicodedata.normalize("NFKD", name)
    name = "".join(c for c in name if not unicodedata.combining(c))
    name = re.sub(r"[^a-zA-Z\s'\-]", "", name).strip()

    parts = [p for p in name.split() if p]
    if len(parts) < 2:
        return parts[0].lower() if parts else "", ""

    first = parts[0].lower()
    last = parts[-1].lower().replace("'", "").replace("-", "")
    return first, last


def generate_pattern_emails(name: str, domain: str) -> list[EmailGuess]:
    """Generate likely email patterns for a person at a domain."""
    first, last = _normalize_name(name)
    if not first or not last:
        # Only first name available — try some basic patterns
        if first:
            return [
                EmailGuess(f"{first}@{domain}", 0.30, "pattern: first"),
            ]
        return []

    guesses: list[EmailGuess] = []
    f = first[0]

    for template, confidence in EMAIL_PATTERNS:
        try:
            local = template.format(first=first, last=last, f=f)
        except (KeyError, IndexError):
            continue
        # Skip if too short or too long
        if 2 < len(local) < 50:
            email = f"{local}@{domain}"
            guesses.append(EmailGuess(email, confidence, f"pattern: {template}"))

    return guesses


def find_email_via_search(name: str, domain: str, max_results: int = 5) -> list[EmailGuess]:
    """Search the web for 'Name @domain' and extract any emails found.

    This is the most reliable method — if someone's email has leaked on a
    press release, job post, or blog, we'll find it.
    """
    if not name or not domain:
        return []

    from ddgs import DDGS
    from core import cache as file_cache

    cache_key = f"contact_email_{name}_{domain}"
    cached = file_cache.get("search", cache_key, ttl_hours=168)
    if cached is not None:
        try:
            data = json.loads(cached)
            return [EmailGuess(**g) for g in data]
        except Exception:
            pass

    queries = [
        f'"{name}" "@{domain}"',
        f'"{name}" {domain} email',
        f'"{name}" {domain} contact',
    ]

    pattern = re.compile(r"[a-zA-Z0-9._%+-]+@" + re.escape(domain), re.IGNORECASE)

    found: dict[str, float] = {}
    source_by_email: dict[str, str] = {}

    try:
        ddgs = DDGS()
    except Exception:
        return []

    for query in queries:
        try:
            results = ddgs.text(query, max_results=max_results)
        except Exception:
            continue

        for r in results:
            hay = " ".join([
                r.get("title", "") or "",
                r.get("body", "") or "",
            ])
            # Bonus if the result page mentions the person's name
            name_lower = name.lower()
            has_name = name_lower in hay.lower()

            for match in pattern.findall(hay):
                email = match.lower()
                # Confidence: higher if the person's name appears in same result
                confidence = 0.75 if has_name else 0.55
                if email not in found or confidence > found[email]:
                    found[email] = confidence
                    source_by_email[email] = r.get("href", "") or f"search: {query[:50]}"

    guesses = [
        EmailGuess(email, conf, f"search: {source_by_email[email]}")
        for email, conf in found.items()
    ]
    # Sort by confidence descending
    guesses.sort(key=lambda g: -g.confidence)

    # Cache
    try:
        file_cache.put("search", cache_key, json.dumps([
            {"email": g.email, "confidence": g.confidence, "source": g.source}
            for g in guesses
        ]))
    except Exception:
        pass

    return guesses[:5]


def discover_contact_email(
    name: str,
    domain: str,
    *,
    use_search: bool = True,
    use_patterns: bool = True,
) -> list[EmailGuess]:
    """Find likely emails for a specific person at a domain."""
    guesses: list[EmailGuess] = []

    # Skip garbage or malformed names
    if _is_garbage_name(name, domain):
        return []
    if not _is_clean_name(name):
        return []

    # 1. Search (most reliable)
    if use_search:
        try:
            search_results = find_email_via_search(name, domain)
            guesses.extend(search_results)
        except Exception as e:
            logger.debug("Search for %s @ %s failed: %s", name, domain, e)

    # 2. Patterns (only if search found nothing)
    if not guesses and use_patterns:
        try:
            from core.email_verify import _check_domain
            if _check_domain(domain) == "has_mx":
                guesses.extend(generate_pattern_emails(name, domain))
        except Exception as e:
            logger.debug("Pattern generation for %s @ %s failed: %s", name, domain, e)

    return guesses


def _is_garbage_name(name: str, domain: str) -> bool:
    """Reject non-name strings that slip through extractors."""
    if not name or len(name) < 4:
        return True

    n_lower = name.lower().strip()

    # Words that indicate this isn't a real person
    garbage_tokens = {
        "admin", "administrator", "support", "staff", "team",
        "customer", "service", "sales", "marketing", "the team",
        "our team", "editor", "contributing", "writer",
        "work new", "register now", "contact us", "email us",
        "read more", "learn more",
    }
    if n_lower in garbage_tokens:
        return True

    # Name identical to domain name (e.g. "ITFirms" for itfirms.co)
    domain_name = domain.split(".")[0].lower()
    name_no_space = n_lower.replace(" ", "")
    if name_no_space == domain_name:
        return True

    # Reject generic labels
    if n_lower.endswith("team") or n_lower.endswith("staff"):
        return True

    return False


# Common English nouns that shouldn't appear in a person's name
_COMMON_WORDS = {
    "card", "cards", "business", "resume", "resumes", "example", "examples",
    "sample", "samples", "story", "stories", "club", "group", "company",
    "companies", "team", "teams", "staff", "employee", "employees",
    "customer", "customers", "product", "products", "service", "services",
    "solution", "solutions", "platform", "platforms", "tool", "tools",
    "work", "works", "case", "cases", "study", "studies", "review",
    "reviews", "article", "articles", "news", "blog", "post", "page",
    "site", "website", "page", "book", "books", "guide", "guides",
    "return", "returning", "talks", "talking", "named", "coffee",
    "best", "top", "great", "good", "new", "old", "home", "help",
    "support", "contact", "about", "privacy", "terms", "legal",
    "our", "your", "their", "who", "what", "when", "where", "how",
    "workday", "salesforce", "google", "amazon", "microsoft", "apple",
    "facebook", "meta", "netflix", "oracle", "adobe", "zoom",
    "attorney",  # "Attorney Lester Rosen" pattern
    "award", "awards", "emmy", "oscar", "grammy", "prize",
    "conference", "summit", "event", "events", "forum",
    "collection", "collections", "inc", "llc", "ltd", "corp", "corporation",
    # Action verbs that shouldn't be in names
    "moves", "move", "moving", "transcends", "transcend",
    "named", "founded", "started", "joined", "left", "leads",
    "includes", "including", "announcing", "launches", "hires",
    "former", "previously", "currently", "recently", "now",
    # "Dialer Giants" style: generic product-ish terms
    "giants", "giant", "leader", "leaders", "expert", "experts",
    "ninja", "ninjas", "guru", "gurus", "wizard", "wizards",
    "rockstar", "rockstars", "hero", "heroes",
    # Title words that shouldn't appear in a name
    "chief", "executive", "officer", "director", "manager",
    "president", "vice", "assistant", "associate", "senior", "junior",
    "interview", "interviews", "podcast", "podcasts",
    # Content-fragment noise spotted in real scans
    "unfiltered", "split", "reveals", "revealed", "unconscious",
    "talk", "talks", "episode", "episodes", "season", "seasons",
    "story", "stories", "tales", "series", "special",
    "meeting", "meetings", "call", "calls", "conversation", "conversations",
    "discussion", "discussions", "panel", "panels",
    "analysis", "report", "reports", "update", "updates",
    "thoughts", "insights", "takeaways",
}


def _is_clean_name(name: str) -> bool:
    """Verify a name looks clean (no fragments, concatenations, or common nouns)."""
    if not name:
        return False

    words = name.split()
    if len(words) < 2 or len(words) > 4:
        return False

    for w in words:
        w_clean = w.strip(".,;:'-")
        if len(w_clean) < 2 or len(w_clean) > 25:
            return False
        if not w_clean[0].isupper():
            return False
        if not re.match(r"^[A-Za-z'\-]+$", w_clean):
            return False
        # Reject CamelCased concatenations: "SummitKevin"
        body = w_clean[1:]
        if len(body) > 1:
            if any(c.isupper() for c in body) and not w_clean.isupper():
                return False

    # Reject if ANY word is a common noun (likely a content fragment, not a name)
    for w in words:
        if w.lower().strip(".,;:'-") in _COMMON_WORDS:
            return False

    lower = name.lower()
    bad_phrases = (
        "co founder", "co-founder", "summit", "linkedin", "crunchbase",
        "team include", "executives include", "members include",
        "is the co", "is the founder", "was the", "named as",
    )
    if any(bp in lower for bp in bad_phrases):
        return False

    return True


def discover_leadership(company_name: str, domain: str) -> list[dict]:
    """Find founder/CEO/leadership of a company via web search."""
    if not company_name or not domain:
        return []

    from ddgs import DDGS
    from core import cache as file_cache

    cache_key = f"leadership_{domain}"
    cached = file_cache.get("search", cache_key, ttl_hours=168)
    if cached is not None:
        try:
            return json.loads(cached)
        except Exception:
            pass

    queries = [
        f"{company_name} CEO founder",
        f"{company_name} leadership team",
        f"who founded {company_name}",
    ]

    # Anchored pattern: name MUST be preceded by start-of-string, period, or space after
    # sentence-ending punct. This prevents "...SummitKevin Guo..." from matching.
    # Captures:  "Name [Title]" or "Name, Title" or "Title Name"
    name_title_re = re.compile(
        r"(?:^|(?<=[\.!\?\n])\s*|(?<=\s)(?=[A-Z]))"
        r"([A-Z][a-z]{1,20}(?:\s[A-Z][a-z]{1,20}){1,2})"
        r"\s*[,\-–—]\s*"
        r"(CEO|CTO|CFO|COO|Co[-\s]?founder|Cofounder|Founder|President|"
        r"(?:Managing |Executive )?Director|Head of [A-Z][a-z]+(?:\s[A-Z][a-z]+)?|"
        r"VP(?:\sof\s[A-Z][a-z]+(?:\s[A-Z][a-z]+)?)?)",
        re.IGNORECASE,
    )
    title_name_re = re.compile(
        r"(CEO|CTO|CFO|COO|Co[-\s]?founder|Cofounder|Founder|President)"
        r"\s+"
        r"([A-Z][a-z]{1,20}(?:\s[A-Z][a-z]{1,20}){1,2})\b",
    )

    try:
        ddgs = DDGS()
    except Exception:
        return []

    found: dict[str, dict] = {}

    for query in queries:
        try:
            results = ddgs.text(query, max_results=6)
        except Exception:
            continue

        for r in results:
            hay = (r.get("title", "") or "") + ". " + (r.get("body", "") or "")

            # Try both patterns
            for m in name_title_re.finditer(hay):
                name = m.group(1).strip()
                title = m.group(2).strip()
                if not _is_clean_name(name):
                    continue
                if _is_garbage_name(name, domain):
                    continue
                if company_name.lower() in name.lower():
                    continue
                key = name.lower()
                if key not in found:
                    found[key] = {
                        "name": name, "title": title,
                        "source": r.get("href", "") or query,
                    }

            for m in title_name_re.finditer(hay):
                title = m.group(1).strip()
                name = m.group(2).strip()
                if not _is_clean_name(name):
                    continue
                if _is_garbage_name(name, domain):
                    continue
                if company_name.lower() in name.lower():
                    continue
                key = name.lower()
                if key not in found:
                    found[key] = {
                        "name": name, "title": title,
                        "source": r.get("href", "") or query,
                    }

    results_list = list(found.values())[:5]

    try:
        file_cache.put("search", cache_key, json.dumps(results_list))
    except Exception:
        pass

    return results_list
