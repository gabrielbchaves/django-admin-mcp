import pytest
from django.contrib.auth.models import User

from django_admin_mcp.models import AccessToken

from .e2e import E2EClient, bearer_scenario, session_scenario, tools_scenario

pytestmark = pytest.mark.django_db(transaction=True)

PASSWORD = "E2e-fictitious-pass"  # noqa: S105


@pytest.fixture
def admin_user() -> User:
    return User.objects.create_superuser("e2e-admin", "e2e@example.com", PASSWORD)


def test_session_with_csrf(live_server, admin_user: User) -> None:
    session_scenario(E2EClient(live_server.url), "e2e-admin", PASSWORD)


def test_bearer_token(live_server, admin_user: User) -> None:
    _token, raw = AccessToken.objects.create_token(admin_user, "e2e")
    bearer_scenario(E2EClient(live_server.url), raw)


def test_oauth_flow_and_every_tool(live_server, admin_user: User) -> None:
    client = E2EClient(live_server.url)
    tokens = client.oauth_tokens("e2e-admin", PASSWORD)
    called = tools_scenario(client, tokens["access_token"])
    assert {
        "list_models",
        "describe_model",
        "list_objects",
        "get_object",
        "get_object_history",
        "autocomplete",
        "create_library_book",
        "update_library_book",
        "bulk_edit_library_book",
        "run_action",
        "delete_object",
        "change_password",
        "create_library_gadget",
    } <= set(called)
