"""NVIDIA AI client for faster/better extraction & keyword generation.

Uses Google Gemma model via NVIDIA's hosted API.
Provides:
  - expand_keywords_ai: generate better search queries from a seed
  - classify_domain_ai: determine if a domain is a business vs publisher
  - extract_contacts_ai: extract sales contacts from raw HTML text
"""
from __future__ import annotations

import json
import logging
import re
from functools import lru_cache

from openai import OpenAI
from django.conf import settings as dj_settings

logger = logging.getLogger(__name__)

# Model used for all AI calls (fast + cheap)
MODEL = "google/gemma-4-31b-it"

# Circuit breaker: stop calling AI after N consecutive failures
# Prevents wasting ~10 seconds per call when NVIDIA API is overloaded
_circuit_breaker = {
    "consecutive_failures": 0,
    "broken_until": 0.0,  # UTC epoch seconds
}
_FAILURE_THRESHOLD = 3
_RECOVERY_WAIT = 300  # 5 minutes


def _circuit_open() -> bool:
    """Is the circuit breaker tripped? True = skip AI."""
    import time as _t
    return _circuit_breaker["broken_until"] > _t.time()


def _record_failure() -> None:
    import time as _t
    _circuit_breaker["consecutive_failures"] += 1
    if _circuit_breaker["consecutive_failures"] >= _FAILURE_THRESHOLD:
        _circuit_breaker["broken_until"] = _t.time() + _RECOVERY_WAIT
        logger.warning(
            "AI circuit breaker TRIPPED after %d failures — pausing AI for %ds",
            _circuit_breaker["consecutive_failures"], _RECOVERY_WAIT,
        )


def _record_success() -> None:
    if _circuit_breaker["consecutive_failures"] > 0:
        logger.info("AI circuit breaker reset after successful call")
    _circuit_breaker["consecutive_failures"] = 0
    _circuit_breaker["broken_until"] = 0.0


def _get_client() -> OpenAI | None:
    """Build OpenAI client pointing at NVIDIA endpoint. Return None if not configured."""
    api_key = getattr(dj_settings, "NVIDIA_API_KEY", None)
    if not api_key:
        return None
    try:
        return OpenAI(
            base_url="https://integrate.api.nvidia.com/v1",
            api_key=api_key,
            timeout=10.0,
            max_retries=0,
        )
    except Exception as e:
        logger.warning("Failed to build NVIDIA client: %s", e)
        return None


def _call_ai(system: str, user: str, max_tokens: int = 1000, temperature: float = 0.3) -> str | None:
    """Call AI model with circuit breaker. Returns content or None on failure.

    After 3 consecutive failures, skips all AI calls for 5 minutes. This
    prevents a down/overloaded NVIDIA endpoint from adding 10s per call to
    every enrichment in the batch.
    """
    if _circuit_open():
        return None

    client = _get_client()
    if client is None:
        return None

    try:
        resp = client.chat.completions.create(
            model=MODEL,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            max_tokens=max_tokens,
            temperature=temperature,
            top_p=0.95,
        )
        if resp.choices and resp.choices[0].message.content:
            _record_success()
            return resp.choices[0].message.content
        _record_failure()
        return None
    except Exception as e:
        # Quiet log — NVIDIA overload is common and not user-actionable
        logger.debug("AI call failed: %s", e)
        _record_failure()
        return None


def is_ai_enabled() -> bool:
    """Check whether AI features are available (API key configured)."""
    return _get_client() is not None


def _strip_code_fences(text: str) -> str:
    """Remove markdown code fences that AI sometimes wraps JSON in."""
    text = text.strip()
    if text.startswith("```"):
        # Remove ``` or ```json opener
        lines = text.split("\n")
        if lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    return text


# ────────────────────────────────────────────────────────────────
# 1. AI-powered keyword expansion
# ────────────────────────────────────────────────────────────────

