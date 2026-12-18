import hashlib
import secrets
from datetime import datetime

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

TOKEN_PREFIX = "dam_"  # noqa: S105
REFRESH_TOKEN_PREFIX = "damr_"  # noqa: S105
CODE_PREFIX = "damc_"


def hash_token(raw: str) -> str:
    """Return the SHA-256 hex digest stored for a raw token."""
    return hashlib.sha256(raw.encode()).hexdigest()


class AccessTokenManager(models.Manager["AccessToken"]):
    """Manager that creates tokens and returns the raw value only once."""

    def create_token(
        self,
        user: models.Model,
        name: str,
        expires_at: datetime | None = None,
        client: "OAuthClient | None" = None,
    ) -> tuple["AccessToken", str]:
        """Create a token for ``user`` and return it with its raw secret."""
        raw = TOKEN_PREFIX + secrets.token_urlsafe(32)
        token = self.create(
            user=user,
            name=name,
            key_hash=hash_token(raw),
            prefix=raw[:12],
            expires_at=expires_at,
            client=client,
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
    client = models.ForeignKey(
        "OAuthClient",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        editable=False,
        related_name="access_tokens",
        verbose_name=_("OAuth client"),
    )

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


def generate_client_id() -> str:
    """Return a new random OAuth client identifier."""
    return secrets.token_urlsafe(24)


class OAuthClient(models.Model):
    """OAuth 2.1 public client, registered dynamically or by an administrator."""

    client_id = models.CharField(_("client ID"), max_length=64, unique=True, default=generate_client_id)
    client_name = models.CharField(_("client name"), max_length=200)
    redirect_uris = models.JSONField(_("redirect URIs"), default=list)
    created_at = models.DateTimeField(_("created at"), auto_now_add=True)

    class Meta:
        verbose_name = _("OAuth client")
        verbose_name_plural = _("OAuth clients")
        ordering = ("-created_at",)

    def __str__(self) -> str:
        return self.client_name or self.client_id


class AuthorizationCode(models.Model):
    """Short-lived OAuth authorization code bound to a PKCE challenge."""

    code_hash = models.CharField(max_length=64, unique=True)
    client = models.ForeignKey(OAuthClient, on_delete=models.CASCADE, related_name="codes")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    redirect_uri = models.TextField()
    code_challenge = models.CharField(max_length=128)
    scope = models.CharField(max_length=200, blank=True)
    resource = models.TextField(blank=True)
    expires_at = models.DateTimeField()

    class Meta:
        verbose_name = _("OAuth authorization code")
        verbose_name_plural = _("OAuth authorization codes")
        default_permissions = ()

    def __str__(self) -> str:
        return f"{self.client} / {self.user}"


class RefreshToken(models.Model):
    """OAuth refresh token, rotated on every use."""

    key_hash = models.CharField(max_length=64, unique=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    client = models.ForeignKey(OAuthClient, on_delete=models.CASCADE, related_name="refresh_tokens")
    access_token = models.ForeignKey(
        AccessToken, on_delete=models.SET_NULL, null=True, blank=True, related_name="refresh_tokens"
    )
    scope = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()

    class Meta:
        verbose_name = _("OAuth refresh token")
        verbose_name_plural = _("OAuth refresh tokens")
        default_permissions = ()

    def __str__(self) -> str:
        return f"{self.client} / {self.user}"
