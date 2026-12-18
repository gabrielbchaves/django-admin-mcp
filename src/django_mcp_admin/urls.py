from django.contrib import admin
from django.contrib.admin import AdminSite
from django.urls import URLPattern, path

from . import oauth
from .views import AdminMCPView

app_name = "django_mcp_admin"

urlpatterns = [
    path("", AdminMCPView.as_view(), name="mcp"),
]


def mcp_urls(prefix: str = "admin/mcp", admin_site: AdminSite = admin.site) -> list[URLPattern]:
    """Return the MCP endpoint, its OAuth endpoints and the root ``.well-known`` documents.

    Add them to the root URLconf before the admin URLs.
    """
    prefix = prefix.strip("/")
    kwargs = {"admin_site": admin_site, "mcp_path": prefix}
    resource = oauth.ProtectedResourceMetadataView.as_view(**kwargs)
    server = oauth.AuthorizationServerMetadataView.as_view(**kwargs)
    return [
        path(prefix, AdminMCPView.as_view(**kwargs), name=f"{admin_site.name}_mcp"),
        path(f"{prefix}/oauth/register", oauth.RegistrationView.as_view(**kwargs)),
        path(f"{prefix}/oauth/authorize", oauth.AuthorizeView.as_view(**kwargs)),
        path(f"{prefix}/oauth/token", oauth.TokenView.as_view(**kwargs)),
        path(f"{prefix}/oauth/revoke", oauth.RevocationView.as_view(**kwargs)),
        path(f".well-known/oauth-protected-resource/{prefix}", resource),
        path(f"{prefix}/.well-known/oauth-protected-resource", resource),
        path(f".well-known/oauth-authorization-server/{prefix}", server),
        path(f"{prefix}/.well-known/oauth-authorization-server", server),
        path(f".well-known/openid-configuration/{prefix}", server),
        path(f"{prefix}/.well-known/openid-configuration", server),
    ]
