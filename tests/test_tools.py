from decimal import Decimal
from typing import Any

import pytest
from django.contrib.admin.models import ADDITION, CHANGE, DELETION, LogEntry
from django.contrib.auth.models import User
from django.test import Client
from library.models import Author, Book, Review

from .conftest import McpCall, make_staff, post_mcp

pytestmark = pytest.mark.django_db


def tool_names(client: Client, url: str = "/admin/mcp") -> set[str]:
    return {tool["name"] for tool in post_mcp(client, "tools/list", url=url).json()["result"]["tools"]}


def login(client: Client, *codenames: str) -> User:
    user = make_staff("staffer", *codenames)
    client.force_login(user)
    return user


def test_superuser_gets_every_tool(super_client: Client) -> None:
    tools = post_mcp(super_client, "tools/list").json()["result"]["tools"]
    assert {tool["name"] for tool in tools} == {
        "list_models",
        "describe_model",
        "list_objects",
        "get_object",
        "get_object_history",
        "create_object",
        "update_object",
        "delete_object",
        "run_action",
    }
    create = next(tool for tool in tools if tool["name"] == "create_object")
    assert "library.book" in create["inputSchema"]["properties"]["model"]["enum"]
    assert create["annotations"]["readOnlyHint"] is False


def test_staff_without_permissions_sees_only_list_models(client: Client, call_tool: McpCall) -> None:
    login(client)
    assert tool_names(client) == {"list_models"}
    assert call_tool(client, "list_models")["structuredContent"] == {"models": []}


def test_tools_and_models_follow_permissions(client: Client, call_tool: McpCall) -> None:
    login(client, "view_book", "add_author")
    assert tool_names(client) == {
        "list_models",
        "describe_model",
        "list_objects",
        "get_object",
        "get_object_history",
        "create_object",
        "run_action",
    }
    tools = post_mcp(client, "tools/list").json()["result"]["tools"]
    schema = {
        tool["name"]: tool["inputSchema"]["properties"]["model"]["enum"]
        for tool in tools
        if tool["name"] != "list_models"
    }
    assert schema["list_objects"] == ["library.book"]
    assert schema["create_object"] == ["library.author"]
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
    response = post_mcp(
        client, "tools/call", {"name": "delete_object", "arguments": {"model": "library.book", "pk": 1}}
    )
    assert response.json()["error"]["code"] == -32602
    assert Book.objects.count() == 3


def test_view_only_user_cannot_create_on_viewable_model(client: Client, call_tool: McpCall) -> None:
    login(client, "view_book", "add_author")
    result = call_tool(client, "create_object", {"model": "library.book", "data": {"title": "Nope"}})
    assert result["isError"] is True
    assert not Book.objects.filter(title="Nope").exists()


def test_describe_model(super_client: Client, call_tool: McpCall, library_data: dict[str, Any]) -> None:
    result = call_tool(super_client, "describe_model", {"model": "library.book"})["structuredContent"]
    assert result["list_display"] == ["title", "author", "status", "price", "is_expensive"]
    assert result["sortable_columns"] == ["title", "author", "status", "price"]
    assert result["search_fields"] == ["title", "author__name"]
    assert result["readonly_fields"] == ["internal_code"]
    assert {a["name"] for a in result["actions"]} == {"delete_selected", "mark_published", "export_report"}
    status_filter = next(f for f in result["filters"] if f["title"] == "status")
    assert {"display": "Draft", "filters": {"status__exact": "draft"}} in status_filter["choices"]
    fields = {f["name"]: f for f in result["add_form_fields"]}
    assert "internal_code" not in fields
    assert fields["author"]["related_model"] == "library.author"
    assert fields["tags"]["multiple"] is True
    assert {"value": "published", "label": "Published"} in fields["status"]["choices"]
    assert fields["title"]["max_length"] == 200


def test_describe_model_requires_view(client: Client, call_tool: McpCall) -> None:
    login(client, "add_author", "view_book")
    result = call_tool(client, "describe_model", {"model": "library.author"})
    assert result["isError"] is True


def test_list_objects(super_client: Client, call_tool: McpCall, library_data: dict[str, Any]) -> None:
    result = call_tool(super_client, "list_objects", {"model": "library.book"})
    data = result["structuredContent"]
    assert result["isError"] is False
    assert data["count"] == 3
    assert [row["str"] for row in data["results"]] == ["Alpha Book", "Beta Book", "Gamma Book"]
    beta = data["results"][1]["fields"]
    assert beta == {
        "title": "Beta Book",
        "author": {"pk": library_data["bruno"].pk, "str": "Bruno Ficticio"},
        "status": "published",
        "price": "150.00",
        "is_expensive": True,
    }


