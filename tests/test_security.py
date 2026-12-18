import base64
import json
import logging
from datetime import timedelta
from io import StringIO
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from django.contrib import admin
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.management import CommandError, call_command
from django.test import Client
from django.utils import timezone
from django.views.debug import ExceptionReporter
from library.admin import BookAdmin
from library.models import Author, Book

from django_mcp_admin.models import AccessToken, AuthorizationCode, OAuthClient, RefreshToken
from django_mcp_admin.oauth import redirect_display, redirect_uri_allowed, valid_redirect_uri

from .conftest import McpCall, make_staff, post_mcp
from .test_oauth import (
    BASE,
    REDIRECT,
    VERIFIER,
    _qs,
    authorize_params,
    challenge,
    exchange,
    obtain_code,
    register,
)

pytestmark = pytest.mark.django_db

PBKDF2 = ["django.contrib.auth.hashers.PBKDF2PasswordHasher"]
NEW_PASSWORD = "Fict1tious-pw!9"  # noqa: S105


def bearer(raw: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {raw}"}


def refresh(client_id: str, token: str, url: str = "/admin/mcp/oauth/token") -> Any:
    return Client().post(url, {"grant_type": "refresh_token", "client_id": client_id, "refresh_token": token})


def tool_names(raw: str, url: str = "/admin/mcp") -> set[str]:
    response = post_mcp(Client(), "tools/list", url=url, headers=bearer(raw))
    assert response.status_code == 200, response.content
    return {tool["name"] for tool in response.json()["result"]["tools"]}


@pytest.fixture
def oauth_client(client: Client) -> str:
    return register(client).json()["client_id"]


def test_get_object_masks_password_hash(client: Client, call_tool: McpCall, settings) -> None:
    settings.PASSWORD_HASHERS = PBKDF2
    boss = User.objects.create_superuser("boss", "boss@example.com", "pw-fictitious-boss")
    digest = boss.password.rsplit("$", 1)[1]
    for username, perms in (("viewer", ["view_user"]), ("changer", ["view_user", "change_user"])):
        client.force_login(make_staff(username, *perms))
        result = call_tool(client, "get_object", {"model": "auth.user", "pk": boss.pk})
        password = result["structuredContent"]["fields"]["password"]
        assert password["algorithm"] == "pbkdf2_sha256"
        assert digest not in json.dumps(result)
        assert boss.password not in json.dumps(result)


def test_list_objects_masks_password_hash(client: Client, call_tool: McpCall, settings, monkeypatch) -> None:
    settings.PASSWORD_HASHERS = PBKDF2
    monkeypatch.setattr(admin.site._registry[User], "list_display", ("username", "password"))
    boss = User.objects.create_superuser("boss", "boss@example.com", "pw-fictitious-boss")
    unusable = User.objects.create_user("nopass")
    client.force_login(make_staff("viewer", "view_user"))
    result = call_tool(client, "list_objects", {"model": "auth.user"})
    rows = {row["str"]: row["fields"]["password"] for row in result["structuredContent"]["results"]}
    assert rows["boss"]["algorithm"] == "pbkdf2_sha256"
    assert rows[unusable.username] == {"status": "No password set."}
    assert boss.password.rsplit("$", 1)[1] not in json.dumps(result)


def test_raw_id_autocomplete_requires_permission_on_related_model(
    client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    client.force_login(make_staff("reviewer", "add_review", "change_review"))
    result = call_tool(client, "autocomplete", {"model": "library.review", "field": "book"})
    assert result["isError"] is True
    assert "Alpha Book" not in json.dumps(result)


def test_raw_id_autocomplete_respects_related_queryset(
    client: Client, call_tool: McpCall, library_data: dict[str, Any], monkeypatch
) -> None:
    monkeypatch.setattr(
        BookAdmin, "get_queryset", lambda self, request: Book.objects.filter(title="Alpha Book")
    )
    client.force_login(make_staff("reviewer", "add_review", "change_review", "view_book"))
    result = call_tool(client, "autocomplete", {"model": "library.review", "field": "book"})
    assert [row["text"] for row in result["structuredContent"]["results"]] == ["Alpha Book"]


def test_select_autocomplete_only_matches_labels_without_related_permission(
    client: Client, call_tool: McpCall, library_data: dict[str, Any], monkeypatch
) -> None:
    monkeypatch.setattr(admin.site._registry[Author], "search_fields", ("email",))
    client.force_login(make_staff("gadgeteer", "add_gadget", "change_gadget"))
    by_email = call_tool(
        client, "autocomplete", {"model": "library.gadget", "field": "maker", "term": "ana@"}
    )
    assert by_email["structuredContent"]["results"] == []
    by_label = call_tool(client, "autocomplete", {"model": "library.gadget", "field": "maker", "term": "ana"})
    assert [row["text"] for row in by_label["structuredContent"]["results"]] == ["Ana Exemplo"]
    everything = call_tool(client, "autocomplete", {"model": "library.gadget", "field": "maker"})
    assert len(everything["structuredContent"]["results"]) == 2
    client.force_login(make_staff("curator", "change_gadget", "view_author"))
    searched = call_tool(
        client, "autocomplete", {"model": "library.gadget", "field": "maker", "term": "ana@"}
    )
    assert [row["text"] for row in searched["structuredContent"]["results"]] == ["Ana Exemplo"]


@pytest.mark.parametrize("codename", ["add_book", "delete_book"])
def test_run_action_requires_change_list_permission(
    client: Client, library_data: dict[str, Any], codename: str
) -> None:
    client.force_login(make_staff("limited", codename))
    names = {tool["name"] for tool in post_mcp(client, "tools/list").json()["result"]["tools"]}
    assert "run_action" not in names
    pks = list(Book.objects.values_list("pk", flat=True))
    for action in ("export_report", "delete_selected"):
        response = post_mcp(
            client,
            "tools/call",
            {"name": "run_action", "arguments": {"model": "library.book", "action": action, "pks": pks}},
        )
        assert "Alpha Book" not in response.content.decode()
        assert response.json().get("error") or response.json()["result"]["isError"] is True

    assert Book.objects.count() == len(pks)


def test_adding_users_requires_change_permission_like_the_admin(client: Client, monkeypatch) -> None:
    fields = ("username", "usable_password", "password1", "password2", "is_staff", "is_superuser")
    monkeypatch.setattr(admin.site._registry[User], "add_fieldsets", ((None, {"fields": fields}),))
    client.force_login(make_staff("adder", "add_user"))
    names = {tool["name"] for tool in post_mcp(client, "tools/list").json()["result"]["tools"]}
    assert "create_auth_user" not in names
    arguments = {
        "data": {
            "username": "intruder",
            "password1": NEW_PASSWORD,
            "password2": NEW_PASSWORD,
            "is_superuser": True,
        }
    }
    response = post_mcp(client, "tools/call", {"name": "create_auth_user", "arguments": arguments})
    assert response.json()["error"]["code"] == -32602
    assert not User.objects.filter(username="intruder").exists()


def test_adding_users_with_add_and_change_permission(client: Client, call_tool: McpCall) -> None:
    client.force_login(make_staff("manager", "add_user", "change_user"))
    data = {"username": "newcomer", "password1": NEW_PASSWORD, "password2": NEW_PASSWORD}
    result = call_tool(client, "create_auth_user", {"data": data})
    assert result["isError"] is False
    assert User.objects.filter(username="newcomer", is_superuser=False).exists()


def test_mcp_has_permission_hook(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any], monkeypatch
) -> None:
    calls = []

    def hook(self: Any, request: Any, tool: str, obj: Any = None) -> bool:
        calls.append((tool, obj))
        return tool in {"describe_model", "list_objects", "get_object"} and obj != library_data["pricey"]

    monkeypatch.setattr(BookAdmin, "mcp_has_permission", hook, raising=False)
    tools = {tool["name"]: tool for tool in post_mcp(super_client, "tools/list").json()["result"]["tools"]}
    assert not {"create_library_book", "update_library_book", "bulk_edit_library_book"} & set(tools)
    assert "library.book" in tools["list_objects"]["inputSchema"]["properties"]["model"]["enum"]
    for name in ("delete_object", "run_action", "get_object_history", "autocomplete"):
        assert "library.book" not in tools[name]["inputSchema"]["properties"]["model"]["enum"]

    allowed = call_tool(super_client, "get_object", {"model": "library.book", "pk": library_data["cheap"].pk})
    assert allowed["isError"] is False
    for name, arguments in (
        ("get_object", {"model": "library.book", "pk": library_data["pricey"].pk}),
        ("delete_object", {"model": "library.book", "pk": library_data["cheap"].pk}),
        ("get_object_history", {"model": "library.book", "pk": library_data["cheap"].pk}),
        ("autocomplete", {"model": "library.book", "field": "tags"}),
        (
            "run_action",
            {"model": "library.book", "action": "export_report", "pks": [library_data["cheap"].pk]},
        ),
    ):
        denied = call_tool(super_client, name, arguments)
        assert "not available through MCP" in denied["structuredContent"]["error"]

    assert Book.objects.count() == 3
    assert ("get_object", library_data["cheap"]) in calls


def test_exclude_models_and_tools_settings(super_client: Client, settings) -> None:
    settings.DJANGO_MCP_ADMIN = {
        "EXCLUDE_MODELS": ["auth", "library.Review"],
        "EXCLUDE_TOOLS": ["delete_object", "bulk_edit", "create_library_tag"],
    }
    tools = {tool["name"]: tool for tool in post_mcp(super_client, "tools/list").json()["result"]["tools"]}
    assert not {"delete_object", "change_password", "bulk_edit_library_book", "create_library_tag"} & set(
        tools
    )
    assert not {"create_auth_user", "update_library_review"} & set(tools)
    assert {"create_library_book", "update_library_tag"} <= set(tools)
    models = tools["list_objects"]["inputSchema"]["properties"]["model"]["enum"]
    assert "library.book" in models
    assert not {"auth.user", "auth.group", "library.review"} & set(models)
    response = post_mcp(
        super_client, "tools/call", {"name": "delete_object", "arguments": {"model": "library.book", "pk": 1}}
    )
    assert response.json()["error"]["code"] == -32602


def test_tool_errors_do_not_leak_exception_messages(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    bad_filter = call_tool(super_client, "list_objects", {"model": "library.book", "filters": {"id": "abc"}})
    assert bad_filter["structuredContent"] == {"error": "Invalid filter parameters."}
    bad_page = call_tool(super_client, "list_objects", {"model": "library.book", "page": "abc"})
    assert bad_page["structuredContent"] == {"error": "Invalid arguments."}
    forbidden = call_tool(
        super_client, "list_objects", {"model": "auth.user", "filters": {"password__startswith": "md5"}}
    )
    assert "not allowed" in forbidden["structuredContent"]["error"]


def test_passwords_are_hidden_from_error_reports(caplog, monkeypatch, settings) -> None:
    settings.DEBUG = False
    root = User.objects.create_superuser("root", "root@example.com", "pw-fictitious")
    _token, raw = AccessToken.objects.create_token(root, "ci")

    def fail(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError

    monkeypatch.setattr(type(admin.site._registry[User]), "log_change", fail)
    arguments = {"model": "auth.user", "pk": root.pk, "password1": NEW_PASSWORD, "password2": NEW_PASSWORD}
    with caplog.at_level(logging.ERROR):
        response = post_mcp(
            Client(), "tools/call", {"name": "change_password", "arguments": arguments}, headers=bearer(raw)
        )

    assert response.json()["result"]["structuredContent"] == {
        "error": "Internal error while running the tool."
    }
    record = next(record for record in caplog.records if record.exc_info)
    report = ExceptionReporter(None, *record.exc_info).get_traceback_html()  # type: ignore[misc]
    assert "tool_change_password" in report
    assert NEW_PASSWORD not in report
    assert raw not in report


@pytest.mark.parametrize("url", ["/admin/mcp", "/admin/mcp/oauth/register"])
def test_deeply_nested_json_is_a_client_error(url: str) -> None:
    client = Client(raise_request_exception=False)
    response = client.post(url, data="[" * 15000, content_type="application/json")
    assert response.status_code == 400


def test_mcp_responses_are_not_cacheable(super_client: Client, client: Client) -> None:
    assert post_mcp(super_client, "tools/list")["Cache-Control"] == "no-store"
    assert post_mcp(Client(), "tools/list")["Cache-Control"] == "no-store"


def test_change_password_revokes_tokens_and_creates_no_session(call_tool: McpCall) -> None:
    root = User.objects.create_superuser("root", "root@example.com", "pw-fictitious")
    other = make_staff("other")
    _token, raw = AccessToken.objects.create_token(root, "ci")
    _other_token, other_raw = AccessToken.objects.create_token(other, "ci")
    client = Client()
    arguments = {"model": "auth.user", "pk": other.pk, "password1": NEW_PASSWORD, "password2": NEW_PASSWORD}
    response = post_mcp(
        client, "tools/call", {"name": "change_password", "arguments": arguments}, headers=bearer(raw)
    )
    assert response.json()["result"]["isError"] is False
    assert "sessionid" not in response.cookies
    assert post_mcp(Client(), "tools/list", headers=bearer(other_raw)).status_code == 401
    assert post_mcp(Client(), "tools/list", headers=bearer(raw)).status_code == 200


def test_password_change_revokes_oauth_tokens(
    super_client: Client, oauth_client: str, superuser: User
) -> None:
    tokens = exchange(super_client, oauth_client, obtain_code(super_client, oauth_client)).json()
    superuser.set_password(NEW_PASSWORD)
    superuser.save()
    assert post_mcp(Client(), "tools/list", headers=bearer(tokens["access_token"])).status_code == 401
    assert refresh(oauth_client, tokens["refresh_token"]).status_code == 400
    assert not AccessToken.objects.exists()
    assert not RefreshToken.objects.exists()


def test_disabling_the_password_revokes_tokens() -> None:
    user = make_staff("robot")
    AccessToken.objects.create_token(user, "ci")
    user.set_unusable_password()
    user.save()
    assert not AccessToken.objects.exists()


def test_saves_that_keep_the_password_keep_tokens(settings) -> None:
    user = make_staff("robot")
    AccessToken.objects.create_token(user, "ci")
    user.first_name = "Robot"
    user.save()
    user.save(update_fields=["last_login"])
    settings.PASSWORD_HASHERS = [*PBKDF2, *settings.PASSWORD_HASHERS]
    assert user.check_password("pw-fictitious")
    user.refresh_from_db()
    assert user.password.startswith("pbkdf2_sha256$")
    assert AccessToken.objects.count() == 1
    settings.DJANGO_MCP_ADMIN = {"REVOKE_TOKENS_ON_PASSWORD_CHANGE": False}
    user.set_password(NEW_PASSWORD)
    user.save()
    assert AccessToken.objects.count() == 1


def test_deleting_an_access_token_revokes_its_refresh_token(super_client: Client, oauth_client: str) -> None:
    tokens = exchange(super_client, oauth_client, obtain_code(super_client, oauth_client)).json()
    token = AccessToken.objects.get()
    response = super_client.post(f"/admin/django_mcp_admin/accesstoken/{token.pk}/delete/", {"post": "yes"})
    assert response.status_code == 302
    assert not RefreshToken.objects.exists()
    assert refresh(oauth_client, tokens["refresh_token"]).json()["error"] == "invalid_grant"


def test_revoking_an_access_token_revokes_its_refresh_token(super_client: Client, oauth_client: str) -> None:
    tokens = exchange(super_client, oauth_client, obtain_code(super_client, oauth_client)).json()
    Client().post("/admin/mcp/oauth/revoke", {"client_id": oauth_client, "token": tokens["access_token"]})
    assert not AccessToken.objects.exists()
    assert not RefreshToken.objects.exists()
    assert refresh(oauth_client, tokens["refresh_token"]).json()["error"] == "invalid_grant"


def test_admin_actions_revoke_all_tokens(super_client: Client, oauth_client: str, superuser: User) -> None:
    exchange(super_client, oauth_client, obtain_code(super_client, oauth_client))
    AccessToken.objects.create_token(superuser, "laptop")
    other = make_staff("other")
    AccessToken.objects.create_token(other, "ci")
    response = super_client.post(
        "/admin/django_mcp_admin/oauthclient/",
        {
            "action": "revoke_client_tokens",
            "_selected_action": [OAuthClient.objects.get(client_id=oauth_client).pk],
        },
    )
    assert response.status_code == 302
    assert not RefreshToken.objects.exists()
    assert set(AccessToken.objects.values_list("name", flat=True)) == {"laptop", "ci"}
    exchange(super_client, oauth_client, obtain_code(super_client, oauth_client))
    response = super_client.post(
        "/admin/django_mcp_admin/accesstoken/",
        {"action": "revoke_user_tokens", "_selected_action": [AccessToken.objects.get(name="laptop").pk]},
    )
    assert response.status_code == 302
    assert not RefreshToken.objects.exists()
    assert list(AccessToken.objects.values_list("user__username", flat=True)) == ["other"]


def test_oauth_token_expiry_is_read_only_in_the_admin(
    super_client: Client, oauth_client: str, superuser: User
) -> None:
    exchange(super_client, oauth_client, obtain_code(super_client, oauth_client))
    oauth_token = AccessToken.objects.get()
    manual, _raw = AccessToken.objects.create_token(superuser, "laptop")
    later = timezone.now() + timedelta(days=400)
    data = {"name": "renamed", "expires_at_0": later.date().isoformat(), "expires_at_1": "00:00:00"}
    for token in (oauth_token, manual):
        response = super_client.post(f"/admin/django_mcp_admin/accesstoken/{token.pk}/change/", data)
        assert response.status_code == 302

    expiry = oauth_token.expires_at
    oauth_token.refresh_from_db()
    manual.refresh_from_db()
    assert oauth_token.expires_at == expiry
    assert manual.expires_at is not None
    assert manual.expires_at.date() == later.date()


def test_oauth_tokens_are_bound_to_their_endpoint(client: Client, superuser: User) -> None:
    client.force_login(superuser)
    client_id = register(client).json()["client_id"]
    params = authorize_params(client_id, resource=f"{BASE}/restricted-admin/mcp")
    response = client.post(f"/restricted-admin/mcp/oauth/authorize?{_qs(params)}", {"allow": "Allow"})
    code = parse_qs(urlsplit(response["Location"]).query)["code"][0]
    data = {
        "grant_type": "authorization_code",
        "client_id": client_id,
        "code": code,
        "redirect_uri": REDIRECT,
        "code_verifier": VERIFIER,
    }
    tokens = Client().post("/restricted-admin/mcp/oauth/token", data).json()
    assert AccessToken.objects.get().resource == "restricted-admin/mcp"
    assert "list_models" in tool_names(tokens["access_token"], "/restricted-admin/mcp")
    wrong_site = post_mcp(Client(), "tools/list", headers=bearer(tokens["access_token"]))
    assert wrong_site.status_code == 401
    assert refresh(client_id, tokens["refresh_token"]).json()["error"] == "invalid_grant"
    assert not RefreshToken.objects.exists()


def test_codes_are_only_redeemable_at_their_endpoint(super_client: Client, oauth_client: str) -> None:
    code = obtain_code(super_client, oauth_client)
    data = {
        "grant_type": "authorization_code",
        "client_id": oauth_client,
        "code": code,
        "redirect_uri": REDIRECT,
        "code_verifier": VERIFIER,
    }
    response = Client().post("/restricted-admin/mcp/oauth/token", data)
    assert response.json()["error"] == "invalid_grant"
    assert not AccessToken.objects.exists()


def test_unbound_tokens_work_everywhere_and_bound_tokens_do_not(superuser: User) -> None:
    _legacy, legacy_raw = AccessToken.objects.create_token(superuser, "legacy")
    _bound, bound_raw = AccessToken.objects.create_token(superuser, "bound", resource="admin/mcp")
    assert tool_names(legacy_raw, "/admin/mcp")
    assert tool_names(legacy_raw, "/restricted-admin/mcp")
    assert tool_names(bound_raw, "/admin/mcp")
    response = post_mcp(Client(), "tools/list", url="/restricted-admin/mcp", headers=bearer(bound_raw))
    assert response.status_code == 401


def test_refreshing_a_legacy_refresh_token_binds_it(super_client: Client, oauth_client: str) -> None:
    tokens = exchange(super_client, oauth_client, obtain_code(super_client, oauth_client)).json()
    RefreshToken.objects.update(resource="", family="", grant_expires_at=None)
    AccessToken.objects.update(resource="")
    refreshed = refresh(oauth_client, tokens["refresh_token"]).json()
    assert "access_token" in refreshed
    token = RefreshToken.objects.get()
    assert token.resource == "admin/mcp"
    assert token.family
    assert token.grant_expires_at is not None
    assert AccessToken.objects.get().resource == "admin/mcp"


def test_create_mcp_token_defaults_and_options() -> None:
    make_staff("robot")
    for arguments in ([], ["--resource", "/restricted-admin/mcp/"], ["--any-resource", "--no-expiry"]):
        call_command(
            "create_mcp_token", "robot", "--name", " ".join(arguments), *arguments, stdout=StringIO()
        )

    default, restricted, unbound = AccessToken.objects.order_by("pk")
    assert default.resource == "admin/mcp"
    assert default.expires_at is not None
    assert timedelta(days=89) < default.expires_at - timezone.now() <= timedelta(days=90)
    assert restricted.resource == "restricted-admin/mcp"
    assert unbound.resource == ""
    assert unbound.expires_at is None
    with pytest.raises(CommandError):
        call_command("create_mcp_token", "robot", "--expires-in-days", "0")


def test_authorize_never_redirects_before_staff_login(client: Client) -> None:
    client_id = register(client, redirect_uris=["https://client.example/landing"]).json()["client_id"]
    params = authorize_params(client_id, redirect_uri="https://client.example/landing", response_type="x")
    anonymous = Client().get(f"/admin/mcp/oauth/authorize?{_qs(params)}")
    assert anonymous.status_code == 302
    assert anonymous["Location"].startswith("/admin/login/?next=")
    client.force_login(User.objects.create_user("plain"))
    assert client.get(f"/admin/mcp/oauth/authorize?{_qs(params)}").status_code == 403


@pytest.mark.parametrize(
    "uri",
    [
        "https://claude.ai@client.example/cb",
        "https://legit.example\\@client.example/cb",
        "http://user:pw@localhost/cb",
        "https://client.example/cb with space",
        "search-ms:query=x",
        "ms-msdt:/id",
        "ftp://client.example/x",
        "ws://client.example/x",
        "chrome://settings/x",
        "view-source:javascript:alert(1)",
        "cursor://callback/oauth",
        "com.example.app://host/callback",
        "https://[broken/cb",
    ],
)
def test_registration_rejects_unsafe_redirect_uris(client: Client, uri: str) -> None:
    assert not valid_redirect_uri(uri)
    assert register(client, redirect_uris=[uri]).status_code == 400
    assert not OAuthClient.objects.exists()


def test_extra_redirect_schemes_can_be_allowed(client: Client, settings) -> None:
    settings.DJANGO_MCP_ADMIN = {"OAUTH_ALLOWED_REDIRECT_SCHEMES": ["cursor"]}
    assert register(client, redirect_uris=["cursor://callback/oauth"]).status_code == 201
    assert register(client, redirect_uris=["cursor://user@callback/oauth"]).status_code == 400
    assert register(client, redirect_uris=["other://callback/oauth"]).status_code == 400


def test_loopback_matching_rejects_credentials() -> None:
    client = OAuthClient(redirect_uris=["http://localhost/cb"])
    assert redirect_uri_allowed(client, "http://localhost:8123/cb")
    assert not redirect_uri_allowed(client, "http://evil.example\\@localhost/cb")
    assert not redirect_uri_allowed(client, "http://user:pw@localhost:5/cb")
    assert not redirect_uri_allowed(client, "http://localhost:5/cb#fragment")
    assert not redirect_uri_allowed(client, None)


def test_redirect_uris_must_be_a_list_of_valid_uris(super_client: Client) -> None:
    text = OAuthClient(client_name="Manual", redirect_uris="https://app.example.com/cb")
    assert not redirect_uri_allowed(text, "https://app.ex")
    assert not redirect_uri_allowed(text, "https://app.example.com/cb")
    with pytest.raises(ValidationError):
        text.full_clean()

    for value in (
        '"https://app.example.com/cb"',
        '["http://evil.example/cb"]',
        '["javascript:alert(1)"]',
        "[]",
    ):
        response = super_client.post(
            "/admin/django_mcp_admin/oauthclient/add/",
            {"client_id": "manual-fictitious", "client_name": "Manual", "redirect_uris": value},
        )
        assert response.status_code == 200
        assert not OAuthClient.objects.exists()

    response = super_client.post(
        "/admin/django_mcp_admin/oauthclient/add/",
        {
            "client_id": "manual-fictitious",
            "client_name": "Manual",
            "redirect_uris": '["https://app.example.com/cb", "cursor://callback/oauth"]',
        },
    )
    assert response.status_code == 302
    assert OAuthClient.objects.get().dynamically_registered is False


def test_refresh_token_reuse_revokes_the_whole_grant(super_client: Client, oauth_client: str) -> None:
    tokens = exchange(super_client, oauth_client, obtain_code(super_client, oauth_client)).json()
    rotated = refresh(oauth_client, tokens["refresh_token"]).json()
    assert post_mcp(Client(), "tools/list", headers=bearer(rotated["access_token"])).status_code == 200
    reused = refresh(oauth_client, tokens["refresh_token"])
    assert reused.json()["error"] == "invalid_grant"
    assert post_mcp(Client(), "tools/list", headers=bearer(rotated["access_token"])).status_code == 401
    assert refresh(oauth_client, rotated["refresh_token"]).json()["error"] == "invalid_grant"
    assert not AccessToken.objects.exists()
    assert not RefreshToken.objects.exists()


def test_reuse_detection_is_scoped_to_the_client(super_client: Client, oauth_client: str) -> None:
    tokens = exchange(super_client, oauth_client, obtain_code(super_client, oauth_client)).json()
    other = register(Client()).json()["client_id"]
    forged = tokens["refresh_token"].rsplit(".", 1)[0] + ".forged"
    assert refresh(other, forged).json()["error"] == "invalid_grant"
    assert refresh(other, tokens["refresh_token"]).json()["error"] == "invalid_grant"
    assert RefreshToken.objects.count() == 1
    assert "access_token" in refresh(oauth_client, tokens["refresh_token"]).json()


def test_authorization_code_replay_revokes_issued_tokens(super_client: Client, oauth_client: str) -> None:
    code = obtain_code(super_client, oauth_client)
    tokens = exchange(super_client, oauth_client, code).json()
    assert exchange(super_client, oauth_client, code).json()["error"] == "invalid_grant"
    assert post_mcp(Client(), "tools/list", headers=bearer(tokens["access_token"])).status_code == 401
    assert refresh(oauth_client, tokens["refresh_token"]).json()["error"] == "invalid_grant"


def test_grant_has_an_absolute_lifetime(super_client: Client, oauth_client: str, settings) -> None:
    settings.DJANGO_MCP_ADMIN = {"OAUTH_GRANT_TTL": 1800}
    tokens = exchange(super_client, oauth_client, obtain_code(super_client, oauth_client)).json()
    assert 0 < tokens["expires_in"] <= 1800
    grant_expires_at = RefreshToken.objects.get().grant_expires_at
    assert grant_expires_at is not None
    assert RefreshToken.objects.get().expires_at == grant_expires_at
    rotated = refresh(oauth_client, tokens["refresh_token"]).json()
    assert RefreshToken.objects.get().grant_expires_at == grant_expires_at
    RefreshToken.objects.update(grant_expires_at=timezone.now() - timedelta(seconds=1))
    assert refresh(oauth_client, rotated["refresh_token"]).json()["error"] == "invalid_grant"
    assert not AccessToken.objects.exists()


def test_consent_is_csrf_protected_without_the_middleware(
    settings, oauth_client: str, superuser: User
) -> None:
    settings.MIDDLEWARE = [name for name in settings.MIDDLEWARE if "CsrfViewMiddleware" not in name]
    browser = Client(enforce_csrf_checks=True)
    browser.force_login(superuser)
    url = f"/admin/mcp/oauth/authorize?{_qs(authorize_params(oauth_client))}"
    assert browser.post(url, {"allow": "Allow"}).status_code == 403
    assert not AuthorizationCode.objects.exists()
    page = browser.get(url)
    token = page.context["csrf_token"]
    allowed = browser.post(url, {"allow": "Allow", "csrfmiddlewaretoken": str(token)})
    assert allowed.status_code == 302
    assert "code=" in allowed["Location"]


def test_consent_page_flags_self_registered_clients(super_client: Client, oauth_client: str) -> None:
    url = f"/admin/mcp/oauth/authorize?{_qs(authorize_params(oauth_client))}"
    assert b"Unverified client" in super_client.get(url).content
    OAuthClient.objects.update(dynamically_registered=False)
    assert b"Unverified client" not in super_client.get(url).content


def test_consent_page_shows_the_redirect_host_without_credentials(super_client: Client) -> None:
    uri = "https://claude.ai@client.example/cb"
    legacy = OAuthClient.objects.create(client_name="Legacy", redirect_uris=[uri])
    params = authorize_params(legacy.client_id, redirect_uri=uri)
    page = super_client.get(f"/admin/mcp/oauth/authorize?{_qs(params)}").content.decode()
    assert "<code>client.example</code>" in page
    assert "claude.ai" not in page
    assert redirect_display("http://127.0.0.1:33418/callback") == "127.0.0.1:33418"
    assert redirect_display("http://[::1]:8080/cb") == "[::1]:8080"
    assert redirect_display("https://exämple.example/cb") == "xn--exmple-cua.example"
    assert redirect_display("com.example.app:/callback") == "com.example.app:/callback"


@pytest.mark.parametrize(
    "extra",
    [
        {"code_challenge": "A" * 5000},
        {"code_challenge": "short"},
        {"code_challenge": challenge() + "="},
        {"code_challenge": challenge()[:-1] + "\x00"},
    ],
)
def test_code_challenge_format_is_validated(super_client: Client, oauth_client: str, extra) -> None:
    params = authorize_params(oauth_client, **extra)
    response = super_client.post(f"/admin/mcp/oauth/authorize?{_qs(params)}", {"allow": "Allow"})
    assert parse_qs(urlsplit(response["Location"]).query)["error"] == ["invalid_request"]
    assert not AuthorizationCode.objects.exists()


def test_malformed_client_ids_are_unknown_clients(super_client: Client) -> None:
    for client_id in ("bad\x00id", "x" * 65):
        assert Client().post("/admin/mcp/oauth/token", {"client_id": client_id}).status_code == 401
        assert Client().post("/admin/mcp/oauth/revoke", {"client_id": client_id}).status_code == 401
        params = authorize_params(client_id)
        assert super_client.get(f"/admin/mcp/oauth/authorize?{_qs(params)}").status_code == 400


def test_scope_is_sanitized(super_client: Client, oauth_client: str) -> None:
    params = authorize_params(oauth_client, scope="mcp\x00" + "s" * 500)
    super_client.post(f"/admin/mcp/oauth/authorize?{_qs(params)}", {"allow": "Allow"})
    scope = AuthorizationCode.objects.get().scope
    assert "\x00" not in scope
    assert len(scope) == 200


def test_base_url_setting_pins_issuer_and_metadata(client: Client, settings, superuser: User) -> None:
    settings.DJANGO_MCP_ADMIN = {"BASE_URL": "https://admin.example.com/"}
    settings.ALLOWED_HOSTS = ["*"]
    headers = {"Host": "attacker.example"}
    server = client.get("/.well-known/oauth-authorization-server/admin/mcp", headers=headers).json()
    assert server["issuer"] == "https://admin.example.com/admin/mcp"
    assert server["token_endpoint"] == "https://admin.example.com/admin/mcp/oauth/token"  # noqa: S105
    resource = client.get("/.well-known/oauth-protected-resource/admin/mcp", headers=headers).json()
    assert resource["resource"] == "https://admin.example.com/admin/mcp"
    challenge_header = post_mcp(client, "tools/list", headers=headers)["WWW-Authenticate"]
    assert "https://admin.example.com/.well-known/oauth-protected-resource/admin/mcp" in challenge_header
    assert "attacker.example" not in challenge_header
    _token, raw = AccessToken.objects.create_token(superuser, "ci")
    allowed = post_mcp(Client(), "tools/list", headers={**bearer(raw), "Origin": "https://admin.example.com"})
    assert allowed.status_code == 200


def test_cleanup_mcp_tokens_command(super_client: Client, superuser: User) -> None:
    now = timezone.now()
    used = register(Client()).json()["client_id"]
    stale = register(Client(), client_name="Stale").json()["client_id"]
    fresh = register(Client(), client_name="Fresh").json()["client_id"]
    manual = OAuthClient.objects.create(client_name="Manual", redirect_uris=[REDIRECT])
    OAuthClient.objects.exclude(client_id=fresh).update(created_at=now - timedelta(days=30))
    live = exchange(super_client, used, obtain_code(super_client, used)).json()
    AccessToken.objects.filter(client__client_id=used).update(expires_at=now - timedelta(minutes=1))
    obtain_code(super_client, used)
    AuthorizationCode.objects.update(expires_at=now - timedelta(minutes=1))
    expired, _raw = AccessToken.objects.create_token(superuser, "expired", now - timedelta(days=1))
    AccessToken.objects.create_token(superuser, "valid", now + timedelta(days=1))
    AccessToken.objects.create_token(superuser, "forever")
    out = StringIO()
    call_command("cleanup_mcp_tokens", stdout=out)
    assert out.getvalue().strip() == (
        "Deleted 1 authorization codes, 0 refresh tokens, 1 access tokens and 1 unused clients."
    )
    assert not AccessToken.objects.filter(pk=expired.pk).exists()
    assert set(OAuthClient.objects.values_list("client_id", flat=True)) == {used, fresh, manual.client_id}
    assert not OAuthClient.objects.filter(client_id=stale).exists()
    assert "access_token" in refresh(used, live["refresh_token"]).json()
    RefreshToken.objects.update(expires_at=now - timedelta(minutes=1))
    AccessToken.objects.filter(client__client_id=used).update(expires_at=now - timedelta(minutes=1))
    call_command("cleanup_mcp_tokens", "--unused-client-days", "0", stdout=out)
    assert not RefreshToken.objects.exists()
    assert set(AccessToken.objects.values_list("name", flat=True)) == {"valid", "forever"}
    assert set(OAuthClient.objects.values_list("client_name", flat=True)) == {"Manual"}


def test_uploads_cannot_escape_the_media_root(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any], settings
) -> None:
    content = base64.b64encode(b"fictitious").decode()
    for filename in ("../../../../tmp/evil.txt", "/etc/cron.d/evil"):
        cover = {"filename": filename, "content": content}
        result = call_tool(
            super_client, "update_library_book", {"pk": library_data["cheap"].pk, "data": {"cover": cover}}
        )
        assert result["isError"] is False
        book = Book.objects.get(pk=library_data["cheap"].pk)
        assert book.cover.name.startswith("covers/")
        assert ".." not in book.cover.name


def test_tokens_are_bound_to_the_path_of_an_included_endpoint(settings, superuser: User) -> None:
    settings.ROOT_URLCONF = "tests.urls_include"
    _unbound, unbound_raw = AccessToken.objects.create_token(superuser, "unbound")
    _bound, bound_raw = AccessToken.objects.create_token(superuser, "bound", resource="ops/mcp")
    _default, default_raw = AccessToken.objects.create_token(superuser, "default", resource="admin/mcp")
    assert tool_names(unbound_raw, "/ops/mcp")
    assert tool_names(bound_raw, "/ops/mcp")
    response = post_mcp(Client(), "tools/list", url="/ops/mcp", headers=bearer(default_raw))
    assert response.status_code == 401
