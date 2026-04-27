"""Views for the leads app."""
import csv as csv_module
import json as json_module

from django.contrib.auth import login, authenticate
from django.contrib.auth.decorators import login_required
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.models import User
from django.shortcuts import render, redirect, get_object_or_404
from django.http import JsonResponse, HttpResponse, Http404
from django.contrib import messages
from django.db.models import Count, Q, Max
from django.utils import timezone
from django.core.paginator import Paginator
from django.views.decorators.http import require_POST

from leads.models import Scan, ScanKeyword, Lead, Contact, OutreachHistory
from leads.forms import NewScanForm
from leads.tasks import run_scan_in_background, resume_scan_in_background
from leads.export import export_scan_to_xlsx, BIZ_HEADERS, _biz_row


def _get_scan(scan_id, user):
    """Return scan if user owns it or is staff. Raises 404 otherwise."""
    scan = get_object_or_404(Scan, pk=scan_id)
    if not user.is_staff and scan.user != user:
        raise Http404
    return scan


def _renumber_user_scans(user):
    """Renumber a user's scans 1,2,3... in creation order, filling any gaps."""
    scans = list(Scan.objects.filter(user=user).order_by("id").values("id", "scan_number"))
    for i, row in enumerate(scans, start=1):
        if row["scan_number"] != i:
            Scan.objects.filter(pk=row["id"]).update(scan_number=i)


@login_required
def dashboard(request):
    _renumber_user_scans(request.user)
    scans = Scan.objects.filter(user=request.user).annotate(
        lead_count=Count("leads"),
        p1_count=Count("leads", filter=Q(leads__priority="P1")),
        email_count=Count("leads", filter=Q(leads__verified_email__isnull=False) & ~Q(leads__verified_email="")),
    ).order_by("-created_at")[:20]

    user_scans = Scan.objects.filter(user=request.user)
    user_leads = Lead.objects.filter(scan__user=request.user)
    return render(request, "leads/dashboard.html", {
        "scans": scans,
        "total_scans": user_scans.count(),
        "total_leads": user_leads.count(),
        "total_p1": user_leads.filter(priority="P1").count(),
        "total_with_email": user_leads.filter(verified_email__isnull=False).exclude(verified_email="").count(),
        "total_contacted": user_leads.exclude(outreach_status="new").count(),
    })


@login_required
def new_scan(request):
    if request.method == "POST":
        form = NewScanForm(request.POST)
        if form.is_valid():
            last_num = (
                Scan.objects.filter(user=request.user)
                .order_by("-scan_number")
                .values_list("scan_number", flat=True)
                .first()
            ) or 0
            scan = Scan.objects.create(
                user=request.user,
                scan_number=last_num + 1,
                max_leads=form.cleaned_data["max_leads"],
            )
            for kw in form.cleaned_data["keywords"]:
                ScanKeyword.objects.create(scan=scan, keyword=kw)
            run_scan_in_background(scan.id)
            messages.success(request, f"Scan #{scan.scan_number} started!")
            return redirect("leads:scan_detail", scan_id=scan.id)
    else:
        form = NewScanForm()
    return render(request, "leads/new_scan.html", {"form": form})


@login_required
def suggest_keywords_api(request):
    """AI keyword suggestion endpoint."""
    seed = request.GET.get("seed", "").strip()
    if not seed:
        return JsonResponse({"suggestions": [], "error": "Provide a 'seed' keyword"})
    if len(seed) < 2:
        return JsonResponse({"suggestions": [], "error": "Seed too short"})

    try:
        from core.ai import expand_keywords_ai, is_ai_enabled
        if is_ai_enabled():
            ai_suggestions = expand_keywords_ai(seed, max_queries=15)
            if ai_suggestions:
                return JsonResponse({"suggestions": ai_suggestions, "seed": seed, "source": "ai"})
    except Exception:
        pass

    try:
        from leads.keyword_ai import suggest_keywords
        suggestions = suggest_keywords(seed, max_suggestions=12)
        return JsonResponse({"suggestions": suggestions, "seed": seed, "source": "template"})
    except Exception as e:
        return JsonResponse({"suggestions": [], "error": str(e)})


