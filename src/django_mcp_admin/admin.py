from django.contrib import admin
from django.http import HttpRequest

from .models import AccessToken, OAuthClient


@admin.register(AccessToken)
class AccessTokenAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    """Lists and revokes MCP access tokens; tokens are created with ``create_mcp_token`` or OAuth."""

    list_display = ("name", "user", "client", "prefix", "created_at", "last_used_at", "expires_at")
    list_filter = ("created_at", "expires_at")
    search_fields = ("name", "prefix", "user__username")
    readonly_fields = ("user", "client", "prefix", "created_at", "last_used_at")
    fields = ("name", "user", "client", "prefix", "created_at", "last_used_at", "expires_at")

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Tokens can only be created from the management command or OAuth."""
        return False


@admin.register(OAuthClient)
class OAuthClientAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    """OAuth clients, registered dynamically or by hand."""

    list_display = ("client_name", "client_id", "created_at")
    search_fields = ("client_name", "client_id")
    readonly_fields = ("created_at",)
