"""Django ORM models for keyword-based lead discovery with outreach tracking."""
from django.conf import settings
from django.db import models
from django.utils import timezone


class Scan(models.Model):
    """A scan job — user submits keywords to find leads."""

    STATUS_CHOICES = [
        ("pending", "Pending"),
        ("running", "Running"),
        ("completed", "Completed"),
        ("failed", "Failed"),
    ]

    REENRICH_STATUS_CHOICES = [
        ("idle", "Idle"),
        ("running", "Running"),
        ("completed", "Completed"),
        ("failed", "Failed"),
    ]

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pending")
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    progress_message = models.TextField(blank=True, default="")
    progress_percent = models.IntegerField(default=0)
    total_leads_found = models.IntegerField(default=0)
    max_leads = models.IntegerField(default=300)
    skip_enrich = models.BooleanField(default=False)

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True, blank=True,
        related_name="scans",
    )
    # Per-user sequential scan number: user's 1st scan = 1, 2nd = 2, etc.
    scan_number = models.PositiveIntegerField(default=0)

    # Separate re-enrich progress (doesn't affect main scan status)
    reenrich_status = models.CharField(
        max_length=20, choices=REENRICH_STATUS_CHOICES, default="idle",
    )
    reenrich_progress = models.IntegerField(default=0)
    reenrich_message = models.TextField(blank=True, default="")
    reenrich_started_at = models.DateTimeField(null=True, blank=True)
    reenrich_stats = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        kws = ", ".join(k.keyword for k in self.keywords.all()[:3])
        return f"Scan #{self.pk} - {kws} ({self.status})"

    @property
    def keyword_list(self):
        return [k.keyword for k in self.keywords.all()]

    @property
    def keywords_display(self):
        return ", ".join(self.keyword_list)


class ScanKeyword(models.Model):
    scan = models.ForeignKey(Scan, on_delete=models.CASCADE, related_name="keywords")
    keyword = models.CharField(max_length=255)

    def __str__(self):
        return self.keyword