@lru_cache(maxsize=256)
def expand_keywords_ai(seed: str, max_queries: int = 20) -> list[str]:
    """Generate smart search queries to find BUSINESSES for a topic.

    Uses AI to produce industry-specific, use-case-driven queries
    that surface actual companies (not review sites).
    """
    system = (
        "You are a B2B lead-generation expert. Generate diverse search queries "
        "designed to surface actual BUSINESSES and COMPANIES that provide a "
        "given service — NOT news articles, review sites, or blog posts. "
        "Include industry-specific, vertical-market, and feature-specific variations. "
        "Return ONLY a valid JSON array of strings (no markdown, no explanation)."
    )
    user = (
        f"Topic: {seed}\n\n"
        f"Generate {max_queries} diverse search queries that would return "
        f"actual company websites providing '{seed}' or similar services. "
        f"Mix industry verticals, use-cases, features, and company types. "
        f"Avoid queries like 'best X reviews' that return blog posts.\n\n"
        f"Example queries for 'CRM software':\n"
        f'["CRM for real estate agencies", "CRM with WhatsApp integration", '
        f'"healthcare CRM software", ...]'
    )

    result = _call_ai(system, user, max_tokens=1500, temperature=0.7)
    if not result:
        return []

    text = _strip_code_fences(result)
    try:
        queries = json.loads(text)
        if isinstance(queries, list):
            return [str(q).strip() for q in queries if q and isinstance(q, str)][:max_queries]
    except Exception as e:
        logger.debug("Failed to parse AI keyword JSON: %s (text: %.200s)", e, text)

    # Fallback: extract quoted strings from response
    matches = re.findall(r'"([^"]{3,120})"', text)
    return [m for m in matches[:max_queries]]


# ────────────────────────────────────────────────────────────────
# 2. AI-powered contact extraction
# ────────────────────────────────────────────────────────────────

def extract_contacts_ai(page_text: str, source_url: str = "") -> list[dict]:
    """Extract sales contacts (name + title + email) from team page text.

    Returns list of dicts with keys: name, title, email, role_category.
    """
    if not page_text or len(page_text) < 50:
        return []

    # Keep a larger window — team pages often list many people
    if len(page_text) > 12000:
        page_text = page_text[:12000]

    system = (
        "You extract structured employee/team information from business website text. "
        "Your goal is to find ALL REAL PEOPLE mentioned on the page with their job "
        "titles and (if available) email addresses or direct contact info.\n\n"
        "Return ONLY a JSON array of objects. Each object has these fields:\n"
        '  - "name": full person name (e.g. "Jane Smith", "Dr. John Doe")\n'
        '  - "title": their exact job title (e.g. "Head of Sales", "Co-Founder & CEO")\n'
        '  - "email": email address if listed ON THIS PAGE (else empty string)\n'
        '  - "role_category": one of "sales", "partnerships", "marketing", '
        '"executive", "editorial", "support", "other"\n\n'
        "RULES:\n"
        "- Extract EVERY person you see on the page, not just a few\n"
        "- The name must be a REAL person's name (two or more real-looking words)\n"
        "- Reject: \"Admin\", \"Staff\", \"Support Team\", \"The Team\", \"Contact Us\", "
        "product names, company names, UI labels\n"
        "- Reject names that are identical to the company/brand name\n"
        "- For emails, only include ones ACTUALLY visible on the page (don't guess)\n"
        "- If you see 10+ people, extract all of them\n"
        "- No markdown, no prose, no explanation — just the JSON array\n"
        'Example output: [{"name":"Jane Smith","title":"Head of Sales",'
        '"email":"jane@acme.com","role_category":"sales"}]'
    )
    user = (
        f"Target company URL: {source_url}\n\n"
        f"Page content:\n{page_text}"
    )

    result = _call_ai(system, user, max_tokens=2000, temperature=0.0)
    if not result:
        return []

    text = _strip_code_fences(result)
    try:
        data = json.loads(text)
        if not isinstance(data, list):
            return []
        contacts = []
        for item in data:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name", "")).strip()
            title = str(item.get("title", "")).strip()
            email = str(item.get("email", "")).strip().lower()
            role = str(item.get("role_category", "other")).strip().lower()
            if role not in (
                "sales", "partnerships", "marketing",
                "executive", "editorial", "support", "other",
            ):
                role = "other"
            # Must have at least a name
            if not name or len(name) < 3:
                continue
            # Basic email sanity
            if email and "@" not in email:
                email = ""
            contacts.append({
                "name": name[:200],
                "title": title[:200],
                "email": email[:200],
                "role_category": role,
            })
        return contacts
    except Exception as e:
        logger.debug("Failed to parse AI contacts JSON: %s", e)
        return []