@login_required
def scan_detail(request, scan_id):
    """Scan detail — uses aggregate() to avoid N+1 queries on stats."""
    scan = _get_scan(scan_id, request.user)

    # Single aggregate query for all stats (avoids N+1)
    stats = Lead.objects.filter(scan=scan).aggregate(
        total=Count("id"),
        p1=Count("id", filter=Q(priority="P1")),
        p2=Count("id", filter=Q(priority="P2")),
        p3=Count("id", filter=Q(priority="P3")),
        with_email=Count("id", filter=Q(verified_email__isnull=False) & ~Q(verified_email="")),
        with_linkedin=Count("id", filter=Q(linkedin_url__isnull=False) & ~Q(linkedin_url="")),
        editorial=Count("id", filter=Q(domain_type="editorial")),
        vendor=Count("id", filter=Q(domain_type="vendor")),
    )

    from django.db.models import Exists, OuterRef

    # Mark leads whose domain was already seen in another scan by this user.
    # Uses the global_domain_hash so it works even if domain strings differ slightly.
    # Only considers scans that still exist — deleting a scan un-marks its leads.
    seen_elsewhere = Lead.objects.filter(
        global_domain_hash=OuterRef("global_domain_hash"),
        scan__user=request.user,
        scan__isnull=False,
    ).exclude(scan=scan).exclude(global_domain_hash="")

    leads = (
        Lead.objects.filter(scan=scan)
        .prefetch_related("contacts")
        .annotate(is_repeat=Exists(seen_elsewhere))
        # Fresh leads first (is_repeat=False < True), then by quality
        .order_by("is_repeat", "priority", "-relevance_score", "domain")
    )

    repeat_count = leads.filter(is_repeat=True).count()
    untouched_count = Lead.objects.filter(scan=scan, last_checked_at__isnull=True).count()

    return render(request, "leads/scan_detail.html", {
        "scan": scan,
        "keywords": scan.keywords.all(),
        "leads": leads,
        "p1_count": stats["p1"],
        "p2_count": stats["p2"],
        "p3_count": stats["p3"],
        "email_count": stats["with_email"],
        "editorial_count": stats["editorial"],
        "vendor_count": stats["vendor"],
        "linkedin_count": stats["with_linkedin"],
        "untouched_count": untouched_count,
        "repeat_count": repeat_count,
        "fresh_count": stats["total"] - repeat_count,
    })


@login_required
def scan_status_api(request, scan_id):
    scan = _get_scan(scan_id, request.user)

    # Stale-lock auto-recovery: if re-enrich has been "running" for > 25 min
    # without finishing, the background thread almost certainly died. Mark
    # it failed so the UI stops spinning and the user can retry.
    if scan.reenrich_status == "running" and scan.reenrich_started_at:
        stale_s = (timezone.now() - scan.reenrich_started_at).total_seconds()
        if stale_s > 25 * 60:
            scan.reenrich_status = "failed"
            scan.reenrich_message = (
                f"Auto-recovered: background process died (was running {int(stale_s/60)}m)"
            )
            scan.save(update_fields=["reenrich_status", "reenrich_message"])

    return JsonResponse({
        "status": scan.status,
        "progress_message": scan.progress_message,
        "progress_percent": scan.progress_percent,
        "total_leads_found": scan.total_leads_found,
        "completed_at": scan.completed_at.isoformat() if scan.completed_at else None,
        "reenrich_status": scan.reenrich_status,
        "reenrich_progress": scan.reenrich_progress,
        "reenrich_message": scan.reenrich_message,
        "reenrich_stats": scan.reenrich_stats,
    })


