from django.contrib import admin
from django.urls import include, path
from library.admin import restricted_site

from django_admin_mcp.views import AdminMCPView

urlpatterns = [
    path("admin/mcp", include("django_admin_mcp.urls")),
    path("restricted-admin/mcp", AdminMCPView.as_view(admin_site=restricted_site)),
    path("admin/", admin.site.urls),
]
