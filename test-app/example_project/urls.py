from django.contrib import admin
from django.urls import include, path
from library.admin import restricted_site

urlpatterns = [
    path("admin/mcp", include("django_admin_mcp.urls")),
    path("admin/", admin.site.urls),
    path("restricted-admin/", restricted_site.urls),
]
