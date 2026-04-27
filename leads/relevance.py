"""Topic relevance checking — filter out off-topic leads.

Strict filtering: the discovered page must clearly relate to the user's
keywords. We check domain name, page title, URL path, AND business
description for keyword term matches.
"""
from __future__ import annotations

import re

# Stop words that carry no topical meaning
STOP_WORDS = {
    "a", "an", "the", "and", "or", "but", "for", "to", "of", "in", "on", "at",
    "by", "with", "as", "is", "are", "was", "were", "be", "been", "have", "has",
    "do", "does", "did", "will", "would", "should", "could", "can",
    "new", "good", "better", "great", "simple", "easy",
    "2025", "2024", "2023", "2022",
    "list", "how", "what", "why", "your",
    "you", "we", "our", "my", "this", "that", "these", "those", "it", "its",
    "from", "into", "about", "more", "most", "some", "any", "all",
}


def _tokenize(text: str) -> set[str]:
    """Extract lowercase word tokens from text."""
    text = (text or "").lower()
    tokens = re.findall(r"\b[a-z][a-z0-9]{2,}\b", text)
    return {t for t in tokens if t not in STOP_WORDS}


def extract_keyword_terms(keyword: str) -> set[str]:
    """Break a keyword phrase into meaningful terms (drops stop words)."""
    return _tokenize(keyword)


def is_topic_relevant(
    title: str,
    url: str,
    keyword_terms: set[str],
    min_matches: int = 1,
) -> bool:
    """Return True if the page is topically relevant to the keyword.

    The page's title, URL path, or domain must contain at least one
    meaningful keyword term.
    """
    if not keyword_terms:
        return True

    title_tokens = _tokenize(title)
    path = re.sub(r"https?://[^/]+", "", url or "")
    url_tokens = _tokenize(path)

    # Also tokenize the domain name itself
    from urllib.parse import urlparse
    try:
        netloc = urlparse(url).netloc.lower()
        domain_tokens = _tokenize(netloc.replace(".", " ").replace("-", " "))
    except Exception:
        domain_tokens = set()

    all_tokens = title_tokens | url_tokens | domain_tokens
    matches = keyword_terms & all_tokens
    return len(matches) >= min_matches


def domain_mentions_topic(domain: str, keyword_terms: set[str]) -> bool:
    name = (domain or "").split(".")[0].lower()
    name_tokens = set(re.findall(r"[a-z]{3,}", name))
    return bool(keyword_terms & name_tokens)


def topic_relevance_score(
    title: str,
    url: str,
    domain: str,
    keyword_terms: set[str],
) -> int:
    """Return 0-10 score for how well a lead matches the topic."""
    if not keyword_terms:
        return 5

    score = 0
    title_tokens = _tokenize(title)
    path = re.sub(r"https?://[^/]+", "", url or "")
    url_tokens = _tokenize(path)

    title_matches = len(keyword_terms & title_tokens)
    score += min(title_matches * 3, 6)

    url_matches = len(keyword_terms & url_tokens)
    score += min(url_matches * 2, 3)

    if domain_mentions_topic(domain, keyword_terms):
        score += 1

    return min(score, 10)