def test_list_objects_search_filter_order_page(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    search = call_tool(super_client, "list_objects", {"model": "library.book", "search": "Ana"})[
        "structuredContent"
    ]
    assert search["count"] == 2
    assert search["total_count"] == 3

    filtered = call_tool(
        super_client, "list_objects", {"model": "library.book", "filters": {"status__exact": "published"}}
    )["structuredContent"]
    assert [row["str"] for row in filtered["results"]] == ["Beta Book"]

    ordered = call_tool(
        super_client,
        "list_objects",
        {"model": "library.book", "ordering": ["-price"], "page_size": 2, "page": 2},
    )["structuredContent"]
    assert ordered["num_pages"] == 2
    assert [row["str"] for row in ordered["results"]] == ["Gamma Book"]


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
    settings.DJANGO_ADMIN_MCP = {"MAX_PAGE_SIZE": 1}
    result = call_tool(super_client, "list_objects", {"model": "library.book", "page_size": 50})
    assert result["structuredContent"]["page_size"] == 1
    result = call_tool(
        super_client, "list_objects", {"model": "auth.user", "filters": {"is_staff__exact": True}}
    )
    assert result["structuredContent"]["count"] == 1


def test_get_object(super_client: Client, call_tool: McpCall, library_data: dict[str, Any]) -> None:
    book = library_data["cheap"]
    data = call_tool(super_client, "get_object", {"model": "library.book", "pk": book.pk})[
        "structuredContent"
    ]
    assert data["str"] == "Alpha Book"
    assert data["fields"]["author"] == library_data["ana"].pk
    assert data["fields"]["tags"] == [library_data["fiction"].pk]
    assert data["fields"]["price"] == "10.00"
    assert data["fields"]["internal_code"] == ""
    assert data["permissions"] == {"change": True, "delete": True}


def test_get_object_missing(super_client: Client, call_tool: McpCall, library_data: dict[str, Any]) -> None:
    for pk in (9999, "abc"):
        result = call_tool(super_client, "get_object", {"model": "library.book", "pk": pk})
        assert result["isError"] is True


def test_missing_arguments(super_client: Client, call_tool: McpCall) -> None:
    result = call_tool(super_client, "get_object", {"model": "library.book"})
    assert "Missing required arguments: pk" in result["structuredContent"]["error"]


def test_create_object_logs_addition(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    result = call_tool(
        super_client,
        "create_object",
        {
            "model": "library.book",
            "data": {
                "title": "Delta Book",
                "author": library_data["bruno"].pk,
                "tags": [library_data["fiction"].pk],
                "status": "draft",
                "price": "19.90",
                "published_at": "2026-01-02T03:04:05",
            },
        },
    )
    assert result["isError"] is False, result
    book = Book.objects.get(title="Delta Book")
    assert result["structuredContent"]["pk"] == book.pk
    assert book.created_by is not None
    assert book.created_by.username == "root"
    assert list(book.tags.all()) == [library_data["fiction"]]
    assert book.published_at is not None
    assert book.published_at.year == 2026
    entry = LogEntry.objects.get(object_id=str(book.pk))
    assert entry.action_flag == ADDITION


def test_create_object_validation_errors(super_client: Client, call_tool: McpCall) -> None:
    result = call_tool(super_client, "create_object", {"model": "library.book", "data": {"title": ""}})
    assert result["isError"] is True
    assert set(result["structuredContent"]["details"]) >= {"title", "author"}
    assert not LogEntry.objects.exists()


def test_create_object_rejects_readonly_fields(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    result = call_tool(
        super_client,
        "create_object",
        {
            "model": "library.book",
            "data": {"title": "X", "author": library_data["ana"].pk, "internal_code": "Z"},
        },
    )
    assert result["isError"] is True
    assert "internal_code" in result["structuredContent"]["error"]


def test_create_user_through_user_admin_add_form(super_client: Client, call_tool: McpCall) -> None:
    result = call_tool(
        super_client,
        "create_object",
        {
            "model": "auth.user",
            "data": {"username": "newbie", "password1": "Fict1t10us-pass!", "password2": "Fict1t10us-pass!"},
        },
    )
    assert result["isError"] is False, result
    assert User.objects.get(username="newbie").check_password("Fict1t10us-pass!")


def test_update_object_partial(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    book = library_data["cheap"]
    book.published_at = "2025-05-05T10:00:00Z"
    book.save()
    result = call_tool(
        super_client, "update_object", {"model": "library.book", "pk": book.pk, "data": {"price": "12.50"}}
    )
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


def test_update_object_split_datetime_list(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    book = library_data["cheap"]
    result = call_tool(
        super_client,
        "update_object",
        {
            "model": "library.book",
            "pk": book.pk,
            "data": {"published_at": ["2026-03-04", "05:06:07"], "tags": []},
        },
    )
    assert result["isError"] is False, result
    book.refresh_from_db()
    assert book.published_at is not None
    assert book.published_at.month == 3
    assert not book.tags.exists()


def test_update_object_invalid(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    result = call_tool(
        super_client,
        "update_object",
        {"model": "library.book", "pk": library_data["cheap"].pk, "data": {"price": "abc"}},
    )
    assert result["isError"] is True
    assert "price" in result["structuredContent"]["details"]


def test_update_requires_change_permission(
    client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    login(client, "change_author", "view_book")
    result = call_tool(
        client,
        "update_object",
        {"model": "library.book", "pk": library_data["cheap"].pk, "data": {"title": "Hacked"}},
    )
    assert result["isError"] is True
    assert Book.objects.filter(title="Hacked").count() == 0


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


def test_run_action(super_client: Client, call_tool: McpCall, library_data: dict[str, Any]) -> None:
    pks = [library_data["cheap"].pk, library_data["reviewed"].pk]
    result = call_tool(
        super_client, "run_action", {"model": "library.book", "action": "mark_published", "pks": pks}
    )
    assert result["isError"] is False, result
    assert result["structuredContent"]["messages"] == [{"level": "success", "message": "2 books published."}]
    assert Book.objects.filter(status="published").count() == 3


def test_run_delete_selected(super_client: Client, call_tool: McpCall, library_data: dict[str, Any]) -> None:
    result = call_tool(
        super_client,
        "run_action",
        {"model": "library.book", "action": "delete_selected", "pks": [library_data["cheap"].pk]},
    )
    assert result["isError"] is False, result
    assert not Book.objects.filter(pk=library_data["cheap"].pk).exists()
    assert LogEntry.objects.filter(action_flag=DELETION).count() == 1


def test_run_delete_selected_protected(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    result = call_tool(
        super_client,
        "run_action",
        {"model": "library.book", "action": "delete_selected", "pks": [library_data["reviewed"].pk]},
    )
    assert result["isError"] is True
    assert Review.objects.exists()


def test_run_action_returning_a_page(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    result = call_tool(
        super_client,
        "run_action",
        {"model": "library.book", "action": "export_report", "pks": [library_data["cheap"].pk]},
    )
    assert result["isError"] is True
    assert result["structuredContent"]["details"]["status_code"] == 200


def test_run_action_filters_by_permission(
    client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    login(client, "view_book", "delete_book")
    result = call_tool(
        client,
        "run_action",
        {"model": "library.book", "action": "mark_published", "pks": [library_data["cheap"].pk]},
    )
    assert result["isError"] is True
    assert "Unknown action" in result["structuredContent"]["error"]


def test_run_action_without_matching_objects(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    result = call_tool(
        super_client, "run_action", {"model": "library.book", "action": "mark_published", "pks": [9999]}
    )
    assert result["isError"] is True


def test_object_history(super_client: Client, call_tool: McpCall, library_data: dict[str, Any]) -> None:
    book = library_data["cheap"]
    call_tool(
        super_client, "update_object", {"model": "library.book", "pk": book.pk, "data": {"title": "Alpha 2"}}
    )
    history = call_tool(super_client, "get_object_history", {"model": "library.book", "pk": book.pk})
    entries = history["structuredContent"]["history"]
    assert len(entries) == 1
    assert entries[0]["action"] == "change"
    assert entries[0]["user"] == "root"


def test_custom_admin_site(super_client: Client, call_tool: McpCall, library_data: dict[str, Any]) -> None:
    models = call_tool(super_client, "list_models", url="/restricted-admin/mcp")["structuredContent"][
        "models"
    ]
    assert [m["model"] for m in models] == ["library.author"]
    result = call_tool(
        super_client, "get_object", {"model": "library.book", "pk": 1}, url="/restricted-admin/mcp"
    )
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
