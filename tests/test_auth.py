from datetime import timedelta
from io import StringIO

import pytest
from django.contrib.auth.models import User
from django.core.management import CommandError, call_command
from django.test import Client
from django.utils import timezone

from django_mcp_admin.models import AccessToken

from .conftest import make_staff, post_mcp

pytestmark = pytest.mark.django_db


def test_anonymous_is_rejected(client: Client) -> None:
    response = post_mcp(client, "tools/list")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == -32001


def test_anonymous_notification_is_rejected(client: Client) -> None:
    assert post_mcp(client, "notifications/initialized", request_id=None).status_code == 401


def test_non_staff_is_rejected(client: Client) -> None:
    client.force_login(User.objects.create_user("plain", password="pw-fictitious"))  # noqa: S106
    response = post_mcp(client, "tools/list")
    assert response.status_code == 403


def test_inactive_staff_is_rejected(client: Client) -> None:
    user = make_staff("sleepy")
    user.is_active = False
    user.save()
    client.force_login(user)
    assert post_mcp(client, "tools/list").status_code in {401, 403}


def test_session_requires_csrf_token(superuser: User) -> None:
    client = Client(enforce_csrf_checks=True)
    client.force_login(superuser)
    response = post_mcp(client, "tools/list")
    assert response.status_code == 403
    assert "CSRF" in response.json()["error"]["message"]


def test_session_with_csrf_token_is_accepted(superuser: User) -> None:
    client = Client(enforce_csrf_checks=True)
    client.force_login(superuser)
    client.get("/admin/")
    token = client.cookies["csrftoken"].value
    response = post_mcp(client, "tools/list", headers={"X-CSRFToken": token, "Referer": "http://testserver/"})
    assert response.status_code == 200, response.content


def test_bearer_token_authenticates_without_csrf() -> None:
    user = make_staff("robot", "view_author")
    _token, raw = AccessToken.objects.create_token(user, "ci")
    client = Client(enforce_csrf_checks=True)
    response = post_mcp(client, "tools/list", headers={"Authorization": f"Bearer {raw}"})
    assert response.status_code == 200
    names = {tool["name"] for tool in response.json()["result"]["tools"]}
    assert names == {"list_models", "describe_model", "list_objects", "get_object", "get_object_history"}
    assert AccessToken.objects.get().last_used_at is not None


@pytest.mark.parametrize("raw", ["dam_wrong", "not-a-token", ""])
def test_invalid_bearer_token(client: Client, raw: str) -> None:
    response = post_mcp(client, "tools/list", headers={"Authorization": f"Bearer {raw}"})
    assert response.status_code == 401


def test_expired_token_is_rejected(client: Client) -> None:
    user = make_staff("old")
    _token, raw = AccessToken.objects.create_token(user, "old", timezone.now() - timedelta(days=1))
    assert post_mcp(client, "tools/list", headers={"Authorization": f"Bearer {raw}"}).status_code == 401


def test_token_of_inactive_user_is_rejected(client: Client) -> None:
    user = make_staff("gone")
    _token, raw = AccessToken.objects.create_token(user, "gone")
    user.is_active = False
    user.save()
    assert post_mcp(client, "tools/list", headers={"Authorization": f"Bearer {raw}"}).status_code == 401


def test_token_of_non_staff_user_is_forbidden(client: Client) -> None:
    user = User.objects.create_user("nostaff")
    _token, raw = AccessToken.objects.create_token(user, "x")
    assert post_mcp(client, "tools/list", headers={"Authorization": f"Bearer {raw}"}).status_code == 403


def test_token_backend_must_be_enabled(client: Client, settings) -> None:
    settings.AUTHENTICATION_BACKENDS = ["django.contrib.auth.backends.ModelBackend"]
    _token, raw = AccessToken.objects.create_token(make_staff("robot"), "ci")
    assert post_mcp(client, "tools/list", headers={"Authorization": f"Bearer {raw}"}).status_code == 401


def test_token_is_stored_hashed() -> None:
    _token, raw = AccessToken.objects.create_token(make_staff("robot"), "ci")
    token = AccessToken.objects.get()
    assert raw not in {token.key_hash, token.prefix}
    assert raw.startswith(token.prefix)
    assert str(token) == f"ci ({token.prefix}…)"


def test_create_mcp_token_command() -> None:
    make_staff("robot")
    out = StringIO()
    call_command("create_mcp_token", "robot", "--name", "laptop", "--expires-in-days", "7", stdout=out)
    token = AccessToken.objects.get()
    assert out.getvalue().strip().startswith(token.prefix)
    assert token.name == "laptop"
    assert token.expires_at is not None


def test_create_mcp_token_command_rejects_unknown_or_non_staff() -> None:
    User.objects.create_user("plain")
    with pytest.raises(CommandError):
        call_command("create_mcp_token", "nobody")

    with pytest.raises(CommandError):
        call_command("create_mcp_token", "plain")


def test_token_admin_cannot_add(super_client: Client) -> None:
    assert super_client.get("/admin/django_mcp_admin/accesstoken/add/").status_code == 403
    assert super_client.get("/admin/django_mcp_admin/accesstoken/").status_code == 200
