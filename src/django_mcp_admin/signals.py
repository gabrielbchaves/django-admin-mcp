from typing import Any

from django.contrib.auth.hashers import is_password_usable

from .conf import get_setting
from .models import AccessToken

PASSWORD_CHANGED_FLAG = "_mcp_admin_password_changed"  # noqa: S105


def remember_password_change(sender: Any, instance: Any, update_fields: Any = None, **kwargs: Any) -> None:
    """Flag a user about to be saved with a new password.

    Follows Django: a password set with ``set_password`` counts, a hash upgrade at login
    does not. Disabling the password counts too.
    """
    changed = False
    password = getattr(instance, "password", None)
    if (
        instance.pk is not None
        and not instance._state.adding
        and isinstance(password, str)
        and (update_fields is None or "password" in update_fields)
    ):
        if getattr(instance, "_password", None) is not None:
            changed = True
        elif not is_password_usable(password):
            stored = sender._default_manager.filter(pk=instance.pk).values_list("password", flat=True).first()
            changed = stored is not None and stored != password

    setattr(instance, PASSWORD_CHANGED_FLAG, changed)


def revoke_tokens_on_password_change(sender: Any, instance: Any, **kwargs: Any) -> None:
    """Revoke the MCP tokens of a user whose password was just changed."""
    if not getattr(instance, PASSWORD_CHANGED_FLAG, False):
        return

    setattr(instance, PASSWORD_CHANGED_FLAG, False)
    if get_setting("REVOKE_TOKENS_ON_PASSWORD_CHANGE"):
        AccessToken.objects.revoke(user=instance)
