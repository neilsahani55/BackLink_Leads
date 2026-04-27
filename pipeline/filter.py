"""Domain utilities — kept for root_domain() used by tasks.py."""
from __future__ import annotations
import tldextract


def root_domain(domain: str) -> str:
    """Return the registrable domain (e.g. blog.example.co.uk -> example.co.uk)."""
    ext = tldextract.extract(domain)
    return ext.registered_domain.lower()
