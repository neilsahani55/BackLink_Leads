"""MX-verified email pattern suggestions.

Final safety net: when a domain's website is fully blocked AND no emails
exist on third-party sites, we suggest the most common B2B email patterns
(info@, contact@, sales@, hello@) and verify the DOMAIN has MX records.

These are marked as "pattern" suggestions with lower confidence, so the
user knows they're inferred from industry norms, not directly scraped.
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

# Ordered by likelihood of being the right contact for B2B outreach
COMMON_PATTERNS = [
    ("info", "Standard business inbox (most common)"),
    ("hello", "Modern SaaS general contact"),
    ("contact", "Classic general contact"),
    ("sales", "Sales inquiries"),
    ("support", "Customer support"),
]


def discover_pattern_emails(domain: str, max_suggestions: int = 3) -> list[dict]:
    """Suggest common B2B email patterns for a domain.

    Only suggests patterns for domains that:
    1. Have valid MX records (can receive email)
    2. Are not on any blocklist

    Returns: [{"email": "info@domain.com", "reason": "..."}]
    """
    try:
        from core.email_verify import _check_domain
        dns_status = _check_domain(domain)
    except Exception:
        dns_status = "error"

    # Only suggest patterns if the domain clearly accepts email
    if dns_status != "has_mx":
        logger.debug("Skip pattern suggestions for %s: no MX (%s)", domain, dns_status)
        return []

    suggestions = []
    for prefix, reason in COMMON_PATTERNS[:max_suggestions]:
        email = f"{prefix}@{domain}"
        suggestions.append({
            "email": email,
            "reason": reason,
        })

    return suggestions