@login_required
@require_POST
def reset_scan_status(request, scan_id):
    """Force-reset a scan stuck in running state back to completed."""
    scan = _get_scan(scan_id, request.user)
    real_lead_count = Lead.objects.filter(scan=scan).count()
    scan.status = "completed"
    scan.progress_percent = 100
    scan.total_leads_found = real_lead_count
    scan.progress_message = f"Scan complete. {real_lead_count} leads."
    scan.reenrich_status = "idle"
    scan.reenrich_progress = 0
    scan.reenrich_message = ""
    scan.save()
    messages.success(request, f"Scan reset to completed ({real_lead_count} leads).")
    return redirect("leads:scan_detail", scan_id=scan_id)


@login_required
def lead_list(request, scan_id):
    """Paginated, filterable lead list."""
    scan = _get_scan(scan_id, request.user)
    leads = Lead.objects.filter(scan=scan).prefetch_related("contacts")

    priority = request.GET.get("priority")
    has_email = request.GET.get("has_email")
    email_status = request.GET.get("email_status")
    domain_type = request.GET.get("domain_type")
    outreach = request.GET.get("outreach")
    search = request.GET.get("q")
    per_page = int(request.GET.get("per_page", 50))

    if priority:
        leads = leads.filter(priority=priority)
    if has_email == "yes":
        leads = leads.filter(verified_email__isnull=False).exclude(verified_email="")
    elif has_email == "no":
        leads = leads.filter(Q(verified_email__isnull=True) | Q(verified_email=""))
    if email_status:
        leads = leads.filter(email_status=email_status)
    if domain_type:
        leads = leads.filter(domain_type=domain_type)
    if outreach:
        leads = leads.filter(outreach_status=outreach)
    if search:
        leads = leads.filter(
            Q(domain__icontains=search) | Q(verified_email__icontains=search) | Q(page_title__icontains=search)
        )

    leads = leads.order_by("priority", "-relevance_score", "domain")
    paginator = Paginator(leads, per_page)
    page_obj = paginator.get_page(request.GET.get("page", 1))

    return render(request, "leads/lead_list.html", {
        "scan": scan,
        "page_obj": page_obj,
        "leads": page_obj.object_list,
        "current_priority": priority or "",
        "current_has_email": has_email or "",
        "current_email_status": email_status or "",
        "current_domain_type": domain_type or "",
        "current_outreach": outreach or "",
        "current_search": search or "",
        "per_page": per_page,
        "total_count": paginator.count,
    })


@login_required
def lead_detail_api(request, lead_id):
    """Return full lead data as JSON for modal rendering."""
    lead = get_object_or_404(Lead, pk=lead_id)
    if not request.user.is_staff and lead.scan.user != request.user:
        raise Http404
    all_emails = []
    if lead.all_emails_json:
        try:
            all_emails = json_module.loads(lead.all_emails_json)
        except Exception:
            pass

    contacts = [
        {
            "name": c.name,
            "title": c.title,
            "role_category": c.get_role_category_display(),
            "email": c.email,
            "email_status": c.email_status,
            "phone": c.phone,
            "linkedin_url": c.linkedin_url,
            "source_url": c.source_url,
            "confidence": c.confidence,
        }
        for c in lead.contacts.all()
    ]

    history = [
        {
            "timestamp": h.created_at.isoformat(),
            "previous_status": h.previous_status,
            "new_status": h.new_status,
            "note": h.note,
            "actor": h.actor,
        }
        for h in lead.history.all()
    ]

    return JsonResponse({
        "id": lead.id,
        "domain": lead.domain,
        "business_name": lead.business_name,
        "business_description": lead.business_description,
        "page_url": lead.page_url,
        "page_title": lead.page_title,
        "matched_keyword": lead.matched_keyword,
        "priority": lead.priority,
        "relevance_score": lead.relevance_score,
        "domain_type": lead.get_domain_type_display(),
        "lead_type": lead.lead_type,
        "verified_email": lead.verified_email,
        "email_status": lead.email_status,
        "email_source": lead.email_source,
        "phone": lead.phone,
        "phone_source": lead.phone_source,
        "linkedin_url": lead.linkedin_url,
        "contact_form_url": lead.contact_form_url,
        "outreach_status": lead.outreach_status,
        "outreach_notes": lead.outreach_notes,
        "all_emails": all_emails,
        "contacts": contacts,
        "history": history,
    })


