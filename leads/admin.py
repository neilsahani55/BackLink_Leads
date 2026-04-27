from django.contrib import admin
from leads.models import Scan, ScanKeyword, Lead, Contact, OutreachHistory


class ScanKeywordInline(admin.TabularInline):
    model = ScanKeyword
    extra = 0


class ContactInline(admin.TabularInline):
    model = Contact
    extra = 0
    fields = ["name", "title", "role_category", "email", "email_status", "confidence"]


@admin.register(Scan)
class ScanAdmin(admin.ModelAdmin):
    list_display = ["id", "user", "keywords_display", "status", "total_leads_found", "created_at"]
    list_filter = ["status", "user"]
    search_fields = ["user__username"]
    inlines = [ScanKeywordInline]


@admin.register(Lead)
class LeadAdmin(admin.ModelAdmin):
    list_display = ["domain", "business_name", "priority", "relevance_score",
                    "domain_type", "verified_email", "email_status",
                    "outreach_status", "scan"]
    list_filter = ["priority", "domain_type", "email_status", "outreach_status"]
    search_fields = ["domain", "business_name", "verified_email"]
    list_editable = ["outreach_status"]
    inlines = [ContactInline]


@admin.register(Contact)
class ContactAdmin(admin.ModelAdmin):
    list_display = ["name", "title", "role_category", "email", "email_status", "lead"]
    list_filter = ["role_category", "email_status"]
    search_fields = ["name", "email", "title"]


@admin.register(OutreachHistory)
class OutreachHistoryAdmin(admin.ModelAdmin):
    list_display = ["lead", "previous_status", "new_status", "actor", "created_at"]
    list_filter = ["new_status", "actor"]
    readonly_fields = ["created_at"]
