from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("ops/mcp", include("django_mcp_admin.urls")),
    path("admin/", admin.site.urls),
]