@login_required
@require_POST
def update_outreach(request, lead_id):
    """Update outreach status — creates OutreachHistory record."""
    lead = get_object_or_404(Lead, pk=lead_id)
    if not request.user.is_staff and lead.scan.user != request.user:
        raise Http404
    new_status = request.POST.get("outreach_status", "")
    note = request.POST.get("outreach_notes", "")

    if new_status and new_status in dict(Lead.OUTREACH_STATUS_CHOICES):
        prev_status = lead.outreach_status
        lead.outreach_status = new_status
        if note:
            lead.outreach_notes = note
        if new_status == "contacted" and not lead.outreach_date:
            lead.outreach_date = timezone.now()
        lead.save()

        # Log history
        OutreachHistory.objects.create(
            lead=lead,
            previous_status=prev_status,
            new_status=new_status,
            note=note,
            actor=request.user.username if request.user.is_authenticated else "anonymous",
        )

        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return JsonResponse({"ok": True, "status": new_status})
        messages.success(request, f"Updated {lead.domain} to '{new_status}'")
    return redirect("leads:scan_detail", scan_id=lead.scan_id)


@login_required
@require_POST
def bulk_update_outreach(request, scan_id):
    """Update multiple leads at once. Form: lead_ids[], outreach_status, note."""
    scan = _get_scan(scan_id, request.user)
    lead_ids = request.POST.getlist("lead_ids")
    new_status = request.POST.get("outreach_status", "")
    note = request.POST.get("outreach_notes", "")

    if not lead_ids:
        messages.warning(request, "No leads selected")
        return redirect("leads:scan_detail", scan_id=scan_id)

    if new_status not in dict(Lead.OUTREACH_STATUS_CHOICES):
        messages.error(request, "Invalid status")
        return redirect("leads:scan_detail", scan_id=scan_id)

    leads = Lead.objects.filter(scan=scan, id__in=lead_ids)
    now = timezone.now()
    updated = 0

    for lead in leads:
        prev = lead.outreach_status
        lead.outreach_status = new_status
        if note:
            lead.outreach_notes = note
        if new_status == "contacted" and not lead.outreach_date:
            lead.outreach_date = now
        lead.save()
        OutreachHistory.objects.create(
            lead=lead,
            previous_status=prev,
            new_status=new_status,
            note=note or f"Bulk update ({len(lead_ids)} leads)",
            actor=request.user.username if request.user.is_authenticated else "anonymous",
        )
        updated += 1

    messages.success(request, f"Updated {updated} leads to '{new_status}'")
    return redirect("leads:scan_detail", scan_id=scan_id)


@login_required
@require_POST
def reenrich_scan_missing(request, scan_id):
    """Bulk re-enrich all leads in a scan that lack email, phone, or sales contacts.

    Runs in background. Returns immediately, user can watch scan progress.
    """
    scan = _get_scan(scan_id, request.user)

    # Leads missing email, phone, contacts, or business name
    missing_leads = Lead.objects.filter(scan=scan).filter(
        Q(business_name="")
        | Q(verified_email__isnull=True) | Q(verified_email="")
        | Q(phone="") | Q(phone__isnull=True)
        | Q(contacts__isnull=True)
    ).distinct()
    count = missing_leads.count()

    if count == 0:
        messages.info(request, "All leads already have complete data.")
        return redirect("leads:scan_detail", scan_id=scan.id)

    from leads.tasks import reenrich_missing_leads_in_background
    reenrich_missing_leads_in_background(scan.id)
    messages.success(request, f"Re-enriching {count} leads (email + phone + contacts) in background.")
    return redirect("leads:scan_detail", scan_id=scan.id)


