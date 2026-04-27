"""Enrich leads with email addresses and domain age."""
from __future__ import annotations
import logging
from datetime import datetime, timezone

import whois

from providers.scraper import scrape_emails

logger = logging.getLogger(__name__)


def get_domain_age_days(domain: str) -> int | None:
    try:
        w = whois.whois(domain)
        creation = w.creation_date
        if isinstance(creation, list):
            creation = creation[0]
        if creation is None:
            return None
        if isinstance(creation, str):
            creation = datetime.fromisoformat(creation)
        if creation.tzinfo is None:
            creation = creation.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - creation).days
    except Exception as e:
        logger.debug("WHOIS failed for %s: %s", domain, e)
        return None


async def enrich_domain(domain: str) -> dict:
    result: dict = {
        "domain_age_days": None,
        "verified_email": None,
        "email_source": None,
        "contact_form_url": None,
    }
    result["domain_age_days"] = get_domain_age_days(domain)
    try:
        emails = await scrape_emails(domain)
        if emails:
            best = emails[0]
            result["verified_email"] = best.email
            result["email_source"] = best.source_url
    except Exception as e:
        logger.warning("Email scrape failed for %s: %s", domain, e)
    return result
