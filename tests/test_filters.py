import json
from typing import Any

import pytest
from django.contrib import admin
from django.contrib.auth.models import Group, User
from django.contrib.contenttypes.models import ContentType
from django.test import Client, RequestFactory
from library.admin import GadgetAdmin
from library.models import Author, Book, Note, Review, Tag

from django_mcp_admin.conf import DEFAULTS
from django_mcp_admin.models import AccessToken

from .conftest import McpCall, post_mcp, tool_definitions
from .test_tools import login

pytestmark = [pytest.mark.django_db, pytest.mark.per_model]

GENERIC_MODEL_TOOLS = (
    "describe_model",
    "list_objects",
    "get_object",
    "get_object_history",
    "autocomplete",
    "delete_object",
    "run_action",
    "change_password",
)


@pytest.fixture
def data(library_data: dict[str, Any], superuser: User) -> dict[str, Any]:
    Note.objects.create(target=library_data["cheap"], text="Check the cover", priority=Note.Priority.HIGH)
    group = Group.objects.create(name="Agendas ficticias")
    superuser.groups.add(group)
    AccessToken.objects.create_token(superuser, "fictitious-token")
    return {**library_data, "group": group}


def filters(client: Client, tool: str) -> dict[str, Any]:
    properties: dict[str, Any] = tool_definitions(client)[tool]["inputSchema"]["properties"]["filters"][
        "properties"
    ]
    return properties


def inputs(client: Client) -> str:
    tools = tool_definitions(client)
    return json.dumps({name: [tool["description"], tool["inputSchema"]] for name, tool in tools.items()})


def test_related_filters_take_a_free_primary_key(super_client: Client, data: dict[str, Any]) -> None:
    author = filters(super_client, "list_library_book")["author__id__exact"]
    assert author["title"] == "author"
    assert author["type"] == "integer"
    assert "`library.author` (author)" in author["description"]
    assert "`list_library_author`" in author["description"]
    assert "`autocomplete`" in author["description"]
    assert "oneOf" not in author
    assert "enum" not in author
    groups = filters(super_client, "list_auth_user")["groups__id__exact"]
    assert "`auth.group`" in groups["description"]
    assert "oneOf" not in groups


def test_content_type_filter_documents_the_accessible_models(
    super_client: Client, data: dict[str, Any]
) -> None:
    content_type = filters(super_client, "list_library_note")["content_type__id__exact"]
    assert "`contenttypes.contenttype`" in content_type["description"]
    assert "oneOf" not in content_type
    book = ContentType.objects.get_for_model(Book)
    assert f"{book.pk} = `library.book`" in content_type["description"]
    assert "= `contenttypes.contenttype`" not in content_type["description"]
    assert "sessions.session" not in content_type["description"]


def test_all_values_filter_takes_a_free_value(super_client: Client, data: dict[str, Any]) -> None:
    rating = filters(super_client, "list_library_review")["rating"]
    assert rating["type"] == "integer"
    assert "oneOf" not in rating
    assert rating["description"] == "Any value of the field."


def test_date_filters_take_iso_values(super_client: Client, data: dict[str, Any]) -> None:
    props = filters(super_client, "list_django_mcp_admin_accesstoken")
    since = props["created_at__gte"]
    assert since == {
        "title": "created at",
        "type": "string",
        "format": "date-time",
        "description": "Keeps objects on or after this date-time (inclusive bound).",
    }
    assert props["created_at__lt"]["format"] == "date-time"
    assert "exclusive" in props["created_at__lt"]["description"]
    assert props["expires_at__isnull"]["enum"] == ["True", "False"]
    assert "without a value" in props["expires_at__isnull"]["description"]
    hierarchy = filters(super_client, "list_library_book")
    assert hierarchy["published_at__year"] == {
        "type": "integer",
        "description": "Date hierarchy: year of `published_at`.",
    }


def test_named_filters_have_a_single_type(super_client: Client, data: dict[str, Any]) -> None:
    tools = tool_definitions(super_client)
    named = [
        (name, param, schema)
        for name, tool in tools.items()
        if name.startswith("list_") and "filters" in tool["inputSchema"]["properties"]
        for param, schema in tool["inputSchema"]["properties"]["filters"]["properties"].items()
    ]
    assert len(named) > 20
    for name, param, schema in named:
        assert schema.get("type") in {"string", "integer"}, (name, param)


def test_static_filters_keep_labelled_choices(super_client: Client, data: dict[str, Any]) -> None:
    assert {"const": "draft", "title": "Draft"} in filters(super_client, "list_library_book")[
        "status__exact"
    ]["oneOf"]
    staff = filters(super_client, "list_auth_user")["is_staff__exact"]
    assert {option["title"] for option in staff["oneOf"]} == {"Yes", "No"}
    assert filters(super_client, "list_library_note")["priority__isnull"]["enum"] == ["True", "False"]
    band = filters(super_client, "list_library_review")["band"]
    assert band["title"] == "rating band"
    assert {"const": "high", "title": "4 or more"} in band["oneOf"]


def test_filter_class_can_declare_dynamic_choices(super_client: Client, data: dict[str, Any]) -> None:
    initial = filters(super_client, "list_library_author")["initial"]
    assert initial["title"] == "initial"
    assert initial == {"title": "initial", "type": "string"}