@login_required
@require_POST
def resume_scan(request, scan_id):
    """Resume enrichment for leads that were never touched (interrupted scan).

    Only processes leads with last_checked_at=NULL — they were discovered
    but the enrichment pipeline was killed before reaching them.
    """
    scan = _get_scan(scan_id, request.user)

    # Block only if a process started recently (< 3 min ago) — it's genuinely active.
    # If it's been running longer without completing, the thread is almost certainly
    # dead and the stale state was never cleared. Allow Resume to override it.
    if scan.reenrich_status == "running":
        stale = True
        if scan.reenrich_started_at:
            elapsed_s = (timezone.now() - scan.reenrich_started_at).total_seconds()
            if elapsed_s < 180:
                stale = False
        if not stale:
            messages.warning(request, "A process just started — wait a moment before retrying.")
            return redirect("leads:scan_detail", scan_id=scan.id)
        # Stale lock — reset it and proceed
        scan.reenrich_status = "idle"
        scan.save(update_fields=["reenrich_status"])

    untouched = Lead.objects.filter(scan=scan, last_checked_at__isnull=True).count()

    if untouched == 0:
        messages.info(request, "All leads have already been processed — nothing to resume.")
        return redirect("leads:scan_detail", scan_id=scan.id)

    resume_scan_in_background(scan.id)
    messages.success(
        request,
        f"Resuming scan — enriching {untouched} untouched leads in background (90 min budget). "
        "Progress bar will appear above."
    )
    return redirect("leads:scan_detail", scan_id=scan.id)


@login_required
@require_POST
def reenrich_lead(request, lead_id):
    """Retry enrichment for a single lead. Runs synchronously (fast)."""
    lead = get_object_or_404(Lead, pk=lead_id)
    if not request.user.is_staff and lead.scan.user != request.user:
        raise Http404

    from providers.scraper import scrape_contacts
    from core.email_verify import verify_email
    import asyncio, sys

    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        contact = loop.run_until_complete(
            asyncio.wait_for(scrape_contacts(lead.domain), timeout=90)
        )
    except Exception:
        contact = None
    finally:
        loop.close()

    if contact:
        if contact.email:
            lead.verified_email = contact.email
            lead.email_source = contact.email_source
            is_pattern = (contact.email_source or "").startswith("pattern:")
            if is_pattern:
                lead.email_status = "pattern"
            else:
                try:
                    v = verify_email(contact.email)
                    lead.email_status = v["status"]
                except Exception:
                    lead.email_status = "unverified"
        if contact.linkedin_url:
            lead.linkedin_url = contact.linkedin_url
        if contact.contact_form_url:
            lead.contact_form_url = contact.contact_form_url
        if getattr(contact, "phone", None) and not lead.phone:
            lead.phone = contact.phone[:64]
            lead.phone_source = (getattr(contact, "phone_source", None) or "")[:512]
        if contact.business_name:
            lead.business_name = contact.business_name
        if contact.business_description:
            lead.business_description = contact.business_description
        if contact.all_emails:
            lead.all_emails_json = json_module.dumps(contact.all_emails[:10])

        # Contacts
        if contact.sales_contacts:
            for sc in contact.sales_contacts[:20]:
                try:
                    sc_status = "unverified"
                    if sc.email:
                        try:
                            v = verify_email(sc.email)
                            sc_status = v["status"]
                        except Exception:
                            pass
                    Contact.objects.update_or_create(
                        lead=lead, name=sc.name[:255], email=sc.email[:255],
                        defaults={
                            "title": sc.title[:255], "role_category": sc.role_category,
                            "email_status": sc_status,
                            "phone": (getattr(sc, "phone", "") or "")[:64],
                            "linkedin_url": sc.linkedin_url[:512],
                            "source_url": sc.source_url[:1024], "confidence": sc.confidence,
                        },
                    )
                except Exception:
                    pass

        lead.last_checked_at = timezone.now()
        lead.save()

        found_parts = []
        if lead.verified_email:
            found_parts.append(f"email: {lead.verified_email}")
        if lead.phone:
            found_parts.append(f"phone: {lead.phone}")
        contacts_count = lead.contacts.count()
        if contacts_count:
            found_parts.append(f"{contacts_count} contact(s)")

        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return JsonResponse({
                "ok": True,
                "email": lead.verified_email,
                "email_status": lead.email_status,
                "phone": lead.phone,
                "contacts_count": contacts_count,
            })
        summary = ", ".join(found_parts) if found_parts else "no new data found"
        messages.success(request, f"Re-enriched {lead.domain}: {summary}")
    else:
        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return JsonResponse({"ok": False, "error": "Scrape failed or timed out"})
        messages.warning(request, f"Re-enrichment of {lead.domain} failed")

    return redirect("leads:scan_detail", scan_id=lead.scan_id)


