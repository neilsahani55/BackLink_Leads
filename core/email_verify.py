"""Email verification via DNS MX record check.

Uses public DNS (Cloudflare 1.1.1.1 + Google 8.8.8.8) because some
local/ISP DNS servers time out on MX queries. Only MX check — no SMTP
probing (most modern mail servers block port 25 from untrusted sources).
"""
from __future__ import annotations

import logging
from functools import lru_cache

logger = logging.getLogger(__name__)


def _get_resolver():
    """Build a DNS resolver using public DNS servers with reasonable timeouts."""
    import dns.resolver
    r = dns.resolver.Resolver(configure=False)
    r.nameservers = [
        "1.1.1.1",    # Cloudflare primary
        "1.0.0.1",    # Cloudflare secondary
        "8.8.8.8",    # Google primary
        "8.8.4.4",    # Google secondary
    ]
    r.timeout = 3.0     # per-nameserver timeout
    r.lifetime = 10.0   # total resolution budget
    return r


_resolver = None


def _resolver_instance():
    global _resolver
    if _resolver is None:
        _resolver = _get_resolver()
    return _resolver


@lru_cache(maxsize=1024)
def _check_domain(domain: str) -> str:
    """Return 'has_mx' | 'has_a' | 'nxdomain' | 'error'."""
    import dns.resolver
    r = _resolver_instance()

    # Try MX first
    try:
        answers = r.resolve(domain, "MX")
        if len(answers) > 0:
            return "has_mx"
    except dns.resolver.NXDOMAIN:
        return "nxdomain"
    except dns.resolver.NoAnswer:
        pass  # No MX but domain might exist — check A
    except Exception as e:
        logger.debug("MX lookup error for %s: %s", domain, e)
        # Fall through to A check

    # Try A record
    try:
        r.resolve(domain, "A")
        return "has_a"
    except dns.resolver.NXDOMAIN:
        return "nxdomain"
    except Exception:
        return "error"


def verify_email(email: str) -> dict:
    """Verify an email address via DNS MX check.

    Returns dict with:
        status: 'verified' | 'likely_valid' | 'unverified' | 'invalid'
        mx_valid: bool
    """
    if not email or "@" not in email:
        return {"status": "invalid", "mx_valid": False}

    domain = email.split("@")[1].lower()
    check = _check_domain(domain)

    if check == "has_mx":
        return {"status": "verified", "mx_valid": True}
    if check == "has_a":
        return {"status": "likely_valid", "mx_valid": False}
    if check == "nxdomain":
        return {"status": "invalid", "mx_valid": False}
    # DNS error — optimistic (keep the scraped email)
    return {"status": "likely_valid", "mx_valid": False}
