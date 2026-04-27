from django.urls import path
from leads import views

app_name = "leads"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("scan/new/", views.new_scan, name="new_scan"),
    path("api/suggest-keywords/", views.suggest_keywords_api, name="suggest_keywords"),
    path("scan/<int:scan_id>/", views.scan_detail, name="scan_detail"),
    path("scan/<int:scan_id>/status/", views.scan_status_api, name="scan_status"),
    path("scan/<int:scan_id>/leads/", views.lead_list, name="lead_list"),
    path("scan/<int:scan_id>/export/xlsx/", views.export_xlsx, name="export_xlsx"),
    path("scan/<int:scan_id>/export/csv/", views.export_csv, name="export_csv"),
    path("scan/<int:scan_id>/emails/", views.copy_emails_api, name="copy_emails"),
    path("scan/<int:scan_id>/bulk-update/", views.bulk_update_outreach, name="bulk_update"),
    path("scan/<int:scan_id>/reenrich-missing/", views.reenrich_scan_missing, name="reenrich_missing"),
    path("scan/<int:scan_id>/resume/", views.resume_scan, name="resume_scan"),
    path("scan/<int:scan_id>/reset/", views.reset_scan_status, name="reset_scan"),
    path("scan/<int:scan_id>/delete/", views.delete_scan, name="delete_scan"),
    path("lead/<int:lead_id>/detail/", views.lead_detail_api, name="lead_detail"),
    path("lead/<int:lead_id>/outreach/", views.update_outreach, name="update_outreach"),
    path("lead/<int:lead_id>/reenrich/", views.reenrich_lead, name="reenrich_lead"),
]
