"""Background task runner with all improvements.

Flow: keywords -> search -> classify domains -> enrich (email+LinkedIn+form)
     -> verify email -> multi-signal score -> save with cross-scan dedup.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import sys
import threading
from datetime import datetime, timezone
from urllib.parse import urlparse

from ddgs import DDGS

logger = logging.getLogger(__name__)


def run_scan_in_background(scan_id: int) -> None:
    thread = threading.Thread(target=_thread_entry, args=(scan_id,), daemon=True)
    thread.start()


def reenrich_missing_leads_in_background(scan_id: int) -> None:
    """Run re-enrichment on leads that lack business data."""
    thread = threading.Thread(target=_reenrich_entry, args=(scan_id,), daemon=True)
    thread.start()


def resume_scan_in_background(scan_id: int) -> None:
    """Continue enrichment for leads that were never touched (scan was interrupted)."""
    thread = threading.Thread(target=_resume_entry, args=(scan_id,), daemon=True)
    thread.start()


def _resume_entry(scan_id: int) -> None:
    import django, os
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "backlink_project.settings")
    django.setup()
    try:
        _run_resume_scan(scan_id)
    except Exception as e:
        logger.exception("Resume scan #%d failed: %s", scan_id, e)
        _update_reenrich(
            scan_id,
            reenrich_status="failed",
            reenrich_message=f"Resume error: {str(e)[:200]}",
        )


def _reenrich_entry(scan_id: int) -> None:
    import django, os
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "backlink_project.settings")
    django.setup()
    try:
        _run_reenrich(scan_id)
    except Exception as e:
        logger.exception("Re-enrich scan #%d failed: %s", scan_id, e)
        _update_reenrich(
            scan_id,
            reenrich_status="failed",
            reenrich_message=f"Error: {str(e)[:200]}",
        )


def _update_reenrich(scan_id: int, **kwargs):
    """Update re-enrich progress WITHOUT touching the main scan status."""
    from leads.models import Scan
    import time as _time
    for attempt in range(5):
        try:
            Scan.objects.filter(pk=scan_id).update(**kwargs)
            return
        except Exception as e:
            if attempt < 4:
                _time.sleep(0.2 * (attempt + 1))
            else:
                logger.error("Re-enrich status update failed: %s", e)


def _run_reenrich(scan_id: int) -> None:
    """Re-enrich leads that are missing business data.

    Uses separate reenrich_* fields so the main scan status stays intact
    even if this process crashes.
    """
    from leads.models import Scan, Lead, Contact
    from django.db.models import Q
    from core.email_verify import verify_email

    scan = Scan.objects.get(pk=scan_id)

    # Mark re-enrich as running (DOES NOT touch main scan status)
    _update_reenrich(
        scan_id,
        reenrich_status="running",
        reenrich_progress=0,
        reenrich_message="Starting re-enrichment...",
        reenrich_started_at=datetime.now(timezone.utc),
        reenrich_stats={},
    )

    # Re-enrich leads missing email, phone, business name, or sales contacts
    missing = list(
        Lead.objects.filter(scan=scan).filter(
            Q(business_name="")
            | Q(verified_email__isnull=True)
            | Q(verified_email="")
            | Q(phone="") | Q(phone__isnull=True)
            | Q(contacts__isnull=True)
        ).distinct().values_list("domain", flat=True)
    )
    total = len(missing)
    logger.info("Re-enriching %d leads in scan #%d (email + phone + contacts)", total, scan_id)

    if total == 0:
        _update_reenrich(
            scan_id,
            reenrich_status="completed",
            reenrich_progress=100,
            reenrich_message="No missing leads to re-enrich.",
        )
        return

    # Bigger parallel batches + shorter timeout + total-time budget.
    # This prevents the loop from running for hours on a large scan.
    batch_size = 6
    processed = 0
    updated_emails = 0
    updated_phones = 0
    updated_contacts = 0

    import time as _time
    TOTAL_BUDGET_SEC = 20 * 60  # Hard cap: 20 minutes total
    started = _time.monotonic()
    aborted_early = False

    for i in range(0, total, batch_size):
        # Hard time cap — break out if we've spent too long
        elapsed = _time.monotonic() - started
        if elapsed > TOTAL_BUDGET_SEC:
            logger.warning(
                "Re-enrich scan #%d hit %ds budget, stopping at %d/%d leads",
                scan_id, int(elapsed), i, total,
            )
            aborted_early = True
            break

        batch = missing[i:i + batch_size]
        batch_num = i // batch_size + 1
        total_batches = (total + batch_size - 1) // batch_size
        pct = max(1, int((i / max(total, 1)) * 100))
        _update_reenrich(
            scan_id,
            reenrich_progress=pct,
            reenrich_message=f"Batch {batch_num}/{total_batches}: {', '.join(batch)[:60]}",
        )

        # Parallel scrape with 45s per-domain cap. With concurrency=6 and
        # batch_size=6, each batch caps at ~45s even when every site is slow.
        results = _enrich_domains_parallel(batch, concurrency=6, per_domain_timeout=45.0)

        # Quick fallback for any still missing
        missing_now = [d for d in batch if not results.get(d)]
        if missing_now:
            quick_results = _quick_enrich_parallel(missing_now, concurrency=5, per_domain_timeout=15.0)
            for d, qr in quick_results.items():
                if qr:
                    from providers.scraper import ScrapedContact
                    results[d] = ScrapedContact(
                        email=qr.email or None,
                        email_source=f"https://{d}/" if qr.email else None,
                        business_name=qr.business_name or None,
                        business_description=qr.business_description or None,
                        linkedin_url=qr.linkedin_url or None,
                    )

        # Save each result
        for d in batch:
            contact = results.get(d)
            if not contact:
                continue
            try:
                lead = Lead.objects.get(scan=scan, domain=d)
            except Lead.DoesNotExist:
                continue

            changed = False
            if contact.business_name and not lead.business_name:
                lead.business_name = contact.business_name[:255]
                changed = True
            if contact.business_description and not lead.business_description:
                lead.business_description = contact.business_description[:500]
                changed = True
            if contact.linkedin_url and not lead.linkedin_url:
                lead.linkedin_url = contact.linkedin_url[:512]
                changed = True
            if contact.contact_form_url and not lead.contact_form_url:
                lead.contact_form_url = contact.contact_form_url[:512]
                changed = True
            if getattr(contact, "phone", None) and not lead.phone:
                lead.phone = contact.phone[:64]
                lead.phone_source = (getattr(contact, "phone_source", None) or "")[:512]
                updated_phones += 1
                changed = True

            if contact.email and not lead.verified_email:
                # Reject pattern-inferred
                is_pattern = (contact.email_source or "").startswith("pattern:")
                if not is_pattern:
                    lead.verified_email = contact.email[:255]
                    lead.email_source = (contact.email_source or "")[:512]
                    try:
                        v = verify_email(contact.email)
                        lead.email_status = v["status"]
                        if v["status"] != "invalid":
                            updated_emails += 1
                        else:
                            lead.verified_email = None
                            lead.email_source = None
                            lead.email_status = "none"
                    except Exception:
                        lead.email_status = "unverified"
                        updated_emails += 1
                    changed = True

            # Sales contacts
            if hasattr(contact, "sales_contacts") and contact.sales_contacts:
                for sc in contact.sales_contacts[:20]:
                    if not sc.name:
                        continue
                    has_contact_info = bool(sc.email or sc.linkedin_url)
                    if not has_contact_info and not sc.title:
                        continue
                    if not has_contact_info and sc.confidence < 0.7:
                        continue
                    # Reject pattern emails
                    if "pattern" in (sc.source_url or "").lower():
                        sc.email = ""
                    # MX verify contact email (re-enrich has its own time budget)
                    sc_email = (sc.email or "").strip()
                    sc_status = "none"
                    if sc_email:
                        try:
                            v = verify_email(sc_email)
                            sc_status = v["status"]
                            if sc_status == "invalid":
                                sc_email = ""
                                sc_status = "none"
                        except Exception:
                            sc_status = "unverified"
                    try:
                        _, created = Contact.objects.update_or_create(
                            lead=lead,
                            name=sc.name[:255],
                            email=sc_email[:255],
                            defaults={
                                "title": sc.title[:255],
                                "role_category": sc.role_category,
                                "email_status": sc_status,
                                "phone": (getattr(sc, "phone", "") or "")[:64],
                                "linkedin_url": sc.linkedin_url[:512],
                                "source_url": sc.source_url[:1024],
                                "confidence": sc.confidence,
                            },
                        )
                        if created:
                            updated_contacts += 1
                    except Exception as e:
                        logger.debug("Save contact %s failed: %s", sc.name, e)

            if changed:
                lead.last_checked_at = datetime.now(timezone.utc)
                lead.save()
                processed += 1

            # Web leadership fallback — always try for leads still without contacts
            try:
                if lead.contacts.count() == 0:
                    added = _web_leadership_fallback(lead.id, d, lead.business_name)
                    if added:
                        updated_contacts += added
            except Exception as e:
                logger.debug("Web leadership fallback failed for %s: %s", d, e)

        logger.info(
            "Re-enrich batch %d/%d done: +%d emails, +%d contacts (total processed: %d)",
            batch_num, total_batches, updated_emails, updated_contacts, processed,
        )

    msg_prefix = "Partial (time budget hit)" if aborted_early else "Done"
    _update_reenrich(
        scan_id,
        reenrich_status="completed",
        reenrich_progress=100,
        reenrich_message=f"{msg_prefix}: +{updated_emails} emails, +{updated_phones} phones, +{updated_contacts} contacts",
        reenrich_stats={
            "total_processed": processed,
            "emails_added": updated_emails,
            "phones_added": updated_phones,
            "contacts_added": updated_contacts,
            "domains_attempted": total,
            "aborted_early": aborted_early,
        },
    )
    logger.info(
        "Re-enrichment %s for scan #%d (+%d emails, +%d phones, +%d contacts)",
        "aborted" if aborted_early else "complete",
        scan_id, updated_emails, updated_phones, updated_contacts,
    )


def _run_resume_scan(scan_id: int) -> None:
    """Continue enrichment for leads that were never touched.

    Targets leads where last_checked_at IS NULL — these were discovered
    during the keyword-search phase but the process was killed before
    enrichment reached them.

    Uses the same reenrich_* progress fields so the existing UI banner
    automatically shows progress. Runs the full pipeline:
      scrape → save → web_leadership fallback.

    Time budget: 90 minutes (much higher than re-enrich's 20 min because
    the user explicitly chose to resume a large interrupted scan).
    """
    import time as _time
    from leads.models import Scan, Lead, Contact
    from core.email_verify import verify_email

    scan = Scan.objects.get(pk=scan_id)

    _update_reenrich(
        scan_id,
        reenrich_status="running",
        reenrich_progress=0,
        reenrich_message="Resuming scan — finding untouched leads...",
        reenrich_started_at=datetime.now(timezone.utc),
        reenrich_stats={},
    )

    # Only process leads that the enrichment pipeline never reached:
    # last_checked_at is null means the scraper never ran for this lead.
    untouched = list(
        Lead.objects.filter(scan=scan, last_checked_at__isnull=True)
        .values_list("domain", flat=True)
    )
    total = len(untouched)
    logger.info("Resuming scan #%d: %d untouched leads to enrich", scan_id, total)

    if total == 0:
        _update_reenrich(
            scan_id,
            reenrich_status="completed",
            reenrich_progress=100,
            reenrich_message="Nothing to resume — all leads were already enriched.",
        )
        return

    batch_size = 6
    processed = 0
    updated_emails = 0
    updated_contacts = 0

    TOTAL_BUDGET_SEC = 90 * 60  # 90-minute budget for a full resume
    started = _time.monotonic()
    aborted_early = False

    for i in range(0, total, batch_size):
        elapsed = _time.monotonic() - started
        if elapsed > TOTAL_BUDGET_SEC:
            remaining = total - i
            logger.warning(
                "Resume scan #%d hit %dm budget at %d/%d leads (%d still untouched). "
                "Run Resume again to continue.",
                scan_id, int(elapsed / 60), i, total, remaining,
            )
            aborted_early = True
            break

        batch = untouched[i:i + batch_size]
        batch_num = i // batch_size + 1
        total_batches = (total + batch_size - 1) // batch_size
        pct = max(1, int((i / max(total, 1)) * 100))
        _update_reenrich(
            scan_id,
            reenrich_progress=pct,
            reenrich_message=(
                f"Resuming {batch_num}/{total_batches} "
                f"({i}/{total} done, {int(elapsed/60)}m elapsed): "
                f"{', '.join(batch)[:50]}"
            ),
        )

        # Parallel scrape — concurrency=6, 45s cap per domain
        results = _enrich_domains_parallel(batch, concurrency=6, per_domain_timeout=45.0)

        # Quick fallback for domains that timed out / errored
        missing_now = [d for d in batch if not results.get(d)]
        if missing_now:
            from providers.quick_enrich import QuickResult
            quick_results = _quick_enrich_parallel(missing_now, concurrency=6, per_domain_timeout=15.0)
            for d, qr in quick_results.items():
                if qr:
                    from providers.scraper import ScrapedContact
                    results[d] = ScrapedContact(
                        email=qr.email or None,
                        email_source=f"https://{d}/" if qr.email else None,
                        business_name=qr.business_name or None,
                        business_description=qr.business_description or None,
                        linkedin_url=qr.linkedin_url or None,
                    )

        for d in batch:
            contact = results.get(d)
            try:
                lead = Lead.objects.get(scan=scan, domain=d)
            except Lead.DoesNotExist:
                continue

            changed = False
            if contact:
                if contact.business_name and not lead.business_name:
                    lead.business_name = contact.business_name[:255]
                    changed = True
                if contact.business_description and not lead.business_description:
                    lead.business_description = contact.business_description[:500]
                    changed = True
                if contact.linkedin_url and not lead.linkedin_url:
                    lead.linkedin_url = contact.linkedin_url[:512]
                    changed = True
                if contact.contact_form_url and not lead.contact_form_url:
                    lead.contact_form_url = contact.contact_form_url[:512]
                    changed = True
                if getattr(contact, "phone", None) and not lead.phone:
                    lead.phone = contact.phone[:64]
                    lead.phone_source = (getattr(contact, "phone_source", None) or "")[:512]
                    changed = True

                if contact.email and not lead.verified_email:
                    is_pattern = (contact.email_source or "").startswith("pattern:")
                    if not is_pattern:
                        lead.verified_email = contact.email[:255]
                        lead.email_source = (contact.email_source or "")[:512]
                        try:
                            v = verify_email(contact.email)
                            lead.email_status = v["status"]
                            if v["status"] == "invalid":
                                lead.verified_email = None
                                lead.email_source = None
                                lead.email_status = "none"
                            else:
                                updated_emails += 1
                        except Exception:
                            # DNS lookup failed — keep email but mark unverified
                            lead.email_status = "unverified"
                            updated_emails += 1
                        changed = True

                if hasattr(contact, "sales_contacts") and contact.sales_contacts:
                    for sc in contact.sales_contacts[:20]:
                        if not sc.name:
                            continue
                        if not sc.email and not sc.linkedin_url:
                            continue
                        # Reject pattern-inferred emails only — no DNS verify here
                        # (DNS per-contact kills batch timing; re-enrich does verification)
                        sc_email = (sc.email or "").strip()
                        if "pattern" in (sc.source_url or "").lower():
                            sc_email = ""
                            if not sc.linkedin_url:
                                continue
                        sc_status = "unverified" if sc_email else "none"
                        try:
                            _, created = Contact.objects.update_or_create(
                                lead=lead,
                                name=sc.name[:255],
                                email=sc_email[:255],
                                defaults={
                                    "title": sc.title[:255],
                                    "role_category": sc.role_category,
                                    "email_status": sc_status,
                                    "phone": (getattr(sc, "phone", "") or "")[:64],
                                    "linkedin_url": sc.linkedin_url[:512],
                                    "source_url": sc.source_url[:1024],
                                    "confidence": sc.confidence,
                                },
                            )
                            if created:
                                updated_contacts += 1
                        except Exception as exc:
                            logger.debug("Save contact %s: %s", sc.name, exc)

            # Always stamp last_checked_at — marks as "touched" so next
            # resume run skips it even if we got nothing useful.
            lead.last_checked_at = datetime.now(timezone.utc)
            lead.save()
            if changed:
                processed += 1

            # Web leadership fallback for leads still without any contacts
            try:
                if lead.contacts.count() == 0:
                    added = _web_leadership_fallback(lead.id, d, lead.business_name)
                    if added:
                        updated_contacts += added
            except Exception as e:
                logger.debug("Web leadership fallback %s: %s", d, e)

        logger.info(
            "Resume batch %d/%d done: +%d emails, +%d contacts so far",
            batch_num, total_batches, updated_emails, updated_contacts,
        )

    remaining_untouched = Lead.objects.filter(scan=scan, last_checked_at__isnull=True).count()
    msg_prefix = (
        f"Partial — {remaining_untouched} leads still untouched, click Resume again to continue"
        if aborted_early else "Resume complete"
    )
    _update_reenrich(
        scan_id,
        reenrich_status="completed",
        reenrich_progress=100,
        reenrich_message=f"{msg_prefix}: +{updated_emails} emails, +{updated_contacts} contacts",
        reenrich_stats={
            "total_processed": processed,
            "emails_added": updated_emails,
            "contacts_added": updated_contacts,
            "domains_attempted": total,
            "still_untouched": remaining_untouched,
            "aborted_early": aborted_early,
        },
    )
    logger.info(
        "Resume %s scan #%d (+%d emails, +%d contacts, %d still untouched)",
        "partial" if aborted_early else "complete",
        scan_id, updated_emails, updated_contacts, remaining_untouched,
    )


def _thread_entry(scan_id: int) -> None:
    import django, os
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "backlink_project.settings")
    django.setup()
    try:
        _run_keyword_scan(scan_id)
    except Exception as e:
        logger.exception("Scan #%d failed: %s", scan_id, e)
        _update(scan_id, "failed", f"Error: {e}")


def _update(scan_id, status, message="", percent=0, total_leads=None):
    from leads.models import Scan
    import time as _time
    fields = {
        "status": status,
        "progress_message": message,
        "progress_percent": percent,
    }
    if total_leads is not None:
        fields["total_leads_found"] = total_leads
    if status in ("completed", "failed"):
        fields["completed_at"] = datetime.now(timezone.utc)
    for attempt in range(5):
        try:
            Scan.objects.filter(pk=scan_id).update(**fields)
            return
        except Exception as e:
            if attempt < 4:
                _time.sleep(0.2 * (attempt + 1))
            else:
                logger.error("Update failed after retries: %s", e)


def _run_async(coro):
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _run_async_with_timeout(coro, timeout: float = 30.0):
    """Run async coroutine with hard timeout. Returns None on timeout/error."""
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(asyncio.wait_for(coro, timeout=timeout))
    except (asyncio.TimeoutError, Exception) as e:
        logger.debug("Async timeout/error: %s", e)
        return None
    finally:
        loop.close()


def _web_leadership_fallback(lead_id: int, domain: str, business_name: str) -> int:
    """Find leaders via web search, enrich with verified emails, save to DB.

    Flow for each leader found:
      1. Use email if it was already in the search result (from web_leadership)
      2. Otherwise, run targeted "Name @domain" email search
      3. Verify any email via MX check before saving as 'verified'
      4. Save contact with whatever we have (name+title minimum, email/LinkedIn ideal)
    """
    from leads.models import Lead, Contact
    from providers.web_leadership import find_leadership_via_search
    from providers.contact_emails import find_email_via_search
    from core.email_verify import verify_email

    try:
        lead = Lead.objects.get(pk=lead_id)
    except Lead.DoesNotExist:
        return 0

    # Only run if lead has NO contacts yet
    if lead.contacts.count() > 0:
        return 0

    company_name = business_name or lead.business_name or domain.split(".")[0]
    try:
        leaders = find_leadership_via_search(company_name, domain, max_contacts=6)
    except Exception as e:
        logger.debug("Web leadership for %s failed: %s", domain, e)
        return 0

    added = 0
    # Per-contact email search is expensive (1 DDG query per leader, rate-limited).
    # Only run it for the first few leaders; save the rest with name+title only.
    EMAIL_SEARCH_LIMIT = 3
    for idx, wl in enumerate(leaders):
        # 1. Email from search result (if any)
        email = wl.get("email", "")

        # 2. If no email, run targeted person-email search (top leaders only)
        if not email and idx < EMAIL_SEARCH_LIMIT:
            try:
                guesses = find_email_via_search(wl["name"], domain, max_results=3)
                for g in guesses:
                    e_domain = g.email.split("@")[-1].lower()
                    target = domain.replace("www.", "").lower()
                    if target in e_domain:
                        email = g.email
                        break
            except Exception:
                pass

        # 3. Verify email via MX (keep only if valid)
        email_status = "none"
        if email:
            try:
                v = verify_email(email)
                email_status = v["status"]
                if email_status == "invalid":
                    # Domain doesn't accept email — don't save it
                    email = ""
                    email_status = "none"
            except Exception:
                email_status = "unverified"

        # 4. Save contact
        try:
            _, created = Contact.objects.update_or_create(
                lead=lead,
                name=wl["name"][:255],
                email=email[:255],
                defaults={
                    "title": wl["title"][:255],
                    "role_category": wl["role_category"],
                    "email_status": email_status,
                    "linkedin_url": wl["linkedin_url"][:512],
                    "source_url": wl["source"][:1024],
                    "confidence": 0.70 if email else 0.55,
                },
            )
            if created:
                added += 1
        except Exception as e:
            logger.debug("Save web leader %s failed: %s", wl["name"], e)

    return added


def _enrich_domains_parallel(
    domains: list[str],
    concurrency: int = 5,
    per_domain_timeout: float = 60.0,
) -> dict:
    """Enrich N domains in parallel. Returns dict {domain: ScrapedContact or None}."""
    from providers.scraper import scrape_contacts

    async def _bounded_scrape(sem, domain):
        async with sem:
            try:
                return await asyncio.wait_for(scrape_contacts(domain), timeout=per_domain_timeout)
            except (asyncio.TimeoutError, Exception) as e:
                logger.debug("Enrich %s failed: %s", domain, e)
                return None

    async def _run_all():
        sem = asyncio.Semaphore(concurrency)
        tasks = [_bounded_scrape(sem, d) for d in domains]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        return {d: (r if not isinstance(r, Exception) else None) for d, r in zip(domains, results)}

    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(_run_all())
    except Exception as e:
        logger.error("Parallel enrichment failed: %s", e)
        return {d: None for d in domains}
    finally:
        loop.close()


def _quick_enrich_parallel(
    domains: list[str],
    concurrency: int = 5,
    per_domain_timeout: float = 12.0,
) -> dict:
    """Quick homepage-only fetch for domains that full scrape missed.

    Returns: {domain: QuickResult or None}.
    Tight timeout (12s) so it actually finishes even when full scrape doesn't.
    """
    from providers.quick_enrich import quick_enrich

    async def _bounded(sem, domain):
        async with sem:
            try:
                return await asyncio.wait_for(
                    quick_enrich(domain, timeout=per_domain_timeout - 2),
                    timeout=per_domain_timeout,
                )
            except Exception:
                return None

    async def _run_all():
        sem = asyncio.Semaphore(concurrency)
        tasks = [_bounded(sem, d) for d in domains]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        return {d: (r if not isinstance(r, Exception) else None) for d, r in zip(domains, results)}

    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(_run_all())
    except Exception as e:
        logger.debug("Quick enrich parallel failed: %s", e)
        return {d: None for d in domains}
    finally:
        loop.close()


# ── Query expansion templates (BUSINESS-FOCUSED) ──────────────
# These queries target actual businesses/companies, NOT publishers.
# Expanded set for broader web search coverage.
QUERY_EXPANSIONS = [
    "{kw}",
    "{kw} software",
    "{kw} platform",
    "{kw} company",
    "{kw} pricing",
    "{kw} saas",
    "{kw} provider",
    "{kw} tool",
    "{kw} agency",
    "{kw} solution",
    "{kw} service",
    "{kw} blog",
    "{kw} review",
    "best {kw}",
    "top {kw}",
    "{kw} alternatives",
    "{kw} comparison",
    "{kw} for business",
    "{kw} vendor",
    '"we offer" {kw}',
]

# Single region — multi-region tripled DDG calls with diminishing returns
DDG_REGIONS = ["us-en"]

# ── Vendor/business signals (what we WANT to find) ─────────────
VENDOR_SIGNALS = [
    "pricing", "sign up", "free trial", "get started", "request demo",
    "book a demo", "start free", "buy now", "our product", "our platform",
    "our solution", "schedule demo", "talk to sales", "start your free",
    "start trial", "request a demo", "try free", "log in", "login",
    "contact sales", "get a quote", "request quote", "subscribe",
    "features", "integrations", "api documentation", "changelog",
]

# ── Publisher/blogger signals (what we DON'T want) ─────────────
EDITORIAL_SIGNALS = [
    "our review", "our verdict", "we reviewed", "we tested",
    "our top picks", "editor's choice", "staff picks",
    "posted on", "author bio", "byline", "by staff writer",
    "article", "editorial", "opinion", "column",
]

# ── HARD BLOCKLIST: Publisher/review/blogger platforms (rejected outright) ──
# Users don't want leads from these — they are PUBLISHERS writing ABOUT
# businesses, not businesses themselves.
PUBLISHER_BLOCKLIST = {
    # Generic blog/publishing platforms (not actual businesses)
    "medium.com", "substack.com", "hashnode.com", "dev.to", "hackernoon.com",
    "wordpress.com", "blogspot.com", "tumblr.com",
    # Wiki / Encyclopedia
    "wikipedia.org", "wikihow.com", "britannica.com",
    # Q&A / Forum platforms
    "quora.com", "stackexchange.com", "reddit.com", "discourse.org",
    # Free hosting / personal portfolio platforms
    "pages.dev", "github.io", "netlify.app", "vercel.app", "glitch.com",
    # Job/salary sites with no outreach value
    "glassdoor.com", "glassdoor.co.in", "ambitionbox.com", "indeed.com",
    # Data broker / enrichment tools (not leads)
    "crunchbase.com", "zoominfo.com", "hunter.io", "apollo.io", "salesintel.io",
    # Education platforms
    "khanacademy.org", "coursera.org", "udemy.com",
    "geeksforgeeks.org", "tutorialspoint.com", "w3schools.com", "freecodecamp.org",
}

DIRECTORY_SIGNALS = ["directory", "listing", "marketplace", "catalog", "index of"]

COMMUNITY_DOMAINS = {"reddit.com", "quora.com", "stackexchange.com", "discourse.org"}

# Generic blocklist (Big Tech, utilities)
BLOCKLIST = {
    "google.com", "facebook.com", "twitter.com", "x.com", "linkedin.com",
    "youtube.com", "instagram.com", "tiktok.com", "pinterest.com",
    "reddit.com", "quora.com", "amazon.com", "wikipedia.org",
    "apple.com", "microsoft.com", "github.com", "stackoverflow.com",
    "archive.org", "bing.com", "duckduckgo.com", "yahoo.com",
    "paypal.com", "stripe.com", "w3.org", "sentry.io", "cloudflare.com",
    "gravatar.com", "gstatic.com", "schema.org",
}


def _is_publisher(domain: str) -> bool:
    """Check if domain is a publisher/blogger/review platform (unwanted)."""
    rd = domain.lower()
    if rd in PUBLISHER_BLOCKLIST:
        return True
    # Subdomain-level check (e.g. blog.forbes.com → still a publisher)
    parts = rd.split(".")
    for i in range(len(parts)):
        suffix = ".".join(parts[i:])
        if suffix in PUBLISHER_BLOCKLIST:
            return True
    return False


def _is_junk_domain(domain: str) -> bool:
    name = domain.split(".")[0]
    if len(name) < 4:
        return True
    if name[0].isdigit():
        return True
    if name.count("-") > 2:
        return True
    alpha = sum(1 for c in name if c.isalpha())
    if alpha < len(name) * 0.5:
        return True
    return False


def _classify_domain(domain: str, title: str, url: str, page_text: str = "") -> str:
    """Classify a domain. We NOW prefer 'vendor' (actual businesses)."""
    rd = domain.lower()
    h = (title + " " + url + " " + page_text).lower()

    if rd in COMMUNITY_DOMAINS:
        return "community"

    vendor_score = sum(1 for s in VENDOR_SIGNALS if s in h)
    editorial_score = sum(1 for s in EDITORIAL_SIGNALS if s in h)
    directory_score = sum(1 for s in DIRECTORY_SIGNALS if s in h)

    # Be AGGRESSIVE about labeling vendors — most .com SaaS sites are vendors
    if vendor_score >= 2:
        return "vendor"
    if directory_score >= 2:
        return "directory"
    if editorial_score >= 2:
        return "editorial"
    # Default: assume unknown sites might be vendors (optimistic)
    return "vendor" if vendor_score >= 1 else "unknown"


def _classify_page(url: str, title: str) -> str:
    """Classify the page content type."""
    h = (url + " " + title).lower()
    if any(k in h for k in ("vs-", "-vs-", " vs ", "versus", "compared")):
        return "Comparison"
    if any(k in h for k in ("alternative", "switch", "replacement")):
        return "Alternatives"
    if any(k in h for k in ("best-", "top-", "best ", "top 10", "top 5")):
        return "Best-of List"
    if any(k in h for k in ("review", "pricing", "pros and cons", "honest")):
        return "Review"
    if any(k in h for k in ("blog", "article", "guide", "how to", "tutorial")):
        return "Blog/Guide"
    if any(k in h for k in ("directory", "listing", "marketplace")):
        return "Directory"
    return "General"


def _compute_relevance_score(
    *,
    domain_type: str,
    lead_type: str,
    has_email: bool,
    email_status: str,
    has_linkedin: bool,
    has_form: bool,
    domain_age_days: int | None,
    keyword_match_count: int,
    is_known_site: bool,
) -> int:
    """Compute a 0-100 RELEVANCE score based on DOMAIN QUALITY, not contact info.

    Priority (P1/P2/P3) reflects how relevant the lead is to the topic.
    Email availability is tracked separately — it doesn't auto-upgrade priority.
    """
    score = 0

    # Domain type weight (0-35)
    type_scores = {
        "vendor": 35,          # Real businesses — top targets
        "agency": 28,
        "review_platform": 22, # Review sites write about competitors — good targets
        "editorial": 18,       # Blogs/media — worth contacting for backlinks
        "news": 16,
        "directory": 20,
        "unknown": 15,         # We don't know — be conservative
        "community": 10,
    }
    score += type_scores.get(domain_type, 15)

    # Content type weight (0-20)
    content_scores = {
        "Alternatives": 20,    # "Alternatives to X" — perfect outreach target
        "Best-of List": 18,    # "Best X" lists = exactly what we want
        "Comparison": 18,      # Comparison pages link to alternatives
        "Blog/Guide": 15,      # Blogs are prime link-building targets
        "Review": 15,
        "Directory": 14,
        "General": 12,
    }
    score += content_scores.get(lead_type, 12)

    # Contact info adds SMALL bonus — relevance is about domain, not contact
    # (Was 12-25 pts which let pattern emails upgrade P3 → P2. Fixed.)
    if has_email:
        if email_status == "verified":
            score += 4
        elif email_status == "likely_valid":
            score += 3
        elif email_status == "pattern":
            score += 1  # Pattern emails shouldn't boost priority
        else:
            score += 2
    if has_linkedin:
        score += 2
    if has_form:
        score += 1

    # Domain maturity (0-15)
    age = domain_age_days or 0
    if age >= 10 * 365:
        score += 15
    elif age >= 5 * 365:
        score += 12
    elif age >= 2 * 365:
        score += 8
    elif age >= 365:
        score += 4

    # Multi-keyword match bonus (0-10)
    score += min(keyword_match_count * 3, 10)

    # Known high-value site bonus (0-5)
    if is_known_site:
        score += 5

    return min(score, 100)


def _score_to_priority(score: int, domain_type: str, is_known: bool) -> str:
    """Convert relevance score to P1/P2/P3 — based on DOMAIN quality.

    Thresholds tuned so roughly 15-20% P1, 40-50% P2, 35-45% P3.
    Max achievable scores:
      vendor + Alternatives + old domain + multi-kw = 35+20+15+10+7 = 87  → P1
      vendor + General + new domain               = 35+12+0        = 47  → P2
      unknown + General + no age                  = 15+12+0        = 27  → P3
    """
    if is_known:
        return "P1"
    if score >= 62:
        return "P1"
    if score >= 38:
        return "P2"
    return "P3"


def _search_keyword(ddgs: DDGS, keyword: str, max_results: int = 30) -> list[dict]:
    """Search for a keyword across multiple DDG regions for broader coverage."""
    from core import cache as file_cache

    cache_key = f"kw_{keyword}_{max_results}_multi"
    cached = file_cache.get("search", cache_key, ttl_hours=48)
    if cached:
        try:
            return json.loads(cached)
        except Exception:
            pass

    combined: list[dict] = []
    seen_urls: set[str] = set()

    # Query across multiple regions to get more results
    for region in DDG_REGIONS:
        try:
            raw = ddgs.text(keyword, max_results=max_results, region=region)
            for r in raw:
                href = r.get("href", "")
                title = r.get("title", "")
                if not href or not title:
                    continue
                if href in seen_urls:
                    continue
                seen_urls.add(href)
                try:
                    domain = urlparse(href).netloc.lower().lstrip("www.")
                except Exception:
                    continue
                combined.append({"url": href, "title": title, "domain": domain})
        except Exception as e:
            logger.debug("Search region %s failed for '%s': %s", region, keyword, e)
            continue

    file_cache.put("search", cache_key, json.dumps(combined))
    return combined


def _domain_hash(domain: str) -> str:
    return hashlib.md5(domain.encode()).hexdigest()


# ── Main pipeline ─────────────────────────────────────────────

def _run_keyword_scan(scan_id: int) -> None:
    from leads.models import Scan, Lead
    from providers.scraper import scrape_contacts
    from core.email_verify import verify_email
    from core.ai import expand_keywords_ai, is_ai_enabled
    from pipeline.known_sites import KNOWN_HIGH_VALUE_SITES
    from pipeline.filter import root_domain
    from leads.relevance import extract_keyword_terms, is_topic_relevant, topic_relevance_score

    scan = Scan.objects.get(pk=scan_id)
    keywords = scan.keyword_list
    total_kw = len(keywords)

    # ── AI keyword expansion: generate smarter queries from each seed ──
    ai_queries_per_keyword: dict[str, list[str]] = {}
    if is_ai_enabled() and keywords:
        _update(scan_id, "running", "AI: generating smart search queries...", 3)
        for kw in keywords:
            try:
                smart = expand_keywords_ai(kw, max_queries=8)
                ai_queries_per_keyword[kw] = smart
                logger.info("AI generated %d queries for '%s'", len(smart), kw)
            except Exception as e:
                logger.debug("AI keyword expand failed for '%s': %s", kw, e)
                ai_queries_per_keyword[kw] = []

    # Build unified topic-term set from ALL user keywords
    # A lead is topic-relevant if it matches ANY of the user's keyword terms
    all_topic_terms: set[str] = set()
    for kw in keywords:
        all_topic_terms |= extract_keyword_terms(kw)
    logger.info("Scan #%d topic terms: %s", scan_id, all_topic_terms)

    _update(scan_id, "running", "Starting keyword search...", 5)

    # ── Phase 1: Search + discover domains ────────────────────
    discovered = {}  # domain -> {url, title, keyword, keywords_matched, relevance}
    seen_domains = set()
    filtered_off_topic = 0
    ddgs = DDGS()

    for kw_idx, keyword in enumerate(keywords):
        if len(discovered) >= scan.max_leads:
            break

        pct = 5 + int((kw_idx / max(total_kw, 1)) * 30)
        _update(scan_id, "running", f'Searching: "{keyword}" ({kw_idx+1}/{total_kw})...', pct)

        # Per-keyword topic terms (for relevance scoring)
        kw_terms = extract_keyword_terms(keyword)

        # Build the query list: AI queries (best, first) + templates (fallback)
        queries_for_kw: list[str] = []
        ai_queries = ai_queries_per_keyword.get(keyword, [])
        if ai_queries:
            queries_for_kw.extend(ai_queries)
        for tmpl in QUERY_EXPANSIONS:
            queries_for_kw.append(tmpl.format(kw=keyword))

        for query in queries_for_kw:
            if len(discovered) >= scan.max_leads:
                break

            results = _search_keyword(ddgs, query, max_results=40)

            for r in results:
                domain = r["domain"]
                rd = root_domain(domain)

                if not rd or rd in BLOCKLIST or _is_junk_domain(rd):
                    continue

                # Block generic utilities (social, search, wiki, etc.)
                if _is_publisher(rd):
                    filtered_off_topic += 1
                    continue

                # Topic relevance — at least one keyword term must appear
                # in the title, URL, or domain name
                if not is_topic_relevant(r["title"], r["url"], all_topic_terms):
                    filtered_off_topic += 1
                    continue

                if rd in seen_domains:
                    if rd in discovered:
                        discovered[rd]["keywords_matched"] += 1
                    continue

                seen_domains.add(rd)
                relevance = topic_relevance_score(
                    r["title"], r["url"], rd, all_topic_terms
                )
                discovered[rd] = {
                    "url": r["url"],
                    "title": r["title"],
                    "keyword": keyword,
                    "domain": rd,
                    "keywords_matched": 1,
                    "topic_relevance": relevance,
                }

        logger.info("Keyword '%s': %d total domains", keyword, len(discovered))

    total_domains = len(discovered)
    logger.info(
        "Discovery: %d on-topic, %d off-topic filtered",
        total_domains, filtered_off_topic,
    )
    _update(
        scan_id, "running",
        f"Found {total_domains} on-topic domains ({filtered_off_topic} off-topic filtered). Enriching in parallel...",
        40,
    )

    # ── Check cross-scan duplicates ───────────────────────────
    existing_domains = set(
        Lead.objects.exclude(scan=scan)
        .values_list("global_domain_hash", flat=True)
        .distinct()
    )

    # ── Phase 2a: Classify + Create Lead rows (fast, sync) ──
    leads_by_domain: dict = {}
    leads_created = 0

    for rd, info in discovered.items():
        dh = _domain_hash(rd)
        domain_type = _classify_domain(rd, info["title"], info["url"])
        lead_type = _classify_page(info["url"], info["title"])

        lead, created = Lead.objects.get_or_create(
            scan=scan, domain=rd,
            defaults={
                "page_url": info["url"],
                "page_title": info["title"][:500],
                "matched_keyword": info["keyword"],
                "lead_type": lead_type,
                "domain_type": domain_type,
                "keyword_match_count": info["keywords_matched"],
                "global_domain_hash": dh,
            },
        )
        if not created:
            lead.keyword_match_count = max(lead.keyword_match_count, info["keywords_matched"])
            lead.save(update_fields=["keyword_match_count"])
            continue

        leads_created += 1
        if dh in existing_domains:
            lead.outreach_notes = "Previously discovered in an earlier scan"
            lead.save(update_fields=["outreach_notes"])

        leads_by_domain[rd] = {"lead": lead, "info": info}

    # ── Phase 2b: PARALLEL enrichment in batches ──
    leads_with_email = 0
    if leads_by_domain:
        all_domains = list(leads_by_domain.keys())
        batch_size = 6
        total_batches = (len(all_domains) + batch_size - 1) // batch_size

        for batch_idx in range(0, len(all_domains), batch_size):
            batch = all_domains[batch_idx:batch_idx + batch_size]
            batch_num = batch_idx // batch_size + 1
            pct = 45 + int((batch_idx / max(len(all_domains), 1)) * 50)
            _update(
                scan_id, "running",
                f"Enriching batch {batch_num}/{total_batches} ({len(batch)} domains in parallel)...",
                pct, total_leads=leads_with_email,
            )

            # SCRAPE BATCH IN PARALLEL — 6 concurrent, 45s cap per domain.
            # Lower concurrency (6 vs 10) reduces server-side rate limiting.
            # Higher timeout (45s vs 30s) lets the scraper reach team/contact
            # pages that yield phone numbers and sales contacts.
            results = _enrich_domains_parallel(batch, concurrency=6, per_domain_timeout=45.0)

            # FALLBACK: for any domain that returned None (timeout/failure),
            # run a QUICK 10s homepage-only fetch so lead isn't empty
            missing_domains = [d for d in batch if not results.get(d)]
            if missing_domains:
                logger.info("Quick-enriching %d domains that full scrape missed", len(missing_domains))
                quick_results = _quick_enrich_parallel(missing_domains, concurrency=6, per_domain_timeout=10.0)
                for d, qr in quick_results.items():
                    if qr and (qr.business_name or qr.email):
                        # Wrap as a ScrapedContact-compatible shim
                        from providers.scraper import ScrapedContact
                        sc = ScrapedContact(
                            email=qr.email or None,
                            email_source=f"https://{d}/" if qr.email else None,
                            business_name=qr.business_name or None,
                            business_description=qr.business_description or None,
                            linkedin_url=qr.linkedin_url or None,
                        )
                        results[d] = sc

            # Save each result synchronously
            from leads.models import Contact
            for rd in batch:
                entry = leads_by_domain[rd]
                lead = entry["lead"]
                info = entry["info"]
                contact = results.get(rd)
                email_status = "none"

                if contact:
                    lead.verified_email = contact.email
                    lead.email_source = contact.email_source
                    lead.linkedin_url = contact.linkedin_url
                    lead.contact_form_url = contact.contact_form_url
                    if getattr(contact, "phone", None) and not lead.phone:
                        lead.phone = contact.phone[:64]
                        lead.phone_source = (getattr(contact, "phone_source", None) or "")[:512]
                    if contact.business_name:
                        lead.business_name = contact.business_name
                    if contact.business_description:
                        lead.business_description = contact.business_description
                    if contact.all_emails:
                        lead.all_emails_json = json.dumps(contact.all_emails[:10])

                    if contact.sales_contacts:
                        lead.save()
                        for sc in contact.sales_contacts[:20]:
                            if not sc.name:
                                continue
                            has_contact_info = bool(sc.email or sc.linkedin_url)
                            if not has_contact_info and not sc.title:
                                continue
                            if not has_contact_info and sc.confidence < 0.7:
                                continue
                            sc_email = (sc.email or "").strip()
                            if "pattern" in (sc.source_url or "").lower():
                                sc_email = ""
                            sc_status = "unverified" if sc_email else "none"
                            try:
                                Contact.objects.update_or_create(
                                    lead=lead,
                                    name=sc.name[:255],
                                    email=sc_email[:255],
                                    defaults={
                                        "title": sc.title[:255],
                                        "role_category": sc.role_category,
                                        "email_status": sc_status,
                                        "phone": (getattr(sc, "phone", "") or "")[:64],
                                        "linkedin_url": sc.linkedin_url[:512],
                                        "source_url": sc.source_url[:1024],
                                        "confidence": sc.confidence,
                                    },
                                )
                            except Exception as e:
                                logger.debug("Save contact failed: %s", e)

                    if contact.email:
                        # Reject pattern-inferred emails — user wants verified only
                        is_pattern = (contact.email_source or "").startswith("pattern:")
                        if is_pattern:
                            # Clear the email — don't store pattern emails
                            lead.verified_email = None
                            lead.email_source = None
                            lead.email_status = "none"
                            email_status = "none"
                        else:
                            try:
                                v = verify_email(contact.email)
                                email_status = v["status"]
                                lead.email_status = email_status
                                # If verification marks as invalid, clear it
                                if email_status == "invalid":
                                    lead.verified_email = None
                                    lead.email_source = None
                                    lead.email_status = "none"
                                    email_status = "none"
                                else:
                                    leads_with_email += 1
                            except Exception:
                                lead.email_status = "unverified"
                                email_status = "unverified"
                                leads_with_email += 1

                # Score
                is_known = rd in KNOWN_HIGH_VALUE_SITES
                relevance = _compute_relevance_score(
                    domain_type=lead.domain_type,
                    lead_type=lead.lead_type,
                    has_email=bool(lead.verified_email),
                    email_status=email_status,
                    has_linkedin=bool(lead.linkedin_url),
                    has_form=bool(lead.contact_form_url),
                    domain_age_days=lead.domain_age_days,
                    keyword_match_count=info["keywords_matched"],
                    is_known_site=is_known,
                )
                lead.relevance_score = relevance
                lead.priority = _score_to_priority(relevance, lead.domain_type, is_known)
                lead.last_checked_at = datetime.now(timezone.utc)
                lead.save()
    else:
        # Skip enrichment — just score
        for rd, entry in leads_by_domain.items():
            lead = entry["lead"]
            info = entry["info"]
            is_known = rd in KNOWN_HIGH_VALUE_SITES
            relevance = _compute_relevance_score(
                domain_type=lead.domain_type,
                lead_type=lead.lead_type,
                has_email=False, email_status="none",
                has_linkedin=False, has_form=False,
                domain_age_days=None,
                keyword_match_count=info["keywords_matched"],
                is_known_site=is_known,
            )
            lead.relevance_score = relevance
            lead.priority = _score_to_priority(relevance, lead.domain_type, is_known)
            lead.save()

    _update(
        scan_id, "completed",
        f"Done! {leads_created} leads, {leads_with_email} with email.",
        100, total_leads=leads_created,
    )

    # Auto re-enrich: immediately run a thorough second pass so the user
    # never has to press "Re-enrich Missing" manually. The main scan used
    # a 30s timeout per domain which often misses team/contact pages; the
    # re-enrich uses 45s and catches phone, emails, and sales contacts.
    try:
        logger.info("Scan #%d: starting automatic post-scan enrichment", scan_id)
        _run_reenrich(scan_id)
    except Exception as e:
        logger.warning("Auto re-enrich after scan #%d failed: %s", scan_id, e)