# ────────────────────────────────────────────────────────────────
# 3. AI-powered domain classification
# ────────────────────────────────────────────────────────────────

def extract_emails_ai(page_text: str, domain: str) -> list[dict]:
    """Extract business emails from raw homepage/contact page text.

    Returns list of dicts: [{"email": "...", "context": "...", "role": "..."}]
    Used as a fallback when regex extraction fails.
    """
    if not page_text or len(page_text) < 50:
        return []

    # Trim text to the most relevant ~6000 chars
    if len(page_text) > 6000:
        page_text = page_text[:6000]

    system = (
        "You extract business contact emails from website text. "
        "Return ONLY a JSON array of objects with fields: "
        '"email" (the address), "context" (brief description of where/what), '
        '"role" (one of: "partnerships", "sales", "press", "general", "support", "privacy", "other"). '
        "Only extract emails that belong to the company on the site (matching domain or related). "
        "IGNORE placeholder emails, example.com, or emails from other companies mentioned in content. "
        "Return empty array [] if no real business emails found. No markdown."
    )
    user = (
        f"Target domain: {domain}\n\n"
        f"Page text:\n{page_text}"
    )

    result = _call_ai(system, user, max_tokens=800, temperature=0.0)
    if not result:
        return []

    text = _strip_code_fences(result)
    try:
        data = json.loads(text)
        if not isinstance(data, list):
            return []
        emails = []
        for item in data:
            if not isinstance(item, dict):
                continue
            email = str(item.get("email", "")).strip().lower()
            if not email or "@" not in email:
                continue
            # Skip obviously bad
            if any(x in email for x in ("example.com", "domain.com", "yoursite.com")):
                continue
            emails.append({
                "email": email[:200],
                "context": str(item.get("context", ""))[:200],
                "role": str(item.get("role", "other")).lower()[:40],
            })
        return emails
    except Exception as e:
        logger.debug("Failed to parse AI emails JSON: %s", e)
        return []


@lru_cache(maxsize=2048)
def classify_domain_ai(domain: str, title: str, description: str = "") -> dict:
    """Classify a domain as business or publisher using AI.

    Returns: {"type": "business"|"publisher"|"directory"|"other",
              "is_relevant": bool, "reason": str}
    """
    if not domain:
        return {"type": "other", "is_relevant": False, "reason": "empty"}

    system = (
        "You classify websites for a B2B lead-finder tool. "
        "Given a domain, title, and description, decide if the site is a "
        "'business' (a real company selling a product/service — a lead), "
        "'publisher' (news, blog, review site — NOT a lead), "
        "'directory' (aggregator listing others), or 'other'. "
        'Return ONLY JSON: {"type":"...","reason":"..."}'
    )
    user = (
        f"Domain: {domain}\n"
        f"Title: {title[:200]}\n"
        f"Description: {description[:300]}"
    )

    result = _call_ai(system, user, max_tokens=150, temperature=0.0)
    if not result:
        return {"type": "other", "is_relevant": True, "reason": "ai-unavailable"}

    text = _strip_code_fences(result)
    try:
        # Extract JSON object from response
        match = re.search(r'\{.*\}', text, re.DOTALL)
        if match:
            data = json.loads(match.group(0))
            dtype = str(data.get("type", "other")).lower()
            if dtype not in ("business", "publisher", "directory", "other"):
                dtype = "other"
            return {
                "type": dtype,
                "is_relevant": dtype in ("business", "directory"),
                "reason": str(data.get("reason", ""))[:200],
            }
    except Exception as e:
        logger.debug("Failed to parse AI classify JSON: %s", e)

    return {"type": "other", "is_relevant": True, "reason": "parse-failed"}