def test_tool_definitions_do_not_depend_on_the_data(super_client: Client, data: dict[str, Any]) -> None:
    before = inputs(super_client)
    for value in ("Ana Exemplo", "Bruno Ficticio", "Agendas ficticias", "fictitious-token", "Alpha Book"):
        assert value not in before

    author = Author.objects.create(name="Zelia Inventada")
    Tag.objects.create(name="poetry")
    Group.objects.create(name="Outro grupo ficticio")
    Review.objects.create(book=data["cheap"], rating=2)
    Note.objects.create(target=author, text="Fictitious bio", priority=Note.Priority.LOW)
    assert inputs(super_client) == before


def test_free_filter_values_are_applied(
    super_client: Client, call_tool: McpCall, data: dict[str, Any]
) -> None:
    def count(tool: str, **values: Any) -> int:
        result = call_tool(super_client, tool, {"filters": values})
        assert result["isError"] is False, result
        total: int = result["structuredContent"]["count"]
        return total

    assert count("list_library_book", author__id__exact=data["ana"].pk) == 2
    assert count("list_library_review", rating=5) == 1
    assert count("list_library_review", rating=1) == 0
    assert count("list_library_review", band="high") == 1
    assert count("list_library_author", initial="A") == 1
    assert count("list_auth_user", groups__id__exact=data["group"].pk) == 1
    book = ContentType.objects.get_for_model(Book).pk
    assert count("list_library_note", content_type__id__exact=book) == 1
    tokens = "list_django_mcp_admin_accesstoken"
    assert count(tokens, created_at__gte="2020-01-01T00:00:00+00:00") == 1
    assert (
        count(tokens, created_at__gte="2020-01-01T00:00:00+00:00", created_at__lt="2020-02-01T00:00:00Z") == 0
    )
    assert count(tokens, expires_at__isnull="True") == 1


def test_describe_model_flags_static_filters(
    super_client: Client, call_tool: McpCall, data: dict[str, Any], monkeypatch
) -> None:
    monkeypatch.setitem(DEFAULTS, "TOOL_MODE", "generic")
    described = call_tool(super_client, "describe_model", {"model": "library.book"})["structuredContent"]
    static = {item["title"]: item["static"] for item in described["filters"]}
    assert static == {"status": True, "author": False}
    author = next(item for item in described["filters"] if item["title"] == "author")
    assert "Ana Exemplo" in {choice["display"] for choice in author["choices"]}


def admin_index(user: User) -> set[str]:
    request = RequestFactory().get("/admin/")
    request.user = user
    return {
        f"{app['app_label']}.{model['object_name']}".lower()
        for app in admin.site.get_app_list(request)
        for model in app["models"]
    }


def mentioned_models(tools: dict[str, Any]) -> set[str]:
    labels = {model._meta.label_lower for model in admin.site._registry}
    names = {label.replace(".", "_"): label for label in labels}
    found = set()
    for name, tool in tools.items():
        found |= {label for fragment, label in names.items() if fragment in name}
        model = tool["inputSchema"]["properties"].get("model")
        if name in GENERIC_MODEL_TOOLS:
            found |= set(model["enum"])

    return found


@pytest.mark.parametrize("mode", ["per_model", "generic"])
def test_models_without_permission_have_no_tools(
    client: Client, call_tool: McpCall, data: dict[str, Any], monkeypatch, mode: str
) -> None:
    monkeypatch.setitem(DEFAULTS, "TOOL_MODE", mode)
    user = login(client, "view_book", "change_book", "delete_book", "add_book")
    tools = tool_definitions(client)
    assert admin_index(user) == {"library.book"}
    assert mentioned_models(tools) == {"library.book"}
    listed = call_tool(client, "list_models")["structuredContent"]["models"]
    assert [item["model"] for item in listed] == ["library.book"]
    definitions = json.dumps(tools)
    for hidden in ("list_library_author", "auth.user", "auth_user", "django_mcp_admin", "library.gadget"):
        assert hidden not in definitions

    for name in ("list_library_author", "get_auth_user", "create_library_tag", "run_auth_group_action"):
        response = post_mcp(client, "tools/call", {"name": name, "arguments": {}})
        assert response.json()["error"]["message"] == f"Unknown tool: {name}."

    for name in set(GENERIC_MODEL_TOOLS) & set(tools):
        result = call_tool(client, name, {"model": "auth.user", "pk": data["ana"].pk})
        assert result["isError"] is True, name


def test_hidden_model_is_not_a_filter_lookup_target(client: Client, data: dict[str, Any]) -> None:
    login(client, "view_book", "view_note")
    author = filters(client, "list_library_book")["author__id__exact"]
    assert "`library.author`" in author["description"]
    assert "list_library_author" not in author["description"]
    content_type = filters(client, "list_library_note")["content_type__id__exact"]["description"]
    assert "`library.book`" in content_type
    assert "`library.note`" in content_type
    assert "library.author" not in content_type


@pytest.mark.parametrize("mode", ["per_model", "generic"])
def test_module_permission_hides_a_model_from_superusers(
    super_client: Client, superuser: User, call_tool: McpCall, monkeypatch, mode: str
) -> None:
    monkeypatch.setitem(DEFAULTS, "TOOL_MODE", mode)
    assert "library.gadget" in mentioned_models(tool_definitions(super_client))
    monkeypatch.setattr(GadgetAdmin, "has_module_permission", lambda self, request: False)
    tools = tool_definitions(super_client)
    visible = mentioned_models(tools)
    assert "library.gadget" not in visible
    assert "library.gadget" not in admin_index(superuser)
    assert visible == admin_index(superuser)
    assert "gadget" not in json.dumps({name: tool["inputSchema"] for name, tool in tools.items()})
    listed = call_tool(super_client, "list_models")["structuredContent"]["models"]
    assert {item["model"] for item in listed} == visible
