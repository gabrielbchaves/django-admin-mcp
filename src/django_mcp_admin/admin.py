from typing import Any

from django.contrib import admin, messages
from django.db.models import QuerySet
from django.http import HttpRequest
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext

from .models import AccessToken, OAuthClient


@admin.register(AccessToken)
class AccessTokenAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    """Lists and revokes MCP access tokens; tokens are created with ``create_mcp_token`` or OAuth.

    Deleting a token issued through OAuth also deletes its refresh token.
    """

    list_display = (
        "name",
        "user",
        "client",
        "resource",
        "prefix",
        "created_at",
        "last_used_at",
        "expires_at",
    )
    list_filter = ("created_at", "expires_at")
    search_fields = ("name", "prefix", "user__username")
    readonly_fields = ("user", "client", "resource", "prefix", "created_at", "last_used_at")
    fields = ("name", "user", "client", "resource", "prefix", "created_at", "last_used_at", "expires_at")
    actions = ("revoke_user_tokens",)

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Tokens can only be created from the management command or OAuth."""
        return False

    def get_readonly_fields(self, request: HttpRequest, obj: AccessToken | None = None) -> Any:
        """Keep the expiry of OAuth-issued tokens fixed: their lifetime belongs to the OAuth server."""
        readonly = tuple(super().get_readonly_fields(request, obj))
        if obj is not None and obj.client_id is not None:  # type: ignore[attr-defined]
            return (*readonly, "expires_at")

        return readonly

    @admin.action(
        description=_("Revoke every MCP token of the selected tokens' users"), permissions=["delete"]
    )
    def revoke_user_tokens(self, request: HttpRequest, queryset: QuerySet[AccessToken]) -> None:
        """Delete all access and refresh tokens of the users owning the selected tokens."""
        users = list(queryset.values_list("user", flat=True).distinct())
        count = AccessToken.objects.revoke(user__in=users)
        self.message_user(
            request,
            ngettext("%(count)d access token revoked.", "%(count)d access tokens revoked.", count)
            % {"count": count},
            messages.SUCCESS,
        )


@admin.register(OAuthClient)
class OAuthClientAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    """OAuth clients, registered dynamically or by hand."""

    list_display = ("client_name", "client_id", "dynamically_registered", "created_at")
    list_filter = ("dynamically_registered", "created_at")
    search_fields = ("client_name", "client_id")
    readonly_fields = ("created_at",)
    actions = ("revoke_client_tokens",)

    @admin.action(description=_("Revoke every MCP token of the selected clients"), permissions=["delete"])
    def revoke_client_tokens(self, request: HttpRequest, queryset: QuerySet[OAuthClient]) -> None:
        """Delete all access and refresh tokens issued to the selected clients."""
        count = AccessToken.objects.revoke(client__in=list(queryset))
        self.message_user(
            request,
            ngettext("%(count)d access token revoked.", "%(count)d access tokens revoked.", count)
            % {"count": count},
            messages.SUCCESS,
        )
