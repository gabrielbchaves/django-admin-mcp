import hashlib
import secrets
from datetime import datetime

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

TOKEN_PREFIX = "dam_"  # noqa: S105


def hash_token(raw: str) -> str:
    """Return the SHA-256 hex digest stored for a raw token."""
    return hashlib.sha256(raw.encode()).hexdigest()


class AccessTokenManager(models.Manager["AccessToken"]):
    """Manager that creates tokens and returns the raw value only once."""

    def create_token(
        self, user: models.Model, name: str, expires_at: datetime | None = None
    ) -> tuple["AccessToken", str]:
        """Create a token for ``user`` and return it with its raw secret."""
        raw = TOKEN_PREFIX + secrets.token_urlsafe(32)
        token = self.create(
            user=user, name=name, key_hash=hash_token(raw), prefix=raw[:12], expires_at=expires_at
        )
        return token, raw


class AccessToken(models.Model):
    """Opt-in bearer token that authenticates MCP clients as a Django user."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="admin_mcp_tokens",
        verbose_name=_("user"),
    )
    name = models.CharField(_("name"), max_length=100)
    prefix = models.CharField(_("prefix"), max_length=12, editable=False)
    key_hash = models.CharField(_("key hash"), max_length=64, unique=True, editable=False)
    created_at = models.DateTimeField(_("created at"), auto_now_add=True)
    last_used_at = models.DateTimeField(_("last used at"), null=True, blank=True, editable=False)
    expires_at = models.DateTimeField(_("expires at"), null=True, blank=True)

    objects = AccessTokenManager()

    class Meta:
        verbose_name = _("MCP access token")
        verbose_name_plural = _("MCP access tokens")
        ordering = ("-created_at",)

    def __str__(self) -> str:
        return f"{self.name} ({self.prefix}…)"

    @property
    def is_expired(self) -> bool:
        """Whether the token is past its expiry date."""
        return self.expires_at is not None and self.expires_at <= timezone.now()
