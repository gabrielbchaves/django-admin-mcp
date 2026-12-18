from decimal import Decimal
from typing import Any

import pytest
from django.contrib.admin.models import ADDITION, CHANGE, DELETION, LogEntry
from django.contrib.auth.models import User
from django.test import Client
from jsonschema import Draft202012Validator
from library.models import Author, Book

from .conftest import McpCall, make_staff, post_mcp, tool_definitions

pytestmark = pytest.mark.django_db

READ_TOOLS = {"list_models", "describe_model", "list_objects", "get_object", "get_object_history"}


def login(client: Client, *codenames: str) -> User:
    user = make_staff("staffer", *codenames)
    client.force_login(user)
    return user


def test_superuser_tool_list(super_client: Client) -> None:
    tools = tool_definitions(super_client)
    assert READ_TOOLS | {
        "autocomplete",
        "delete_object",
        "run_action",
        "change_password",
        "create_library_book",
        "update_library_book",
        "bulk_edit_library_book",
        "create_auth_user",
    } <= set(tools)
    assert "bulk_edit_library_author" not in tools
    for tool in tools.values():
        Draft202012Validator.check_schema(tool["inputSchema"])
        Draft202012Validator.check_schema(tool["outputSchema"])
        assert tool["inputSchema"]["type"] == "object"

    assert tools["delete_object"]["annotations"]["destructiveHint"] is True
    assert tools["list_objects"]["annotations"]["readOnlyHint"] is True


def test_staff_without_permissions_sees_only_list_models(client: Client, call_tool: McpCall) -> None:
    login(client)
    assert set(tool_definitions(client)) == {"list_models"}
    assert call_tool(client, "list_models")["structuredContent"] == {"models": []}


