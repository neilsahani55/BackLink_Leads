"""robots.txt checker.

We check as generic user-agent '*' since most robots.txt files
only block specific bots (Googlebot, etc.) but allow general access
to public contact/about pages.
"""
from __future__ import annotations

import urllib.robotparser
from functools import lru_cache


@lru_cache(maxsize=256)
def _get_parser(domain: str) -> urllib.robotparser.RobotFileParser:
    rp = urllib.robotparser.RobotFileParser()
    rp.set_url(f"https://{domain}/robots.txt")
    try:
        rp.read()
    except Exception:
        rp.allow_all = True
    return rp


def is_allowed(url: str, domain: str | None = None) -> bool:
    """Check if a URL is allowed by robots.txt for generic user-agent '*'."""
    if domain is None:
        from urllib.parse import urlparse
        domain = urlparse(url).netloc
    try:
        rp = _get_parser(domain)
        return rp.can_fetch("*", url)
    except Exception:
        return True
