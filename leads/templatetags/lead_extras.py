"""Custom template filters for lead display."""
import json as _json
from django import template

register = template.Library()


@register.filter
def parse_json(value):
    """Parse a JSON string into a Python object; returns [] on failure."""
    if not value:
        return []
    try:
        return _json.loads(value)
    except Exception:
        return []


@register.filter
def priority_badge(value):
    return {"P1": "bg-success", "P2": "bg-warning text-dark", "P3": "bg-danger"}.get(value, "bg-secondary")


@register.filter
def intent_badge(value):
    return {
        "Alternatives": "bg-info text-dark", "Review": "bg-primary",
        "Comparison": "bg-purple", "Best-of List": "bg-success",
        "Blog/Guide": "bg-secondary", "Directory": "bg-dark",
        "General": "bg-light text-dark border",
    }.get(value, "bg-secondary")


@register.filter
def domain_type_badge(value):
    return {
        "editorial": "bg-info text-dark", "review_platform": "bg-primary",
        "news": "bg-warning text-dark",
        "vendor": "bg-success",  # Vendor is now GOOD (it's a business)
        "directory": "bg-dark", "agency": "bg-secondary",
        "community": "bg-light text-dark border", "unknown": "bg-light text-dark border",
    }.get(value, "bg-light text-dark border")


@register.filter
def role_badge(value):
    return {
        "sales": "bg-success",
        "partnerships": "bg-primary",
        "marketing": "bg-info text-dark",
        "executive": "bg-warning text-dark",
        "editorial": "bg-secondary",
        "support": "bg-light text-dark border",
        "other": "bg-light text-dark border",
    }.get(value, "bg-light text-dark border")
