from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class DjangoAdminMcpConfig(AppConfig):
    """Django app config for django_mcp_admin."""

    name = "django_mcp_admin"
    verbose_name = _("MCP Admin")
    default_auto_field = "django.db.models.BigAutoField"
