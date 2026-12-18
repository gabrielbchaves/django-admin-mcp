from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
from datetime import timedelta
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from django.contrib import admin
from django.contrib.auth import get_backends
from django.contrib.auth.decorators import login_not_required
from django.contrib.auth.views import redirect_to_login
from django.db import transaction
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.template.response import TemplateResponse
from django.urls import get_script_prefix, reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.decorators.clickjacking import xframe_options_deny
from django.views.decorators.csrf import csrf_exempt

from .backends import AccessTokenBackend
from .conf import get_setting
from .models import (
    CODE_PREFIX,
    REFRESH_TOKEN_PREFIX,
    AccessToken,
    AuthorizationCode,
    OAuthClient,
    RefreshToken,
    hash_token,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from django.contrib.admin import AdminSite
    from django.contrib.auth.base_user import AbstractBaseUser
    from django.http import HttpResponseBase

LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
FORBIDDEN_SCHEMES = {"javascript", "data", "file", "vbscript", "about", "blob"}
VERIFIER_RE = re.compile(r"^[A-Za-z0-9\-._~]{43,128}$")
MAX_REGISTRATION_BYTES = 16 * 1024
MAX_REDIRECT_URIS = 10
GRANT_TYPES = ["authorization_code", "refresh_token"]


def oauth_enabled() -> bool:
    """OAuth is offered when ``AccessTokenBackend`` is an authentication backend."""
    return any(isinstance(backend, AccessTokenBackend) for backend in get_backends())


def base_url(request: HttpRequest) -> str:
    """Return the scheme, host and script prefix of the site."""
    return f"{request.scheme}://{request.get_host()}{get_script_prefix().rstrip('/')}"


def resource_url(request: HttpRequest, mcp_path: str) -> str:
    """Return the canonical URL of the MCP endpoint, which is also the OAuth issuer."""
    return f"{base_url(request)}/{mcp_path}"


def resource_metadata_url(request: HttpRequest, mcp_path: str) -> str:
    """Return the RFC 9728 protected resource metadata URL."""
    return f"{base_url(request)}/.well-known/oauth-protected-resource/{mcp_path}"


def s256(verifier: str) -> str:
    """Return the PKCE S256 challenge of a verifier."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def valid_redirect_uri(uri: Any) -> bool:
    """Accept HTTPS, loopback HTTP and private-use scheme redirect URIs without fragments."""
    if not isinstance(uri, str) or not uri or len(uri) > 2000:  # noqa: PLR2004
        return False

    parts = urlsplit(uri)
    if parts.fragment or not parts.scheme or parts.scheme.lower() in FORBIDDEN_SCHEMES:
        return False

    if parts.scheme == "https":
        return bool(parts.hostname)

    if parts.scheme == "http":
        return parts.hostname in LOOPBACK_HOSTS

    return "." in parts.scheme or bool(parts.path)


def redirect_uri_allowed(client: OAuthClient, uri: str) -> bool:
    """Match a redirect URI exactly, ignoring the port of loopback URIs (RFC 8252)."""
    if uri in client.redirect_uris:
        return True

    parts = urlsplit(uri)
    if parts.scheme != "http" or parts.hostname not in LOOPBACK_HOSTS:
        return False

    for registered in client.redirect_uris:
        other = urlsplit(registered)
        if (other.scheme, other.hostname, other.path, other.query) == (
            parts.scheme,
            parts.hostname,
            parts.path,
            parts.query,
        ):
            return True

    return False


def add_query(uri: str, params: dict[str, str]) -> str:
    """Append query parameters to a URI."""
    parts = urlsplit(uri)
    query = parse_qsl(parts.query, keep_blank_values=True) + list(params.items())
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def client_redirect(uri: str, params: dict[str, str]) -> HttpResponseRedirect:
    """Redirect to a registered client URI, which may use a private-use scheme."""
    target = add_query(uri, params)
    scheme = urlsplit(target).scheme
    response_class = type("ClientRedirect", (HttpResponseRedirect,), {"allowed_schemes": [scheme]})
    return response_class(target)  # type: ignore[no-any-return]


def oauth_error(error: str, description: str, status: int = 400) -> JsonResponse:
    """Return an RFC 6749 error response."""
    response = JsonResponse({"error": error, "error_description": description}, status=status)
    response["Cache-Control"] = "no-store"
    return response


def issue_tokens(user: AbstractBaseUser, client: OAuthClient, scope: str) -> dict[str, Any]:
    """Create an access token and a refresh token for ``user``."""
    now = timezone.now()
    ttl = int(get_setting("OAUTH_ACCESS_TOKEN_TTL"))
    access, raw_access = AccessToken.objects.create_token(
        user, f"OAuth: {client.client_name}"[:100], now + timedelta(seconds=ttl), client=client
    )
    raw_refresh = REFRESH_TOKEN_PREFIX + secrets.token_urlsafe(32)
    RefreshToken.objects.create(
        key_hash=hash_token(raw_refresh),
        user=user,
        client=client,
        access_token=access,
        scope=scope,
        expires_at=now + timedelta(seconds=int(get_setting("OAUTH_REFRESH_TOKEN_TTL"))),
    )
    result = {
        "access_token": raw_access,
        "token_type": "Bearer",
        "expires_in": ttl,
        "refresh_token": raw_refresh,
    }
    if scope:
        result["scope"] = scope

    return result


class OAuthView(View):
    """Base view carrying the admin site and the MCP endpoint path."""

    admin_site: AdminSite = admin.site
    mcp_path: str = "admin/mcp"

    @classmethod
    def as_view(cls, **initkwargs: Any) -> Callable[..., HttpResponseBase]:
        """Return the view, exempt from ``LoginRequiredMiddleware`` since it handles authentication itself."""
        return login_not_required(super().as_view(**initkwargs))

    def endpoint(self, request: HttpRequest, name: str) -> str:
        """Return the absolute URL of an OAuth endpoint."""
        return f"{resource_url(request, self.mcp_path)}/oauth/{name}"


def _json(data: dict[str, Any]) -> JsonResponse:
    response = JsonResponse(data)
    response["Access-Control-Allow-Origin"] = "*"
    return response


class ProtectedResourceMetadataView(OAuthView):
    """RFC 9728 protected resource metadata."""

    def get(self, request: HttpRequest) -> HttpResponse:
        """Describe the MCP endpoint as an OAuth protected resource."""
        if not oauth_enabled():
            return HttpResponse(status=404)

        return _json(
            {
                "resource": resource_url(request, self.mcp_path),
                "authorization_servers": [resource_url(request, self.mcp_path)],
                "bearer_methods_supported": ["header"],
                "resource_name": str(get_setting("SERVER_NAME")),
            }
        )


class AuthorizationServerMetadataView(OAuthView):
    """RFC 8414 authorization server metadata."""

    def get(self, request: HttpRequest) -> HttpResponse:
        """Describe the OAuth endpoints."""
        if not oauth_enabled():
            return HttpResponse(status=404)

        data: dict[str, Any] = {
            "issuer": resource_url(request, self.mcp_path),
            "authorization_endpoint": self.endpoint(request, "authorize"),
            "token_endpoint": self.endpoint(request, "token"),
            "revocation_endpoint": self.endpoint(request, "revoke"),
            "response_types_supported": ["code"],
            "grant_types_supported": GRANT_TYPES,
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none"],
            "revocation_endpoint_auth_methods_supported": ["none"],
            "authorization_response_iss_parameter_supported": True,
        }
        if get_setting("OAUTH_DYNAMIC_REGISTRATION"):
            data["registration_endpoint"] = self.endpoint(request, "register")

        return _json(data)


@method_decorator(csrf_exempt, name="dispatch")
class RegistrationView(OAuthView):
    """RFC 7591 dynamic client registration for public clients."""

    def post(self, request: HttpRequest) -> HttpResponse:  # noqa: PLR0911
        """Register a client."""
        if not oauth_enabled() or not get_setting("OAUTH_DYNAMIC_REGISTRATION"):
            return HttpResponse(status=404)

        if len(request.body) > MAX_REGISTRATION_BYTES:
            return oauth_error("invalid_client_metadata", "Registration request too large.")

        try:
            metadata = json.loads(request.body)
        except ValueError:
            return oauth_error("invalid_client_metadata", "Body must be JSON.")

        if not isinstance(metadata, dict):
            return oauth_error("invalid_client_metadata", "Body must be a JSON object.")

        redirect_uris = metadata.get("redirect_uris")
        if (
            not isinstance(redirect_uris, list)
            or not redirect_uris
            or len(redirect_uris) > MAX_REDIRECT_URIS
            or not all(valid_redirect_uri(uri) for uri in redirect_uris)
        ):
            return oauth_error(
                "invalid_redirect_uri", "Provide HTTPS, loopback or private-use redirect URIs."
            )

        grant_types = metadata.get("grant_types", ["authorization_code"])
        if not isinstance(grant_types, list) or not set(grant_types) <= set(GRANT_TYPES):
            return oauth_error("invalid_client_metadata", "Unsupported grant types.")

        client_name = str(metadata.get("client_name") or "MCP client")[:200]
        client = OAuthClient.objects.create(client_name=client_name, redirect_uris=redirect_uris)
        response = JsonResponse(
            {
                "client_id": client.client_id,
                "client_id_issued_at": int(client.created_at.timestamp()),
                "client_name": client.client_name,
                "redirect_uris": client.redirect_uris,
                "grant_types": GRANT_TYPES,
                "response_types": ["code"],
                "token_endpoint_auth_method": "none",
            },
            status=201,
        )
        response["Cache-Control"] = "no-store"
        return response


@method_decorator([never_cache, xframe_options_deny], name="dispatch")
class AuthorizeView(OAuthView):
    """Authorization endpoint: logs in through the admin login and asks for consent."""

    http_method_names = ("get", "post")

    def _page(
        self, request: HttpRequest, template: str, context: dict[str, Any], status: int = 200
    ) -> HttpResponse:
        return TemplateResponse(
            request,
            f"django_mcp_admin/{template}",
            {**self.admin_site.each_context(request), **context},
            status=status,
        )

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:  # noqa: PLR0911
        """Validate the request, then authenticate, then ask for consent."""
        if not oauth_enabled():
            return HttpResponse(status=404)

        params = request.GET
        client = OAuthClient.objects.filter(client_id=params.get("client_id", "")).first()
        redirect_uri = params.get("redirect_uri", "")
        if client is None or not redirect_uri_allowed(client, redirect_uri):
            return self._page(
                request, "authorize_error.html", {"error": "Unknown client or redirect URI."}, status=400
            )

        state = params.get("state")
        base = {"state": state} if state is not None else {}
        issuer = resource_url(request, self.mcp_path)
        if params.get("response_type") != "code":
            return client_redirect(
                redirect_uri, {**base, "error": "unsupported_response_type", "iss": issuer}
            )

        if params.get("code_challenge_method") != "S256" or not params.get("code_challenge"):
            return client_redirect(
                redirect_uri,
                {
                    **base,
                    "error": "invalid_request",
                    "error_description": "PKCE S256 is required.",
                    "iss": issuer,
                },
            )

        resource = params.get("resource", "")
        if resource and resource.rstrip("/") != issuer:
            return client_redirect(redirect_uri, {**base, "error": "invalid_target", "iss": issuer})

        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path(), reverse(f"{self.admin_site.name}:login"))

        if not self.admin_site.has_permission(request):
            return self._page(
                request, "authorize_error.html", {"error": "Admin access required."}, status=403
            )

        if request.method == "POST":
            if "allow" not in request.POST:
                return client_redirect(redirect_uri, {**base, "error": "access_denied", "iss": issuer})

            raw_code = CODE_PREFIX + secrets.token_urlsafe(32)
            AuthorizationCode.objects.create(
                code_hash=hash_token(raw_code),
                client=client,
                user=request.user,
                redirect_uri=redirect_uri,
                code_challenge=params["code_challenge"],
                scope=params.get("scope", "")[:200],
                resource=resource,
                expires_at=timezone.now() + timedelta(seconds=int(get_setting("OAUTH_CODE_TTL"))),
            )
            return client_redirect(redirect_uri, {**base, "code": raw_code, "iss": issuer})

        return self._page(
            request,
            "authorize.html",
            {
                "title": "Authorize MCP client",
                "client": client,
                "redirect_host": urlsplit(redirect_uri).netloc or redirect_uri,
                "resource": issuer,
            },
        )


@method_decorator(csrf_exempt, name="dispatch")
class TokenView(OAuthView):
    """Token endpoint for the authorization code (PKCE) and refresh token grants."""

    http_method_names = ("post",)

    def post(self, request: HttpRequest) -> HttpResponse:
        """Exchange a code or a refresh token for tokens."""
        if not oauth_enabled():
            return HttpResponse(status=404)

        client = OAuthClient.objects.filter(client_id=request.POST.get("client_id", "")).first()
        if client is None:
            return oauth_error("invalid_client", "Unknown client.", status=401)

        grant_type = request.POST.get("grant_type")
        if grant_type == "authorization_code":
            response = self._authorization_code(request, client)
        elif grant_type == "refresh_token":
            response = self._refresh_token(request, client)
        else:
            response = oauth_error("unsupported_grant_type", "Unsupported grant type.")

        response["Cache-Control"] = "no-store"
        response["Pragma"] = "no-cache"
        return response

    def _user_allowed(self, user: Any) -> bool:
        return bool(getattr(user, "is_active", False) and getattr(user, "is_staff", False))

    def _authorization_code(self, request: HttpRequest, client: OAuthClient) -> JsonResponse:
        code = (
            AuthorizationCode.objects.select_related("user")
            .filter(code_hash=hash_token(request.POST.get("code", "")), client=client)
            .first()
        )
        if code is None or AuthorizationCode.objects.filter(pk=code.pk).delete()[0] == 0:
            return oauth_error("invalid_grant", "Invalid authorization code.")

        verifier = request.POST.get("code_verifier", "")
        resource = request.POST.get("resource", "")
        if (
            code.expires_at <= timezone.now()
            or code.redirect_uri != request.POST.get("redirect_uri")
            or not VERIFIER_RE.match(verifier)
            or not constant_time_compare(s256(verifier), code.code_challenge)
            or (resource and resource.rstrip("/") != resource_url(request, self.mcp_path))
            or not self._user_allowed(code.user)
        ):
            return oauth_error("invalid_grant", "Invalid authorization code.")

        return JsonResponse(issue_tokens(code.user, client, code.scope))

    def _refresh_token(self, request: HttpRequest, client: OAuthClient) -> JsonResponse:
        with transaction.atomic():
            refresh = (
                RefreshToken.objects.select_for_update()
                .select_related("user")
                .filter(key_hash=hash_token(request.POST.get("refresh_token", "")), client=client)
                .first()
            )
            if refresh is None:
                return oauth_error("invalid_grant", "Invalid refresh token.")

            user, scope, expired = refresh.user, refresh.scope, refresh.expires_at <= timezone.now()
            if getattr(refresh, "access_token_id", None) is not None:
                AccessToken.objects.filter(pk=getattr(refresh, "access_token_id", None)).delete()

            refresh.delete()
            if expired or not self._user_allowed(user):
                return oauth_error("invalid_grant", "Invalid refresh token.")

            return JsonResponse(issue_tokens(user, client, scope))


@method_decorator(csrf_exempt, name="dispatch")
class RevocationView(OAuthView):
    """RFC 7009 token revocation."""

    http_method_names = ("post",)

    def post(self, request: HttpRequest) -> HttpResponse:
        """Revoke an access or refresh token."""
        if not oauth_enabled():
            return HttpResponse(status=404)

        client = OAuthClient.objects.filter(client_id=request.POST.get("client_id", "")).first()
        if client is None:
            return oauth_error("invalid_client", "Unknown client.", status=401)

        key_hash = hash_token(request.POST.get("token", ""))
        refresh = RefreshToken.objects.filter(key_hash=key_hash, client=client).first()
        if refresh is not None:
            if getattr(refresh, "access_token_id", None) is not None:
                AccessToken.objects.filter(pk=getattr(refresh, "access_token_id", None)).delete()

            refresh.delete()

        AccessToken.objects.filter(key_hash=key_hash, client=client).delete()
        return HttpResponse(status=200)
