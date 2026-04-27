"""Root URL configuration."""
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import path, include
from leads import views as lead_views

urlpatterns = [
    path("admin/", admin.site.urls),

    # Auth
    path("login/", auth_views.LoginView.as_view(template_name="registration/login.html"), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("register/", lead_views.register_view, name="register"),

    # Custom admin panel (staff only)
    path("admin-panel/", lead_views.admin_overview, name="admin_overview"),
    path("admin-panel/users/", lead_views.admin_users, name="admin_users"),
    path("admin-panel/users/<int:user_id>/", lead_views.admin_user_detail, name="admin_user_detail"),
    path("admin-panel/users/<int:user_id>/toggle-active/", lead_views.admin_toggle_user, name="admin_toggle_user"),
    path("admin-panel/users/<int:user_id>/make-staff/", lead_views.admin_make_staff, name="admin_make_staff"),
    path("admin-panel/scans/", lead_views.admin_scans, name="admin_scans"),

    path("", include("leads.urls")),
]
