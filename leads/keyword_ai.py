"""AI keyword suggestion engine.

Takes a simple seed keyword (e.g., "voip") and generates expanded,
high-yield search queries using:
1. Industry-specific templates (best X, X reviews, X alternatives)
2. DuckDuckGo related terms (free, no API key)
3. Long-tail modifiers (for small business, 2025, etc.)
4. Intent modifiers (buy, compare, review, guide)
"""
from __future__ import annotations

import logging
import re
from urllib.parse import quote_plus

import httpx

logger = logging.getLogger(__name__)

# ── Template library: proven high-yield query patterns ──────────

TOP_PATTERNS = [
    # Commercial intent
    "best {kw}",
    "best {kw} 2025",
    "best {kw} for small business",
    "top {kw} companies",
    "top 10 {kw}",
    # Review / editorial
    "{kw} reviews",
    "{kw} reviewed",
    "{kw} pros and cons",
    # Comparison
    "{kw} alternatives",
    "{kw} comparison",
    "{kw} vs competitors",
    # Buying guide
    "{kw} buying guide",
    "how to choose {kw}",
    "{kw} pricing",
    # Directory / list
    "list of {kw}",
    "{kw} directory",
    "companies that provide {kw}",
    # Industry + modifier
    "{kw} for startups",
    "{kw} for enterprises",
    "cloud {kw}",
    "online {kw}",
]


def _clean_keyword(kw: str) -> str:
    """Normalize input keyword."""
    return re.sub(r"\s+", " ", kw.strip().lower())


def _ddg_autocomplete(seed: str) -> list[str]:
    """Fetch DuckDuckGo autocomplete suggestions (free, no auth)."""
    try:
        with httpx.Client(
            timeout=5,
            headers={"User-Agent": "Mozilla/5.0"},
            follow_redirects=True,
        ) as c:
            resp = c.get(
                "https://duckduckgo.com/ac/",
                params={"q": seed, "type": "list"},
            )
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, list) and len(data) >= 2:
                    return [s for s in data[1] if isinstance(s, str)]
    except Exception as e:
        logger.debug("DDG autocomplete failed: %s", e)
    return []


def _google_autocomplete(seed: str) -> list[str]:
    """Fetch Google autocomplete suggestions (public endpoint)."""
    try:
        with httpx.Client(
            timeout=5,
            headers={"User-Agent": "Mozilla/5.0"},
            follow_redirects=True,
        ) as c:
            resp = c.get(
                "https://suggestqueries.google.com/complete/search",
                params={"client": "firefox", "q": seed},
            )
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, list) and len(data) >= 2:
                    return [s for s in data[1] if isinstance(s, str)]
    except Exception as e:
        logger.debug("Google autocomplete failed: %s", e)
    return []


def _rank_suggestion(suggestion: str, seed: str) -> int:
    """Rank a suggestion by predicted lead-gen value."""
    s = suggestion.lower()
    score = 0

    # Commercial intent keywords
    commercial = ("best", "top", "review", "comparison", "alternative",
                  "buying guide", "compare", "pricing", "list of", "companies")
    for c in commercial:
        if c in s:
            score += 3
            break

    # Includes the original seed
    if seed.lower() in s:
        score += 5

    # Prefer longer, specific queries (more signal)
    word_count = len(s.split())
    if 3 <= word_count <= 6:
        score += 3
    elif word_count > 6:
        score += 1

    # Year / recency signal
    if "2025" in s or "2024" in s:
        score += 2

    # Industry modifiers
    if any(m in s for m in ("for small business", "for startups", "for enterprise")):
        score += 2

    # Penalize question queries (harder to find leads from)
    if s.startswith(("how ", "what ", "why ", "can ", "is ")):
        score -= 2

    return score


def suggest_keywords(
    seed: str,
    *,
    max_suggestions: int = 15,
    include_autocomplete: bool = True,
) -> list[str]:
    """Generate high-yield keyword suggestions from a seed keyword.

    Args:
        seed: simple keyword like "voip" or "project management software"
        max_suggestions: how many to return
        include_autocomplete: fetch live suggestions from search engines

    Returns:
        Ranked list of suggested queries (best first)
    """
    seed = _clean_keyword(seed)
    if not seed:
        return []

    candidates: set[str] = set()

    # 1. Template-based expansions (always fast, always available)
    for tmpl in TOP_PATTERNS:
        candidates.add(tmpl.format(kw=seed))

    # 2. Live autocomplete (Google + DDG)
    if include_autocomplete:
        for auto in _google_autocomplete(seed):
            # Filter: only keep commercial-intent suggestions
            if any(m in auto.lower() for m in (
                "best", "top", "review", "alternative", "compare", "companies",
                "list", "guide", "pricing", "cost", "for small", "for business",
            )):
                candidates.add(auto.lower())

        for auto in _ddg_autocomplete(seed):
            if any(m in auto.lower() for m in (
                "best", "top", "review", "alternative", "compare", "companies",
                "list", "guide", "pricing", "cost", "for small", "for business",
            )):
                candidates.add(auto.lower())

    # Also add the bare seed as a fallback
    candidates.add(seed)

    # 3. Rank and return top N
    ranked = sorted(candidates, key=lambda s: -_rank_suggestion(s, seed))
    return ranked[:max_suggestions]
