"""Export leads to Excel — full Lead-Details coverage.

Four sheets match every field the Lead Details modal shows:
  1. Businesses         — one row per lead with every tracked field
  2. Sales Contacts     — one row per person across all leads
  3. All Emails         — every email found (lead + contacts + all_emails_json)
  4. Outreach History   — full audit trail of status changes

All values are sanitized for safe Excel writing.
"""
from __future__ import annotations

import io
import json
import re
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

from leads.models import Scan, Lead, Contact, OutreachHistory

PRIORITY_FILLS = {
    "P1": PatternFill(start_color="C6EFCE", end_color="C6EFCE", fill_type="solid"),
    "P2": PatternFill(start_color="FFEB9C", end_color="FFEB9C", fill_type="solid"),
    "P3": PatternFill(start_color="FFC7CE", end_color="FFC7CE", fill_type="solid"),
}
HEADER_FILL = PatternFill(start_color="4472C4", end_color="4472C4", fill_type="solid")
HEADER_FONT = Font(color="FFFFFF", bold=True, size=11)
THIN = Border(
    left=Side("thin"), right=Side("thin"),
    top=Side("thin"), bottom=Side("thin"),
)

MAX_CELL_LEN = 32000
ILLEGAL_XML_RE = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]")


def _clean(value):
    """Sanitize any value for safe Excel writing."""
    if value is None:
        return ""
    if isinstance(value, (int, float, bool)):
        return value
    if not isinstance(value, str):
        value = str(value)
    value = ILLEGAL_XML_RE.sub("", value)
    if len(value) > MAX_CELL_LEN:
        value = value[:MAX_CELL_LEN] + "…"
    return value


def _fmt_dt(dt) -> str:
    return dt.strftime("%Y-%m-%d %H:%M") if dt else ""


def _parse_all_emails(lead: Lead) -> list[dict]:
    if not lead.all_emails_json:
        return []
    try:
        data = json.loads(lead.all_emails_json)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _contacts_summary(lead: Lead, limit: int = 20) -> str:
    """Compact multi-line string listing every contact (shown in Businesses sheet)."""
    lines = []
    for p in lead.contacts.all()[:limit]:
        parts = [p.name or "?"]
        if p.title:
            parts.append(p.title)
        if p.email:
            parts.append(f"<{p.email}>")
        if p.phone:
            parts.append(p.phone)
        if p.linkedin_url:
            parts.append(p.linkedin_url)
        lines.append(" | ".join(parts))
    return "\n".join(lines)


def _all_emails_summary(emails: list[dict], limit: int = 15) -> str:
    if not emails:
        return ""
    rows = []
    for e in emails[:limit]:
        if isinstance(e, dict):
            addr = e.get("email", "")
            if addr:
                rows.append(addr)
        elif isinstance(e, str):
            rows.append(e)
    return "\n".join(rows)


def _write_header(ws, headers):
    for col, h in enumerate(headers, 1):
        c = ws.cell(row=1, column=col, value=_clean(h))
        c.font = HEADER_FONT
        c.fill = HEADER_FILL
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c.border = THIN
    ws.row_dimensions[1].height = 28
    ws.freeze_panes = "A2"


def _write_row(ws, row_num: int, values: list, prio_fill_col: int | None = None, prio: str | None = None):
    for col, v in enumerate(values, 1):
        cell = ws.cell(row=row_num, column=col, value=_clean(v))
        cell.border = THIN
        cell.alignment = Alignment(vertical="top", wrap_text=True)
    if prio_fill_col is not None and prio:
        fill = PRIORITY_FILLS.get(prio)
        if fill:
            ws.cell(row=row_num, column=prio_fill_col).fill = fill


def _autosize(ws, min_width: int = 12, max_width: int = 60):
    for col_idx, col in enumerate(ws.columns, 1):
        widths = []
        for cell in col:
            v = cell.value
            if v is None:
                continue
            s = str(v)
            longest_line = max((len(line) for line in s.split("\n")), default=0)
            widths.append(longest_line)
        mx = max(widths, default=min_width)
        width = max(min_width, min(mx + 3, max_width))
        ws.column_dimensions[get_column_letter(col_idx)].width = width


# ── Column definitions — single source of truth, used by XLSX + CSV ──
BIZ_HEADERS = [
    "Priority", "Score", "Business Name", "Domain", "Website URL",
    "Description", "Industry",
    "Domain Type", "Lead Type",
    "General Email", "Email Status", "Email Source",
    "All Emails Found (count)", "All Emails Found",
    "Company Phone", "Phone Source",
    "LinkedIn (Company)", "Contact Form",
    "# Sales Contacts", "Sales Contacts (name | title | email | phone | linkedin)",
    "Domain Age (days)", "Keywords Matched (count)", "Matched Keyword",
    "Page Title", "Page URL",
    "Outreach Status", "Outreach Notes", "Outreach Date", "Follow-up Date",
    "First Seen", "Last Checked",
]


