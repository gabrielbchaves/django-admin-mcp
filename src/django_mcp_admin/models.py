import hashlib
import secrets
from datetime import datetime
from typing import Any

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

TOKEN_PREFIX = "dam_"  # noqa: S105
REFRESH_TOKEN_PREFIX = "damr_"  # noqa: S105
CODE_PREFIX = "damc_"
DEFAULT_RESOURCE = "admin/mcp"
FAMILY_LENGTH = 32


def hash_token(raw: str) -> str:
    """Return the SHA-256 hex digest stored for a raw token."""
    return hashlib.sha256(raw.encode()).hexdigest()


def generate_family() -> str:
    """Return a new identifier shared by the tokens issued from one authorization."""
    return secrets.token_hex(16)


def token_family(raw: str, prefix: str) -> str:
    """Return the family identifier embedded in a raw code or refresh token, if any."""
    if not raw.startswith(prefix):
        return ""

    family, separator, _secret = raw.removeprefix(prefix).partition(".")
    if not separator or len(family) != FAMILY_LENGTH or not set(family) <= set("0123456789abcdef"):
        return ""

    return family


class AccessTokenManager(models.Manager["AccessToken"]):
    """Manager that creates tokens and returns the raw value only once."""

    def create_token(
        self,
        user: models.Model,
        name: str,
        expires_at: datetime | None = None,
        client: "OAuthClient | None" = None,
        resource: str = "",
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
            resource=resource,
        )
        return token, raw

    def revoke(self, **filters: Any) -> int:
        """Delete the access tokens, refresh tokens and authorization codes matching ``filters``."""
        count = self.filter(**filters).count()
        self.filter(**filters).delete()
        RefreshToken.objects.filter(**filters).delete()
        AuthorizationCode.objects.filter(**filters).delete()
        return count


class AccessToken(models.Model):
    """Opt-in bearer token that authenticates MCP clients as a Django user."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="mcp_admin_tokens",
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
    resource = models.CharField(
        _("resource"),
        max_length=255,
        blank=True,
        editable=False,
        help_text=_("Path of the MCP endpoint the token is valid for. Empty means every endpoint."),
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

    def allows_resource(self, resource: str | None) -> bool:
        """Whether the token may be used on the MCP endpoint mounted at ``resource``."""
        return not self.resource or resource is None or self.resource == resource


def generate_client_id() -> str:
    """Return a new random OAuth client identifier."""
    return secrets.token_urlsafe(24)


class OAuthClient(models.Model):
    """OAuth 2.1 public client, registered dynamically or by an administrator."""

    client_id = models.CharField(_("client ID"), max_length=64, unique=True, default=generate_client_id)
    client_name = models.CharField(_("client name"), max_length=200)
    redirect_uris = models.JSONField(_("redirect URIs"), default=list)
    dynamically_registered = models.BooleanField(
        _("dynamically registered"),
        default=False,
        help_text=_(
            "The client registered itself. It is shown as unverified on the consent page; "
            "uncheck once you trust it."
        ),
    )
    created_at = models.DateTimeField(_("created at"), auto_now_add=True)

    class Meta:
        verbose_name = _("OAuth client")
        verbose_name_plural = _("OAuth clients")
        ordering = ("-created_at",)

    def __str__(self) -> str:
        return self.client_name or self.client_id

    def clean(self) -> None:
        """Require a non-empty list of acceptable redirect URIs."""
        from .oauth import valid_redirect_uri  # noqa: PLC0415

        uris = self.redirect_uris
        if not isinstance(uris, list) or not uris:
            raise ValidationError({"redirect_uris": _("Enter a JSON list with at least one redirect URI.")})

        invalid = [str(uri) for uri in uris if not valid_redirect_uri(uri, strict=False)]
        if invalid:
            raise ValidationError(
                {
                    "redirect_uris": _(
                        "Invalid redirect URIs: %(uris)s. Use HTTPS, loopback HTTP or "
                        "private-use scheme URIs without credentials or fragments."
                    )
                    % {"uris": ", ".join(invalid)}
                }
            )


class AuthorizationCode(models.Model):
    """Short-lived OAuth authorization code bound to a PKCE challenge."""

    code_hash = models.CharField(max_length=64, unique=True)
    client = models.ForeignKey(OAuthClient, on_delete=models.CASCADE, related_name="codes")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    redirect_uri = models.TextField()
    code_challenge = models.CharField(max_length=128)
    scope = models.CharField(max_length=200, blank=True)
    resource = models.TextField(blank=True)
    family = models.CharField(max_length=32, default=generate_family)
    expires_at = models.DateTimeField()

    class Meta:
        verbose_name = _("OAuth authorization code")
        verbose_name_plural = _("OAuth authorization codes")
        default_permissions = ()

    def __str__(self) -> str:
        return f"{self.client} / {self.user}"


class RefreshTokenManager(models.Manager["RefreshToken"]):
    """Manager that revokes every token issued from one authorization."""

    def revoke_family(self, family: str, client: OAuthClient) -> int:
        """Delete the refresh tokens of ``family`` and the access tokens issued with them."""
        if not family:
            return 0

        tokens = self.filter(family=family, client=client)
        count = tokens.count()
        AccessToken.objects.filter(refresh_tokens__in=tokens).delete()
        tokens.delete()
        return count


class RefreshToken(models.Model):
    """OAuth refresh token, rotated on every use."""

    key_hash = models.CharField(max_length=64, unique=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    client = models.ForeignKey(OAuthClient, on_delete=models.CASCADE, related_name="refresh_tokens")
    access_token = models.ForeignKey(
        AccessToken, on_delete=models.CASCADE, null=True, blank=True, related_name="refresh_tokens"
    )
    scope = models.CharField(max_length=200, blank=True)
    resource = models.CharField(max_length=255, blank=True)
    family = models.CharField(max_length=32, blank=True, db_index=True)
    grant_expires_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()

    objects = RefreshTokenManager()

    class Meta:
        verbose_name = _("OAuth refresh token")
        verbose_name_plural = _("OAuth refresh tokens")
        default_permissions = ()

    def __str__(self) -> str:
        return f"{self.client} / {self.user}"
