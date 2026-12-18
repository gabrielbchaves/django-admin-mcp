import json
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import pytest
from django.contrib.auth.models import Permission, User
from django.test import Client
from jsonschema import Draft202012Validator
from library.models import Author, Book, Review, Tag

from django_mcp_admin.conf import DEFAULTS

MCP_URL = "/admin/mcp"
VERSION = "2025-11-25"

McpCall = Callable[..., Any]


def post_mcp(
    client: Client,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    url: str = MCP_URL,
    request_id: int | None = 1,
    headers: dict[str, str] | None = None,
) -> Any:
    message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        message["params"] = params

    if request_id is not None:
        message["id"] = request_id

    all_headers = {
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": VERSION,
        **(headers or {}),
    }
    return client.post(url, data=json.dumps(message), content_type="application/json", headers=all_headers)


def make_staff(username: str, *codenames: str) -> User:
    user = User.objects.create_user(username, password="pw-fictitious", is_staff=True)  # noqa: S106
    user.user_permissions.set(Permission.objects.filter(codename__in=codenames))
    return user


@pytest.fixture(autouse=True)
def tool_mode(request, monkeypatch) -> None:
    mode = "per_model" if request.node.get_closest_marker("per_model") else "generic"
    monkeypatch.setitem(DEFAULTS, "TOOL_MODE", mode)
    if not request.node.get_closest_marker("default_output"):
        monkeypatch.setitem(DEFAULTS, "OUTPUT_SCHEMA", "compact")


@pytest.fixture(autouse=True)
def media_root(settings, tmp_path) -> None:
    settings.MEDIA_ROOT = tmp_path / "media"


@pytest.fixture
def library_data(db: None) -> dict[str, Any]:
    ana = Author.objects.create(name="Ana Exemplo", email="ana@example.com")
    bruno = Author.objects.create(name="Bruno Ficticio")
    fiction = Tag.objects.create(name="fiction")
    cheap = Book.objects.create(title="Alpha Book", author=ana, price=Decimal("10.00"))
    cheap.tags.add(fiction)
    pricey = Book.objects.create(title="Beta Book", author=bruno, price=Decimal("150.00"), status="published")
    reviewed = Book.objects.create(title="Gamma Book", author=ana, internal_code="X-1")
    Review.objects.create(book=reviewed, rating=5)
    return {
        "ana": ana,
        "bruno": bruno,
        "fiction": fiction,
        "cheap": cheap,
        "pricey": pricey,
        "reviewed": reviewed,
    }


@pytest.fixture
def superuser(db: None) -> User:
    return User.objects.create_superuser("root", "root@example.com", "pw-fictitious")


@pytest.fixture
def super_client(client: Client, superuser: User) -> Client:
    client.force_login(superuser)
    return client


def tool_definitions(client: Client, **kwargs: Any) -> dict[str, Any]:
    response = post_mcp(client, "tools/list", **kwargs)
    assert response.status_code == 200, response.content
    return {tool["name"]: tool for tool in response.json()["result"]["tools"]}


@pytest.fixture
def call_tool() -> McpCall:
    def _call(client: Client, name: str, arguments: dict[str, Any] | None = None, **kwargs: Any) -> Any:
        definitions = tool_definitions(client, **kwargs)
        response = post_mcp(client, "tools/call", {"name": name, "arguments": arguments or {}}, **kwargs)
        assert response.status_code == 200, response.content
        result = response.json()["result"]
        if not result["isError"] and "outputSchema" in definitions.get(name, {}):
            Draft202012Validator(definitions[name]["outputSchema"]).validate(result["structuredContent"])

        assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
        return result

    return _call