def _biz_row(lead: Lead) -> list:
    all_emails = _parse_all_emails(lead)
    return [
        lead.priority or "",
        lead.relevance_score or 0,
        lead.business_name or lead.domain,
        lead.domain,
        f"https://{lead.domain}" if lead.domain else "",
        lead.business_description or "",
        lead.industry or "",
        lead.get_domain_type_display() if lead.domain_type else "",
        lead.lead_type or "",
        lead.verified_email or "",
        lead.get_email_status_display() if lead.email_status else "",
        lead.email_source or "",
        len(all_emails),
        _all_emails_summary(all_emails),
        lead.phone or "",
        lead.phone_source or "",
        lead.linkedin_url or "",
        lead.contact_form_url or "",
        lead.contacts.count(),
        _contacts_summary(lead),
        lead.domain_age_days if lead.domain_age_days is not None else "",
        lead.keyword_match_count or 0,
        lead.matched_keyword or "",
        lead.page_title or "",
        lead.page_url or "",
        lead.get_outreach_status_display() if lead.outreach_status else "",
        lead.outreach_notes or "",
        _fmt_dt(lead.outreach_date),
        _fmt_dt(lead.follow_up_date),
        _fmt_dt(lead.first_seen_at),
        _fmt_dt(lead.last_checked_at),
    ]


def export_scan_to_xlsx(scan: Scan) -> io.BytesIO:
    leads = (
        Lead.objects.filter(scan=scan)
        .prefetch_related("contacts", "history")
        .order_by("priority", "-relevance_score", "domain")
    )
    wb = Workbook()

    # ── Sheet 1: Businesses ─────────────────────────────
    ws = wb.active
    ws.title = "Businesses"
    _write_header(ws, BIZ_HEADERS)
    for row_num, lead in enumerate(leads, 2):
        _write_row(ws, row_num, _biz_row(lead), prio_fill_col=1, prio=lead.priority)
    _autosize(ws)

    # ── Sheet 2: Sales Contacts ─────────────────────────
    ws2 = wb.create_sheet("Sales Contacts")
    contact_headers = [
        "Priority", "Business", "Domain",
        "Contact Name", "Title", "Role Category",
        "Email", "Email Status", "Phone",
        "LinkedIn", "Source Page", "Confidence",
        "Found At",
    ]
    _write_header(ws2, contact_headers)
    all_contacts = (
        Contact.objects.filter(lead__scan=scan)
        .select_related("lead")
        .order_by("lead__priority", "lead__domain", "-confidence")
    )
    for row_num, person in enumerate(all_contacts, 2):
        lead = person.lead
        vals = [
            lead.priority or "",
            lead.business_name or lead.domain,
            lead.domain,
            person.name or "",
            person.title or "",
            person.get_role_category_display() if person.role_category else "",
            person.email or "",
            person.email_status or "",
            person.phone or "",
            person.linkedin_url or "",
            person.source_url or "",
            round(person.confidence or 0, 2),
            _fmt_dt(person.created_at),
        ]
        _write_row(ws2, row_num, vals, prio_fill_col=1, prio=lead.priority)
    _autosize(ws2)

    # ── Sheet 3: All Emails ─────────────────────────────
    ws3 = wb.create_sheet("All Emails")
    email_headers = [
        "Email", "Kind", "Status", "Score",
        "Name", "Title", "Business", "Domain", "Source",
    ]
    _write_header(ws3, email_headers)

    seen = set()
    row_num = 2
    for lead in leads:
        # Primary company email
        if lead.verified_email:
            key = lead.verified_email.lower()
            if key not in seen:
                seen.add(key)
                _write_row(ws3, row_num, [
                    lead.verified_email,
                    "General (company)",
                    lead.get_email_status_display() if lead.email_status else "",
                    "",
                    "",
                    "",
                    lead.business_name or lead.domain,
                    lead.domain,
                    lead.email_source or "",
                ])
                row_num += 1
        # Every other email discovered on the site
        for entry in _parse_all_emails(lead):
            if not isinstance(entry, dict):
                continue
            addr = (entry.get("email") or "").strip()
            if not addr:
                continue
            key = addr.lower()
            if key in seen:
                continue
            seen.add(key)
            _write_row(ws3, row_num, [
                addr,
                "Page (discovered)",
                "",
                entry.get("score", ""),
                "",
                "",
                lead.business_name or lead.domain,
                lead.domain,
                entry.get("source", ""),
            ])
            row_num += 1
        # Sales contact emails
        for p in lead.contacts.all():
            if not p.email:
                continue
            key = p.email.lower()
            if key in seen:
                continue
            seen.add(key)
            _write_row(ws3, row_num, [
                p.email,
                "Sales Contact",
                p.email_status or "",
                "",
                p.name or "",
                p.title or "",
                lead.business_name or lead.domain,
                lead.domain,
                p.source_url or "",
            ])
            row_num += 1
    _autosize(ws3)

    # ── Sheet 4: Outreach History ───────────────────────
    ws4 = wb.create_sheet("Outreach History")
    hist_headers = [
        "Timestamp", "Business", "Domain",
        "Previous Status", "New Status", "Note", "Actor",
    ]
    _write_header(ws4, hist_headers)
    history = (
        OutreachHistory.objects.filter(lead__scan=scan)
        .select_related("lead")
        .order_by("-created_at")
    )
    for row_num, h in enumerate(history, 2):
        lead = h.lead
        _write_row(ws4, row_num, [
            _fmt_dt(h.created_at),
            lead.business_name or lead.domain,
            lead.domain,
            h.previous_status or "",
            h.new_status or "",
            h.note or "",
            h.actor or "",
        ])
    _autosize(ws4)

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf
