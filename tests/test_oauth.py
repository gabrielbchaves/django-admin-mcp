import base64
import hashlib
import json
from datetime import timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from django.contrib.auth.models import User
from django.test import Client
from django.utils import timezone

from django_mcp_admin.models import AccessToken, AuthorizationCode, OAuthClient, RefreshToken
from django_mcp_admin.oauth import add_query, redirect_uri_allowed, valid_redirect_uri

from .conftest import make_staff, post_mcp

pytestmark = pytest.mark.django_db

BASE = "http://testserver"
REDIRECT = "http://127.0.0.1:33418/callback"
VERIFIER = "fictitious-verifier-" + "a" * 40


def challenge(verifier: str = VERIFIER) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def register(client: Client, **extra: Any) -> Any:
    body = {"client_name": "Fictitious Agent", "redirect_uris": [REDIRECT], **extra}
    return client.post("/admin/mcp/oauth/register", data=json.dumps(body), content_type="application/json")


def authorize_params(client_id: str, **extra: str) -> dict[str, str]:
    return {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": REDIRECT,
        "code_challenge": challenge(),
        "code_challenge_method": "S256",
        "state": "xyz",
        "resource": f"{BASE}/admin/mcp",
        **extra,
    }


def obtain_code(client: Client, client_id: str) -> str:
    response = client.post(
        f"/admin/mcp/oauth/authorize?{_qs(authorize_params(client_id))}", {"allow": "Allow"}
    )
    assert response.status_code == 302, response.content
    query = parse_qs(urlsplit(response["Location"]).query)
    assert query["state"] == ["xyz"]
    assert query["iss"] == [f"{BASE}/admin/mcp"]
    return query["code"][0]


def _qs(params: dict[str, str]) -> str:
    return add_query("", params).lstrip("?")


def exchange(client: Client, client_id: str, code: str, **extra: str) -> Any:
    data = {
        "grant_type": "authorization_code",
        "client_id": client_id,
        "code": code,
        "redirect_uri": REDIRECT,
        "code_verifier": VERIFIER,
        **extra,
    }
    return Client().post("/admin/mcp/oauth/token", data)


@pytest.fixture
def oauth_client(client: Client) -> str:
    return register(client).json()["client_id"]


def test_unauthenticated_mcp_request_points_to_metadata(client: Client) -> None:
    response = post_mcp(client, "tools/list")
    assert response.status_code == 401
    assert response["WWW-Authenticate"] == (
        f'Bearer resource_metadata="{BASE}/.well-known/oauth-protected-resource/admin/mcp"'
    )
    bad = post_mcp(client, "tools/list", headers={"Authorization": "Bearer dam_nope"})
    assert 'error="invalid_token"' in bad["WWW-Authenticate"]


def test_no_challenge_without_token_backend(client: Client, settings) -> None:
    settings.AUTHENTICATION_BACKENDS = ["django.contrib.auth.backends.ModelBackend"]
    assert "WWW-Authenticate" not in post_mcp(client, "tools/list")
    assert client.get("/.well-known/oauth-protected-resource/admin/mcp").status_code == 404
    assert client.get("/.well-known/oauth-authorization-server/admin/mcp").status_code == 404
    assert register(client).status_code == 404
    assert client.get("/admin/mcp/oauth/authorize").status_code == 404
    assert client.post("/admin/mcp/oauth/token").status_code == 404
    assert client.post("/admin/mcp/oauth/revoke").status_code == 404


def test_metadata_documents(client: Client) -> None:
    resource = client.get("/.well-known/oauth-protected-resource/admin/mcp").json()
    assert resource == {
        "resource": f"{BASE}/admin/mcp",
        "authorization_servers": [f"{BASE}/admin/mcp"],
        "bearer_methods_supported": ["header"],
        "resource_name": "django-mcp-admin",
    }
    assert client.get("/admin/mcp/.well-known/oauth-protected-resource").json() == resource
    server = client.get("/.well-known/oauth-authorization-server/admin/mcp").json()
    assert server["issuer"] == f"{BASE}/admin/mcp"
    assert server["authorization_endpoint"] == f"{BASE}/admin/mcp/oauth/authorize"
    assert server["token_endpoint"] == f"{BASE}/admin/mcp/oauth/token"
    assert server["registration_endpoint"] == f"{BASE}/admin/mcp/oauth/register"
    assert server["code_challenge_methods_supported"] == ["S256"]
    for path in (
        "/admin/mcp/.well-known/oauth-authorization-server",
        "/.well-known/openid-configuration/admin/mcp",
        "/admin/mcp/.well-known/openid-configuration",
    ):
        assert client.get(path).json() == server


def test_registration_can_be_disabled(client: Client, settings) -> None:
    settings.DJANGO_MCP_ADMIN = {"OAUTH_DYNAMIC_REGISTRATION": False}
    assert register(client).status_code == 404
    assert (
        "registration_endpoint" not in client.get("/.well-known/oauth-authorization-server/admin/mcp").json()
    )


def test_registration(client: Client) -> None:
    response = register(client)
    assert response.status_code == 201
    data = response.json()
    assert data["token_endpoint_auth_method"] == "none"  # noqa: S105
    assert OAuthClient.objects.get(client_id=data["client_id"]).redirect_uris == [REDIRECT]


@pytest.mark.parametrize(
    "body",
    [
        {"redirect_uris": ["http://evil.example/cb"]},
        {"redirect_uris": ["javascript:alert(1)"]},
        {"redirect_uris": ["https://ok.example/cb#frag"]},
        {"redirect_uris": []},
        {"redirect_uris": [REDIRECT], "grant_types": ["password"]},
    ],
)
def test_registration_rejects_bad_metadata(client: Client, body: dict[str, Any]) -> None:
    response = client.post(
        "/admin/mcp/oauth/register", data=json.dumps(body), content_type="application/json"
    )
    assert response.status_code == 400


def test_registration_rejects_bad_bodies(client: Client) -> None:
    for body in ("not json", "[]", "x" * 20000):
        response = client.post("/admin/mcp/oauth/register", data=body, content_type="application/json")
        assert response.status_code == 400


def test_redirect_uri_rules() -> None:
    assert valid_redirect_uri("https://claude.example/callback")
    assert valid_redirect_uri("com.example.app:/callback")
    assert not valid_redirect_uri("http://example.com/callback")
    assert not valid_redirect_uri(42)
    client = OAuthClient(redirect_uris=["http://localhost:1234/cb"])
    assert redirect_uri_allowed(client, "http://localhost:9999/cb")
    assert not redirect_uri_allowed(client, "http://localhost:9999/other")
    assert not redirect_uri_allowed(client, "https://localhost/cb")


def test_authorize_redirects_to_admin_login(client: Client, oauth_client: str) -> None:
    response = client.get(f"/admin/mcp/oauth/authorize?{_qs(authorize_params(oauth_client))}")
    assert response.status_code == 302
    assert response["Location"].startswith("/admin/login/?next=/admin/mcp/oauth/authorize")


def test_authorize_rejects_unknown_client_or_redirect(super_client: Client, oauth_client: str) -> None:
    for params in (
        authorize_params("unknown"),
        authorize_params(oauth_client, redirect_uri="http://127.0.0.1:1/other"),
    ):
        response = super_client.get(f"/admin/mcp/oauth/authorize?{_qs(params)}")
        assert response.status_code == 400


@pytest.mark.parametrize(
    ("extra", "error"),
    [
        ({"response_type": "token"}, "unsupported_response_type"),
        ({"code_challenge_method": "plain"}, "invalid_request"),
        ({"resource": "https://other.example/mcp"}, "invalid_target"),
    ],
)
def test_authorize_errors_redirect_to_client(super_client: Client, oauth_client: str, extra, error) -> None:
    response = super_client.get(f"/admin/mcp/oauth/authorize?{_qs(authorize_params(oauth_client, **extra))}")
    assert response.status_code == 302
    assert parse_qs(urlsplit(response["Location"]).query)["error"] == [error]


def test_authorize_requires_staff(client: Client, oauth_client: str) -> None:
    client.force_login(User.objects.create_user("plain"))
    response = client.get(f"/admin/mcp/oauth/authorize?{_qs(authorize_params(oauth_client))}")
    assert response.status_code == 403


def test_consent_page_and_denial(super_client: Client, oauth_client: str) -> None:
    url = f"/admin/mcp/oauth/authorize?{_qs(authorize_params(oauth_client))}"
    page = super_client.get(url)
    assert page.status_code == 200
    assert b"Fictitious Agent" in page.content
    assert page["X-Frame-Options"] == "DENY"
    denied = super_client.post(url, {"deny": "Deny"})
    assert parse_qs(urlsplit(denied["Location"]).query)["error"] == ["access_denied"]
    assert not AuthorizationCode.objects.exists()


def test_consent_post_requires_csrf(superuser: User, oauth_client: str) -> None:
    client = Client(enforce_csrf_checks=True)
    client.force_login(superuser)
    response = client.post(
        f"/admin/mcp/oauth/authorize?{_qs(authorize_params(oauth_client))}", {"allow": "Allow"}
    )
    assert response.status_code == 403
    assert not AuthorizationCode.objects.exists()


def test_full_flow_with_refresh_and_revoke(super_client: Client, oauth_client: str) -> None:
    code = obtain_code(super_client, oauth_client)
    response = exchange(super_client, oauth_client, code, resource=f"{BASE}/admin/mcp")
    assert response.status_code == 200, response.content
    assert response["Cache-Control"] == "no-store"
    tokens = response.json()
    assert tokens["token_type"] == "Bearer"  # noqa: S105
    assert tokens["expires_in"] == 3600
    assert exchange(super_client, oauth_client, code).json()["error"] == "invalid_grant"

    api = Client(enforce_csrf_checks=True)
    listed = post_mcp(api, "tools/list", headers={"Authorization": f"Bearer {tokens['access_token']}"})
    assert listed.status_code == 200
    assert AccessToken.objects.get().client is not None

    refreshed = (
        Client()
        .post(
            "/admin/mcp/oauth/token",
            {
                "grant_type": "refresh_token",
                "client_id": oauth_client,
                "refresh_token": tokens["refresh_token"],
            },
        )
        .json()
    )
    assert refreshed["access_token"] != tokens["access_token"]
    old = post_mcp(api, "tools/list", headers={"Authorization": f"Bearer {tokens['access_token']}"})
    assert old.status_code == 401
    reused = Client().post(
        "/admin/mcp/oauth/token",
        {"grant_type": "refresh_token", "client_id": oauth_client, "refresh_token": tokens["refresh_token"]},
    )
    assert reused.json()["error"] == "invalid_grant"

    revoked = Client().post(
        "/admin/mcp/oauth/revoke", {"client_id": oauth_client, "token": refreshed["refresh_token"]}
    )
    assert revoked.status_code == 200
    assert not RefreshToken.objects.exists()
    assert not AccessToken.objects.exists()


def test_revoke_access_token_and_unknown_client(super_client: Client, oauth_client: str) -> None:
    tokens = exchange(super_client, oauth_client, obtain_code(super_client, oauth_client)).json()
    Client().post("/admin/mcp/oauth/revoke", {"client_id": oauth_client, "token": tokens["access_token"]})
    assert not AccessToken.objects.exists()
    assert Client().post("/admin/mcp/oauth/revoke", {"client_id": "nope", "token": "x"}).status_code == 401


@pytest.mark.parametrize(
    "override",
    [
        {"code_verifier": "wrong-verifier-" + "b" * 40},
        {"code_verifier": "short"},
        {"redirect_uri": "http://127.0.0.1:33418/other"},
        {"resource": "https://other.example/mcp"},
        {"code": "damc_unknown"},
    ],
)
def test_code_exchange_failures(super_client: Client, oauth_client: str, override: dict[str, str]) -> None:
    code = obtain_code(super_client, oauth_client)
    response = exchange(super_client, oauth_client, override.pop("code", code), **override)
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"
    assert not AccessToken.objects.exists()


def test_expired_code_and_inactive_user(super_client: Client, oauth_client: str, superuser: User) -> None:
    code = obtain_code(super_client, oauth_client)
    AuthorizationCode.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    assert exchange(super_client, oauth_client, code).status_code == 400
    code = obtain_code(super_client, oauth_client)
    User.objects.filter(pk=superuser.pk).update(is_active=False)
    assert exchange(super_client, oauth_client, code).status_code == 400


def test_token_endpoint_errors(oauth_client: str) -> None:
    client = Client()
    assert client.post("/admin/mcp/oauth/token", {"client_id": "nope"}).status_code == 401
    response = client.post("/admin/mcp/oauth/token", {"client_id": oauth_client, "grant_type": "password"})
    assert response.json()["error"] == "unsupported_grant_type"
    response = client.post(
        "/admin/mcp/oauth/token",
        {"client_id": oauth_client, "grant_type": "refresh_token", "refresh_token": "x"},
    )
    assert response.json()["error"] == "invalid_grant"


def test_expired_refresh_token(super_client: Client, oauth_client: str) -> None:
    tokens = exchange(super_client, oauth_client, obtain_code(super_client, oauth_client)).json()
    RefreshToken.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    response = Client().post(
        "/admin/mcp/oauth/token",
        {"grant_type": "refresh_token", "client_id": oauth_client, "refresh_token": tokens["refresh_token"]},
    )
    assert response.json()["error"] == "invalid_grant"
    assert not RefreshToken.objects.exists()


def test_oauth_token_respects_permissions(client: Client, oauth_client: str) -> None:
    client.force_login(make_staff("viewer", "view_book"))
    tokens = exchange(client, oauth_client, obtain_code(client, oauth_client)).json()
    tools = post_mcp(Client(), "tools/list", headers={"Authorization": f"Bearer {tokens['access_token']}"})
    names = {tool["name"] for tool in tools.json()["result"]["tools"]}
    assert "create_library_book" not in names
    assert "list_objects" in names


def test_custom_site_prefix(client: Client) -> None:
    server = client.get("/.well-known/oauth-authorization-server/restricted-admin/mcp").json()
    assert server["issuer"] == f"{BASE}/restricted-admin/mcp"
    client_id = register(client).json()["client_id"]
    params = authorize_params(client_id, resource=f"{BASE}/restricted-admin/mcp")
    response = client.get(f"/restricted-admin/mcp/oauth/authorize?{_qs(params)}")
    assert response["Location"].startswith("/restricted-admin/login/")