def test_view_only_user_gets_read_path(
    client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    login(client, "view_book")
    tools = tool_definitions(client)
    assert set(tools) == READ_TOOLS | {"run_action"}
    assert tools["list_objects"]["inputSchema"]["properties"]["model"]["enum"] == ["library.book"]
    book = library_data["cheap"]
    result = call_tool(client, "get_object", {"model": "library.book", "pk": book.pk})
    assert result["structuredContent"]["permissions"] == {"change": False, "delete": False}
    assert result["structuredContent"]["inlines"] == {}
    actions = call_tool(client, "describe_model", {"model": "library.book"})["structuredContent"]["actions"]
    assert [a["name"] for a in actions] == ["export_report"]
    assert (
        "change_schema"
        not in call_tool(client, "describe_model", {"model": "library.book"})["structuredContent"]
    )


def test_tools_follow_permissions(client: Client, call_tool: McpCall) -> None:
    login(client, "view_book", "add_author")
    tools = tool_definitions(client)
    assert set(tools) == READ_TOOLS | {"run_action", "autocomplete", "create_library_author"}
    models = call_tool(client, "list_models")["structuredContent"]["models"]
    assert {m["model"]: m["permissions"] for m in models} == {
        "library.author": {"add": True, "change": False, "delete": False, "view": False},
        "library.book": {"add": False, "change": False, "delete": False, "view": True},
    }


def test_denied_model_is_unknown(client: Client, call_tool: McpCall, library_data: dict[str, Any]) -> None:
    login(client, "view_book")
    result = call_tool(client, "get_object", {"model": "library.review", "pk": 1})
    assert result["isError"] is True
    assert "Unknown model" in result["structuredContent"]["error"]


def test_tool_not_granted_is_rejected(client: Client, library_data: dict[str, Any]) -> None:
    login(client, "view_book")
    for name, arguments in [
        ("delete_object", {"model": "library.book", "pk": 1}),
        ("update_library_book", {"pk": 1, "data": {"title": "x"}}),
        ("create_library_book", {"data": {}}),
    ]:
        response = post_mcp(client, "tools/call", {"name": name, "arguments": arguments})
        assert response.json()["error"]["code"] == -32602

    assert Book.objects.count() == 3


def test_describe_model(super_client: Client, call_tool: McpCall, library_data: dict[str, Any]) -> None:
    result = call_tool(super_client, "describe_model", {"model": "library.book"})["structuredContent"]
    assert result["list_display"] == ["title", "author", "status", "price", "is_expensive", "chapter_count"]
    assert result["list_editable"] == ["status", "price"]
    assert result["sortable_columns"] == ["title", "author", "status", "price"]
    assert result["search_fields"] == ["title", "author__name"]
    assert result["readonly_fields"] == ["internal_code"]
    assert result["date_hierarchy"] == "published_at"
    assert result["autocomplete_fields"] == ["author"]
    assert result["prepopulated_fields"] == {"slug": ["title"]}
    assert result["save_as"] is True
    assert {a["name"] for a in result["actions"]} == {
        "delete_selected",
        "mark_published",
        "export_report",
        "apply_discount",
        "archive",
    }
    assert set(result["tools"]) == {"create_library_book", "update_library_book", "bulk_edit_library_book"}
    status_filter = next(f for f in result["filters"] if f["title"] == "status")
    assert {"display": "Draft", "filters": {"status__exact": "draft"}} in status_filter["choices"]
    data = result["add_schema"]["properties"]["data"]
    assert "internal_code" not in data["properties"]
    assert "chapters" in result["add_schema"]["properties"]["inlines"]["properties"]
    assert "save_as_new" in result["change_schema"]["properties"]


def test_describe_model_requires_view(client: Client, call_tool: McpCall) -> None:
    login(client, "add_author", "view_book")
    result = call_tool(client, "describe_model", {"model": "library.author"})
    assert result["isError"] is True


def test_list_objects(super_client: Client, call_tool: McpCall, library_data: dict[str, Any]) -> None:
    result = call_tool(super_client, "list_objects", {"model": "library.book"})
    data = result["structuredContent"]
    assert data["count"] == 3
    assert [row["str"] for row in data["results"]] == ["Alpha Book", "Beta Book", "Gamma Book"]
    assert data["results"][1]["fields"] == {
        "title": "Beta Book",
        "author": {"pk": library_data["bruno"].pk, "str": "Bruno Ficticio", "model": "library.author"},
        "status": "published",
        "price": "150.00",
        "is_expensive": True,
        "chapter_count": 0,
    }


def test_list_objects_search_filter_order_page(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    search = call_tool(super_client, "list_objects", {"model": "library.book", "search": "Ana"})
    assert search["structuredContent"]["count"] == 2
    assert search["structuredContent"]["total_count"] == 3

    filtered = call_tool(
        super_client, "list_objects", {"model": "library.book", "filters": {"status__exact": "published"}}
    )
    assert [row["str"] for row in filtered["structuredContent"]["results"]] == ["Beta Book"]

    ordered = call_tool(
        super_client,
        "list_objects",
        {"model": "library.book", "ordering": ["-price"], "page_size": 2, "page": 2},
    )["structuredContent"]
    assert ordered["num_pages"] == 2
    assert [row["str"] for row in ordered["results"]] == ["Gamma Book"]


def test_list_objects_date_hierarchy(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    Book.objects.filter(pk=library_data["pricey"].pk).update(published_at="2026-04-01T10:00:00Z")
    result = call_tool(
        super_client,
        "list_objects",
        {"model": "library.book", "filters": {"published_at__year": 2026, "published_at__month": 4}},
    )
    assert [row["str"] for row in result["structuredContent"]["results"]] == ["Beta Book"]


@pytest.mark.parametrize(
    "arguments",
    [
        {"filters": {"author__books__reviews__rating": "5"}},
        {"filters": {"p": "2"}},
        {"filters": {"nonsense__exact": "1"}},
        {"ordering": ["internal_code"]},
        {"page": "x"},
        {"bogus": 1},
    ],
)
def test_list_objects_rejects_what_the_admin_rejects(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any], arguments: dict[str, Any]
) -> None:
    result = call_tool(super_client, "list_objects", {"model": "library.book", **arguments})
    assert result["isError"] is True


def test_list_objects_bool_filter_and_page_size_cap(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any], settings
) -> None:
    settings.DJANGO_MCP_ADMIN = {"MAX_PAGE_SIZE": 1}
    result = call_tool(super_client, "list_objects", {"model": "library.book", "page_size": 50})
    assert result["structuredContent"]["page_size"] == 1
    result = call_tool(
        super_client, "list_objects", {"model": "auth.user", "filters": {"is_staff__exact": True}}
    )
    assert result["structuredContent"]["count"] == 1


def test_get_object(super_client: Client, call_tool: McpCall, library_data: dict[str, Any]) -> None:
    book = library_data["cheap"]
    book.chapters.create(number=1, title="Opening")
    data = call_tool(super_client, "get_object", {"model": "library.book", "pk": book.pk})[
        "structuredContent"
    ]
    assert data["str"] == "Alpha Book"
    assert data["fields"]["author"] == {
        "pk": library_data["ana"].pk,
        "str": "Ana Exemplo",
        "model": "library.author",
    }
    assert data["fields"]["tags"] == [
        {"pk": library_data["fiction"].pk, "str": "fiction", "model": "library.tag"}
    ]
    assert data["fields"]["price"] == "10.00"
    assert data["fields"]["internal_code"] == ""
    assert data["permissions"] == {"change": True, "delete": True}
    assert data["view_on_site"].startswith("/admin/r/")
    rows = data["inlines"]["chapters"]["rows"]
    assert rows == [{"pk": rows[0]["pk"], "str": "1. Opening", "fields": {"number": 1, "title": "Opening"}}]


def test_get_object_missing(super_client: Client, call_tool: McpCall, library_data: dict[str, Any]) -> None:
    for pk in (9999, "abc"):
        result = call_tool(super_client, "get_object", {"model": "library.book", "pk": pk})
        assert result["isError"] is True


def test_missing_arguments(super_client: Client, call_tool: McpCall) -> None:
    result = call_tool(super_client, "get_object", {"model": "library.book"})
    assert "Missing required arguments: pk" in result["structuredContent"]["error"]


def test_create_logs_addition(super_client: Client, call_tool: McpCall, library_data: dict[str, Any]) -> None:
    result = call_tool(
        super_client,
        "create_library_book",
        {
            "data": {
                "title": "Delta Book",
                "author": library_data["bruno"].pk,
                "tags": [library_data["fiction"].pk],
                "price": "19.90",
                "published_at": "2026-01-02T03:04:05",
            },
        },
    )
    assert result["isError"] is False, result
    book = Book.objects.get(title="Delta Book")
    assert result["structuredContent"]["pk"] == book.pk
    assert result["structuredContent"]["created"] is True
    assert book.created_by is not None
    assert book.created_by.username == "root"
    assert book.slug == "delta-book"
    assert book.status == "draft"
    assert list(book.tags.all()) == [library_data["fiction"]]
    assert book.published_at is not None
    assert book.published_at.year == 2026
    assert LogEntry.objects.get(object_id=str(book.pk)).action_flag == ADDITION


def test_create_validation_errors(super_client: Client, call_tool: McpCall) -> None:
    result = call_tool(super_client, "create_library_book", {"data": {"title": ""}})
    assert result["isError"] is True
    assert set(result["structuredContent"]["details"]["form"]) >= {"title", "author"}
    assert not LogEntry.objects.exists()


def test_create_rejects_readonly_fields(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    result = call_tool(
        super_client,
        "create_library_book",
        {"data": {"title": "X", "author": library_data["ana"].pk, "internal_code": "Z"}},
    )
    assert result["isError"] is True
    assert "internal_code" in result["structuredContent"]["error"]


def test_create_user_through_user_admin_add_form(super_client: Client, call_tool: McpCall) -> None:
    password = "Fict1t10us-pass!"  # noqa: S105
    result = call_tool(
        super_client,
        "create_auth_user",
        {"data": {"username": "newbie", "password1": password, "password2": password}},
    )
    assert result["isError"] is False, result
    assert User.objects.get(username="newbie").check_password(password)


def test_update_partial(super_client: Client, call_tool: McpCall, library_data: dict[str, Any]) -> None:
    book = library_data["cheap"]
    book.published_at = "2025-05-05T10:00:00Z"
    book.save()
    result = call_tool(super_client, "update_library_book", {"pk": book.pk, "data": {"price": "12.50"}})
    assert result["isError"] is False, result
    assert result["structuredContent"]["changed_fields"] == ["price"]
    book.refresh_from_db()
    assert book.price == Decimal("12.50")
    assert book.title == "Alpha Book"
    assert list(book.tags.all()) == [library_data["fiction"]]
    assert book.published_at is not None
    entry = LogEntry.objects.get(object_id=str(book.pk))
    assert entry.action_flag == CHANGE
    assert "Price" in entry.get_change_message()


def test_update_split_datetime_list(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    book = library_data["cheap"]
    result = call_tool(
        super_client,
        "update_library_book",
        {"pk": book.pk, "data": {"published_at": ["2026-03-04", "05:06:07"], "tags": []}},
    )
    assert result["isError"] is False, result
    book.refresh_from_db()
    assert book.published_at is not None
    assert book.published_at.month == 3
    assert not book.tags.exists()


def test_update_invalid(super_client: Client, call_tool: McpCall, library_data: dict[str, Any]) -> None:
    result = call_tool(
        super_client, "update_library_book", {"pk": library_data["cheap"].pk, "data": {"price": "abc"}}
    )
    assert result["isError"] is True
    assert "price" in result["structuredContent"]["details"]["form"]


def test_update_requires_change_permission_on_object(
    client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    login(client, "change_author", "view_book")
    result = call_tool(client, "update_library_author", {"pk": 9999, "data": {"name": "Hacked"}})
    assert result["isError"] is True
    assert not Author.objects.filter(name="Hacked").exists()


def test_delete_object_logs_deletion(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    book = library_data["cheap"]
    result = call_tool(super_client, "delete_object", {"model": "library.book", "pk": book.pk})
    assert result["isError"] is False, result
    assert result["structuredContent"]["deleted"]["books"] == 1
    assert not Book.objects.filter(pk=book.pk).exists()
    assert LogEntry.objects.get(object_id=str(book.pk)).action_flag == DELETION


def test_delete_object_protected(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    result = call_tool(
        super_client, "delete_object", {"model": "library.book", "pk": library_data["reviewed"].pk}
    )
    assert result["isError"] is True
    assert result["structuredContent"]["details"]["protected"]
    assert Book.objects.filter(pk=library_data["reviewed"].pk).exists()


def test_delete_object_needs_related_permissions(
    client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    login(client, "delete_author", "view_author")
    result = call_tool(client, "delete_object", {"model": "library.author", "pk": library_data["bruno"].pk})
    assert result["isError"] is True
    assert result["structuredContent"]["details"]["missing_permissions"] == ["book"]
    assert Author.objects.filter(pk=library_data["bruno"].pk).exists()


def test_object_history(super_client: Client, call_tool: McpCall, library_data: dict[str, Any]) -> None:
    book = library_data["cheap"]
    call_tool(super_client, "update_library_book", {"pk": book.pk, "data": {"title": "Alpha 2"}})
    history = call_tool(super_client, "get_object_history", {"model": "library.book", "pk": book.pk})
    entries = history["structuredContent"]["history"]
    assert len(entries) == 1
    assert entries[0]["action"] == "change"
    assert entries[0]["user"] == "root"


def test_custom_admin_site(super_client: Client, call_tool: McpCall, library_data: dict[str, Any]) -> None:
    url = "/restricted-admin/mcp"
    models = call_tool(super_client, "list_models", url=url)["structuredContent"]["models"]
    assert [m["model"] for m in models] == ["library.author"]
    result = call_tool(super_client, "get_object", {"model": "library.book", "pk": 1}, url=url)
    assert result["isError"] is True


def test_unexpected_errors_are_hidden(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any], monkeypatch
) -> None:
    def boom(*args: Any, **kwargs: Any) -> None:
        msg = "secret detail"
        raise RuntimeError(msg)

    monkeypatch.setattr("library.admin.BookAdmin.get_object", boom)
    result = call_tool(super_client, "get_object", {"model": "library.book", "pk": 1})
    assert result["isError"] is True
    assert "secret" not in result["content"][0]["text"]