class Lead(models.Model):
    """A website discovered via keyword search — outreach target."""

    PRIORITY_CHOICES = [("P1", "P1"), ("P2", "P2"), ("P3", "P3")]

    DOMAIN_TYPE_CHOICES = [
        ("editorial", "Editorial / Blog"),
        ("review_platform", "Review Platform"),
        ("directory", "Directory / Listing"),
        ("news", "News / Media"),
        ("vendor", "Vendor / Competitor"),
        ("agency", "Agency / Consultancy"),
        ("community", "Community / Forum"),
        ("unknown", "Unknown"),
    ]

    EMAIL_STATUS_CHOICES = [
        ("verified", "Verified"),
        ("likely_valid", "Likely Valid"),
        ("unverified", "Unverified"),
        ("pattern", "Pattern (inferred)"),
        ("invalid", "Invalid"),
        ("none", "No Email"),
    ]

    OUTREACH_STATUS_CHOICES = [
        ("new", "New"),
        ("contacted", "Contacted"),
        ("replied", "Replied"),
        ("interested", "Interested"),
        ("converted", "Converted"),
        ("not_interested", "Not Interested"),
        ("bounced", "Bounced"),
        ("skipped", "Skipped"),
    ]

    # Core fields
    scan = models.ForeignKey(Scan, on_delete=models.CASCADE, related_name="leads")
    domain = models.CharField(max_length=255)
    page_url = models.CharField(max_length=1024, blank=True, default="")
    page_title = models.CharField(max_length=512, blank=True, default="")
    matched_keyword = models.CharField(max_length=255, blank=True, default="")

    # Business details (extracted from scraped homepage)
    business_name = models.CharField(max_length=255, blank=True, default="")
    business_description = models.TextField(blank=True, default="")
    industry = models.CharField(max_length=128, blank=True, default="")

    # Classification
    domain_type = models.CharField(max_length=20, choices=DOMAIN_TYPE_CHOICES, default="unknown")
    lead_type = models.CharField(max_length=64, blank=True, default="")
    priority = models.CharField(max_length=4, choices=PRIORITY_CHOICES, blank=True, default="P3")
    relevance_score = models.IntegerField(default=0, help_text="0-100 weighted relevance score")

    # Contact info
    verified_email = models.CharField(max_length=255, null=True, blank=True)
    email_status = models.CharField(max_length=16, choices=EMAIL_STATUS_CHOICES, default="none")
    email_source = models.CharField(max_length=512, null=True, blank=True)
    phone = models.CharField(max_length=64, blank=True, default="", help_text="Company phone number")
    phone_source = models.CharField(max_length=512, blank=True, default="", help_text="URL where phone was found")
    contact_form_url = models.CharField(max_length=512, null=True, blank=True)
    linkedin_url = models.CharField(max_length=512, null=True, blank=True)
    all_emails_json = models.TextField(blank=True, default="", help_text="JSON list of all found emails")

    # Domain quality signals
    domain_age_days = models.IntegerField(null=True, blank=True)
    keyword_match_count = models.IntegerField(default=1, help_text="How many keywords matched this domain")

    # Outreach tracking
    outreach_status = models.CharField(max_length=20, choices=OUTREACH_STATUS_CHOICES, default="new")
    outreach_notes = models.TextField(blank=True, default="")
    outreach_date = models.DateTimeField(null=True, blank=True)
    follow_up_date = models.DateTimeField(null=True, blank=True)

    # Timestamps
    first_seen_at = models.DateTimeField(auto_now_add=True)
    last_checked_at = models.DateTimeField(null=True, blank=True)

    # Seen across scans (for cross-scan dedup)
    global_domain_hash = models.CharField(max_length=64, blank=True, default="",
                                          help_text="For cross-scan dedup", db_index=True)

    class Meta:
        ordering = ["priority", "-relevance_score", "domain"]
        unique_together = [("scan", "domain")]

    def __str__(self):
        return f"{self.priority} | {self.domain}"

    @property
    def has_contact(self):
        return bool(self.verified_email or self.contact_form_url or self.linkedin_url)

    @property
    def contact_channels(self):
        channels = []
        if self.verified_email:
            channels.append("email")
        if self.linkedin_url:
            channels.append("linkedin")
        if self.contact_form_url:
            channels.append("form")
        return channels


class OutreachHistory(models.Model):
    """Audit trail for lead outreach status changes (who/when/what)."""

    lead = models.ForeignKey("Lead", on_delete=models.CASCADE, related_name="history")
    previous_status = models.CharField(max_length=20, blank=True, default="")
    new_status = models.CharField(max_length=20)
    note = models.TextField(blank=True, default="")
    actor = models.CharField(max_length=100, blank=True, default="system")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.lead.domain}: {self.previous_status} → {self.new_status} @ {self.created_at:%Y-%m-%d %H:%M}"


class Contact(models.Model):
    """A specific person found on a lead's website — salespeople, founders, etc."""

    ROLE_CATEGORY_CHOICES = [
        ("sales", "Sales"),
        ("marketing", "Marketing"),
        ("partnerships", "Partnerships / BD"),
        ("executive", "Executive / Founder"),
        ("editorial", "Editorial"),
        ("support", "Support"),
        ("other", "Other"),
    ]

    lead = models.ForeignKey(Lead, on_delete=models.CASCADE, related_name="contacts")
    name = models.CharField(max_length=255, blank=True, default="")
    title = models.CharField(max_length=255, blank=True, default="",
                             help_text="Job title / role, e.g., 'Head of Sales'")
    role_category = models.CharField(max_length=20, choices=ROLE_CATEGORY_CHOICES, default="other")
    email = models.CharField(max_length=255, blank=True, default="")
    email_status = models.CharField(max_length=16, default="unverified")
    phone = models.CharField(max_length=64, blank=True, default="", help_text="Direct phone or mobile")
    linkedin_url = models.CharField(max_length=512, blank=True, default="")
    source_url = models.CharField(max_length=1024, blank=True, default="",
                                  help_text="Page where this contact was found")
    confidence = models.FloatField(default=0.5)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-confidence", "name"]

    def __str__(self):
        return f"{self.name or '?'} ({self.title or self.role_category}) - {self.email or '-'}"