@login_required
def export_xlsx(request, scan_id):
    scan = _get_scan(scan_id, request.user)
    buf = export_scan_to_xlsx(scan)
    response = HttpResponse(
        buf.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="leads_scan_{scan.id}.xlsx"'
    return response


@login_required
def export_csv(request, scan_id):
    """CSV export — mirrors every column shown in the Lead Details modal."""
    scan = _get_scan(scan_id, request.user)
    leads = (
        Lead.objects.filter(scan=scan)
        .prefetch_related("contacts")
        .order_by("priority", "-relevance_score", "domain")
    )

    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="leads_scan_{scan.id}.csv"'
    response.write("\ufeff")
    writer = csv_module.writer(response)
    writer.writerow(BIZ_HEADERS)
    for lead in leads:
        writer.writerow(_biz_row(lead))
    return response


@login_required
def copy_emails_api(request, scan_id):
    scan = _get_scan(scan_id, request.user)
    emails = set()
    for e in (
        Lead.objects.filter(scan=scan, verified_email__isnull=False)
        .exclude(verified_email="").exclude(email_status="invalid")
        .values_list("verified_email", flat=True)
    ):
        emails.add(e.lower())
    for e in (
        Contact.objects.filter(lead__scan=scan, email__isnull=False)
        .exclude(email="").exclude(email_status="invalid")
        .values_list("email", flat=True)
    ):
        emails.add(e.lower())
    return HttpResponse("\n".join(sorted(emails)), content_type="text/plain")



@login_required
def delete_scan(request, scan_id):
    scan = _get_scan(scan_id, request.user)
    if request.method == "POST":
        scan.delete()
        _renumber_user_scans(request.user)
        messages.success(request, "Scan deleted.")
        return redirect("leads:dashboard")
    return redirect("leads:scan_detail", scan_id=scan_id)


# ── Auth ──────────────────────────────────────────────────────────────────────

def register_view(request):
    if request.user.is_authenticated:
        return redirect("leads:dashboard")
    if request.method == "POST":
        form = UserCreationForm(request.POST)
        if form.is_valid():
            from django.db import IntegrityError
            try:
                user = form.save()
                login(request, user)
                messages.success(request, f"Welcome, {user.username}! Your account has been created.")
                return redirect("leads:dashboard")
            except IntegrityError:
                form.add_error("username", "That username is already taken. Please choose another.")
    else:
        form = UserCreationForm()
    return render(request, "registration/register.html", {"form": form})


# ── Admin Panel ───────────────────────────────────────────────────────────────

@staff_member_required
def admin_overview(request):
    from datetime import timedelta
    thirty_days_ago = timezone.now() - timedelta(days=30)

    users = User.objects.annotate(
        scan_count=Count("scans"),
        lead_count=Count("scans__leads"),
        last_scan=Max("scans__created_at"),
    ).order_by("-date_joined")

    stats = {
        "total_users": User.objects.count(),
        "active_users": User.objects.filter(scans__created_at__gte=thirty_days_ago).distinct().count(),
        "total_scans": Scan.objects.count(),
        "running_scans": Scan.objects.filter(status="running").count(),
        "total_leads": Lead.objects.count(),
        "p1_leads": Lead.objects.filter(priority="P1").count(),
        "p2_leads": Lead.objects.filter(priority="P2").count(),
        "p3_leads": Lead.objects.filter(priority="P3").count(),
        "leads_with_email": Lead.objects.exclude(verified_email="").exclude(verified_email__isnull=True).count(),
        "leads_with_phone": Lead.objects.exclude(phone="").exclude(phone__isnull=True).count(),
        "leads_with_contacts": Lead.objects.filter(contacts__isnull=False).distinct().count(),
    }

    recent_scans = Scan.objects.select_related("user").order_by("-created_at")[:10]

    return render(request, "admin_panel/overview.html", {
        "stats": stats,
        "users": users,
        "recent_scans": recent_scans,
    })


@staff_member_required
def admin_users(request):
    users = User.objects.annotate(
        scan_count=Count("scans"),
        lead_count=Count("scans__leads"),
        last_scan=Max("scans__created_at"),
    ).order_by("-date_joined")

    search = request.GET.get("q", "")
    if search:
        users = users.filter(
            Q(username__icontains=search) | Q(email__icontains=search)
        )

    paginator = Paginator(users, 25)
    page_obj = paginator.get_page(request.GET.get("page", 1))

    return render(request, "admin_panel/users.html", {
        "page_obj": page_obj,
        "search": search,
        "total_users": User.objects.count(),
    })


@staff_member_required
def admin_user_detail(request, user_id):
    target_user = get_object_or_404(User, pk=user_id)
    scans = Scan.objects.filter(user=target_user).annotate(
        lead_count=Count("leads"),
        p1_count=Count("leads", filter=Q(leads__priority="P1")),
        email_count=Count("leads", filter=Q(leads__verified_email__isnull=False) & ~Q(leads__verified_email="")),
    ).order_by("-created_at")

    user_leads = Lead.objects.filter(scan__user=target_user)
    stats = {
        "total_scans": scans.count(),
        "total_leads": user_leads.count(),
        "p1_leads": user_leads.filter(priority="P1").count(),
        "with_email": user_leads.exclude(verified_email="").exclude(verified_email__isnull=True).count(),
        "with_phone": user_leads.exclude(phone="").exclude(phone__isnull=True).count(),
        "contacted": user_leads.exclude(outreach_status="new").count(),
    }

    return render(request, "admin_panel/user_detail.html", {
        "target_user": target_user,
        "scans": scans,
        "stats": stats,
    })


@staff_member_required
@require_POST
def admin_toggle_user(request, user_id):
    target_user = get_object_or_404(User, pk=user_id)
    if target_user == request.user:
        messages.error(request, "You cannot deactivate your own account.")
        return redirect("admin_users")
    target_user.is_active = not target_user.is_active
    target_user.save(update_fields=["is_active"])
    state = "activated" if target_user.is_active else "deactivated"
    messages.success(request, f"User {target_user.username} has been {state}.")
    return redirect("admin_users")


@staff_member_required
@require_POST
def admin_make_staff(request, user_id):
    target_user = get_object_or_404(User, pk=user_id)
    target_user.is_staff = not target_user.is_staff
    target_user.save(update_fields=["is_staff"])
    role = "granted staff access" if target_user.is_staff else "removed staff access"
    messages.success(request, f"User {target_user.username}: {role}.")
    return redirect("admin_users")


@staff_member_required
def admin_scans(request):
    scans = Scan.objects.select_related("user").annotate(
        lead_count=Count("leads"),
    ).order_by("-created_at")

    status_filter = request.GET.get("status", "")
    user_filter = request.GET.get("user", "")
    if status_filter:
        scans = scans.filter(status=status_filter)
    if user_filter:
        scans = scans.filter(user__username__icontains=user_filter)

    paginator = Paginator(scans, 30)
    page_obj = paginator.get_page(request.GET.get("page", 1))

    return render(request, "admin_panel/scans.html", {
        "page_obj": page_obj,
        "status_filter": status_filter,
        "user_filter": user_filter,
        "status_choices": Scan.STATUS_CHOICES,
    })
