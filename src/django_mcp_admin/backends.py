from typing import Any

from django.contrib.auth.backends import BaseBackend
from django.contrib.auth.base_user import AbstractBaseUser
from django.http import HttpRequest
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from .models import TOKEN_PREFIX, AccessToken, hash_token


class AccessTokenBackend(BaseBackend):
    """Authenticate MCP requests carrying an ``AccessToken`` bearer secret.

    It grants no permissions on its own: permissions keep coming from the other
    configured backends (usually ``ModelBackend``).
    """

    @sensitive_variables("mcp_token")
    def authenticate(
        self,
        request: HttpRequest | None,
        mcp_token: str | None = None,
        mcp_resource: str | None = None,
        **kwargs: Any,
    ) -> AbstractBaseUser | None:
        """Return the active user that owns ``mcp_token``, if it is valid for ``mcp_resource``."""
        if not mcp_token or not mcp_token.startswith(TOKEN_PREFIX):
            return None

        token = AccessToken.objects.select_related("user").filter(key_hash=hash_token(mcp_token)).first()
        if (
            token is None
            or token.is_expired
            or not token.allows_resource(mcp_resource)
            or not getattr(token.user, "is_active", False)
        ):
            return None

        AccessToken.objects.filter(pk=token.pk).update(last_used_at=timezone.now())
        user: AbstractBaseUser = token.user
        return user

    def get_user(self, user_id: Any) -> AbstractBaseUser | None:
        """Sessions are never created for token logins."""
        return None
