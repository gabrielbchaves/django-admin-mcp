from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class DjangoAdminMcpConfig(AppConfig):
    """Django app config for django_mcp_admin."""

    name = "django_mcp_admin"
    verbose_name = _("MCP Admin")
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        """Revoke a user's MCP tokens when their password changes."""
        from django.contrib.auth import get_user_model  # noqa: PLC0415
        from django.db.models.signals import post_save, pre_save  # noqa: PLC0415

        from .signals import remember_password_change, revoke_tokens_on_password_change  # noqa: PLC0415

        user_model = get_user_model()
        pre_save.connect(
            remember_password_change, sender=user_model, dispatch_uid="django_mcp_admin.remember_password"
        )
        post_save.connect(
            revoke_tokens_on_password_change,
            sender=user_model,
            dispatch_uid="django_mcp_admin.revoke_on_password",
        )
