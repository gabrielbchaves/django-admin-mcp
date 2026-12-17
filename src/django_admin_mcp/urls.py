from django.urls import path

from .views import AdminMCPView

app_name = "django_admin_mcp"

urlpatterns = [
    path("", AdminMCPView.as_view(), name="mcp"),
]
