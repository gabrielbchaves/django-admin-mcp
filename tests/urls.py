from django.contrib import admin
from django.urls import path
from library.admin import restricted_site

from django_admin_mcp.urls import mcp_urls

urlpatterns = [
    *mcp_urls(),
    path("admin/", admin.site.urls),
    *mcp_urls("restricted-admin/mcp", restricted_site),
    path("restricted-admin/", restricted_site.urls),
]
