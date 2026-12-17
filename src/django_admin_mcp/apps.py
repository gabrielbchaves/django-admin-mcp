from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class DjangoAdminMcpConfig(AppConfig):
    """Django app config for django_admin_mcp."""

    name = "django_admin_mcp"
    verbose_name = _("Admin MCP")
    default_auto_field = "django.db.models.BigAutoField"
