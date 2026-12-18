from datetime import UTC, datetime
from typing import Any

import pytest
from django.contrib.contenttypes.models import ContentType
from django.test import Client
from library.models import AuditEvent, Note

from django_mcp_admin.conf import DEFAULTS

from .conftest import McpCall, tool_definitions
from .test_tools import login

pytestmark = pytest.mark.django_db


@pytest.fixture
def notes(library_data: dict[str, Any]) -> dict[str, Any]:
    book = library_data["cheap"]
    author = library_data["ana"]
    on_book = Note.objects.create(target=book, text="Check the cover", priority=Note.Priority.HIGH)
    on_author = Note.objects.create(target=author, text="Fictitious bio", priority=Note.Priority.LOW)
    event = AuditEvent.objects.create(
        kind=AuditEvent.Kind.EXPORT, actor=author, happened_at=datetime(2026, 1, 2, tzinfo=UTC)
    )
    return {**library_data, "on_book": on_book, "on_author": on_author, "event": event}


def describe(client: Client, call_tool: McpCall, label: str) -> dict[str, Any]:
    result = call_tool(client, "describe_model", {"model": label})
    assert result["isError"] is False, result
    return result["structuredContent"]


def test_view_only_model_has_read_schema(client: Client, call_tool: McpCall, notes: dict[str, Any]) -> None:
    login(client, "view_auditevent", "view_author")
    data = describe(client, call_tool, "library.auditevent")
    assert "add_schema" not in data
    assert "change_schema" not in data
    props = data["read_schema"]["properties"]
    assert props["kind"]["title"] == "event kind"
    assert {"const": "export", "title": "Data export"} in props["kind"]["oneOf"]
    assert props["actor"]["x-related-model"] == "library.author"
    assert props["actor"]["description"].startswith("Who triggered the event.")
    assert props["happened_at"]["format"] == "date-time"
    assert props["happened_at"]["readOnly"] is True
    assert props["happened_at"]["x-readonly-reason"] == "You only have view permission."
    assert data["description"] == "An immutable audit trail entry, recorded by the application."
    assert data["verbose_name_plural"] == "audit events"
    assert data["ordering"] == ["-happened_at"]
    assert ["actor", "happened_at"] in data["unique_together"]
    assert data["search"] == [{"field": "actor__name", "lookup": "icontains", "label": "actor > name"}]
    assert data["search_help_text"] == "Search by the actor name."
    assert data["date_hierarchy_parameters"] == [
        "happened_at__year",
        "happened_at__month",
        "happened_at__day",
    ]
    assert "create_library_auditevent" in data["tools_unavailable"]


def test_get_object_matches_read_schema(client: Client, call_tool: McpCall, notes: dict[str, Any]) -> None:
    login(client, "view_auditevent")
    event = notes["event"]
    data = call_tool(client, "get_object", {"model": "library.auditevent", "pk": event.pk})[
        "structuredContent"
    ]
    assert data["fields"]["actor"] == {"pk": notes["ana"].pk, "str": "Ana Exemplo", "model": "library.author"}
    assert data["fields"]["kind"] == "export"


def test_output_schema_is_per_model(super_client: Client) -> None:
    tools = tool_definitions(super_client)
    branches = tools["get_object"]["outputSchema"]["allOf"]
    book = next(b for b in branches if b["if"]["properties"]["model"]["const"] == "library.book")
    fields = book["then"]["properties"]["fields"]["properties"]
    assert "`library.author`" in fields["author"]["description"]
    assert fields["author"]["$ref"] == "#/$defs/ref"
    assert fields["internal_code"]["readOnly"] is True
    assert fields["internal_code"]["description"] == "Read-only: Listed in the ModelAdmin `readonly_fields`."
    listing = tools["list_objects"]["outputSchema"]["allOf"]
    book = next(b for b in listing if b["if"]["properties"]["model"]["const"] == "library.book")
    row = book["then"]["properties"]["results"]["items"]["properties"]["fields"]["properties"]
    assert row["is_expensive"] == {"title": "Expensive", "anyOf": [{"type": "boolean"}, {"type": "null"}]}


def test_fk_shape_is_consistent(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    ref = {"pk": library_data["ana"].pk, "str": "Ana Exemplo", "model": "library.author"}
    book = library_data["cheap"]
    got = call_tool(super_client, "get_object", {"model": "library.book", "pk": book.pk})["structuredContent"]
    listed = call_tool(super_client, "list_objects", {"model": "library.book"})["structuredContent"]
    assert got["fields"]["author"] == ref
    assert listed["results"][0]["fields"]["author"] == ref


def test_generic_foreign_key(super_client: Client, call_tool: McpCall, notes: dict[str, Any]) -> None:
    note = notes["on_book"]
    got = call_tool(super_client, "get_object", {"model": "library.note", "pk": note.pk})["structuredContent"]
    assert got["fields"]["target"] == {"model": "library.book", "pk": notes["cheap"].pk, "str": "Alpha Book"}
    listed = call_tool(super_client, "list_objects", {"model": "library.note"})["structuredContent"]
    targets = [row["fields"]["target"]["model"] for row in listed["results"]]
    assert sorted(targets) == ["library.author", "library.book"]
    data = describe(super_client, call_tool, "library.note")
    target = data["read_schema"]["properties"]["target"]
    assert target["x-generic-relation"] == {
        "content_type_field": "content_type",
        "object_id_field": "object_id",
    }
    assert "generic relation `target`" in data["read_schema"]["properties"]["content_type"]["description"]


def test_content_type_filter_lists_present_models(
    super_client: Client, call_tool: McpCall, notes: dict[str, Any]
) -> None:
    data = describe(super_client, call_tool, "library.note")
    content_types = next(f for f in data["filters"] if "content_type__id__exact" in f["parameters"])
    labels = {choice["display"] for choice in content_types["choices"] if choice["filters"]}
    assert labels == {"library.book", "library.author"}
    assert ContentType.objects.count() > len(labels)


def test_columns_metadata(super_client: Client, call_tool: McpCall, notes: dict[str, Any]) -> None:
    columns = {c["name"]: c for c in describe(super_client, call_tool, "library.note")["columns"]}
    assert columns["is_urgent"] | {"schema": None} == {
        "name": "is_urgent",
        "label": "Urgent?",
        "field": "priority",
        "boolean": True,
        "sortable": True,
        "schema": None,
    }
    assert columns["priority"]["label"] == "priority"
    assert columns["priority"]["sortable"] is True
    assert columns["target"]["field"] == "target"
    book_columns = {c["name"]: c for c in describe(super_client, call_tool, "library.book")["columns"]}
    assert book_columns["chapter_count"]["label"] == "Chapters"
    assert book_columns["chapter_count"]["sortable"] is False
    assert book_columns["chapter_count"]["field"] is None
    listed = call_tool(super_client, "list_objects", {"model": "library.note"})["structuredContent"]
    assert listed["columns"][3] == {
        "name": "is_urgent",
        "label": "Urgent?",
        "field": "priority",
        "boolean": True,
        "sortable": True,
    }


def test_required_choice_drops_blank(super_client: Client, call_tool: McpCall) -> None:
    data = describe(super_client, call_tool, "library.note")
    priority = data["add_schema"]["properties"]["data"]["properties"]["priority"]
    assert [choice["const"] for choice in priority["oneOf"]] == ["low", "high"]


def test_action_description_is_interpolated(super_client: Client, call_tool: McpCall) -> None:
    actions = {
        a["name"]: a["description"] for a in describe(super_client, call_tool, "library.book")["actions"]
    }
    assert actions["archive"] == "Archive selected books"
    assert actions["delete_selected"] == "Delete selected books"


def test_autocomplete_unavailable_reason(client: Client, call_tool: McpCall, notes: dict[str, Any]) -> None:
    login(client, "view_auditevent", "add_book")
    tools = tool_definitions(client)
    assert "library.auditevent" not in tools["autocomplete"]["inputSchema"]["properties"]["model"]["enum"]
    assert "list_objects" in tools["autocomplete"]["description"]
    data = describe(client, call_tool, "library.auditevent")
    assert data["tools_unavailable"]["autocomplete"].startswith("Needs add or change permission")


@pytest.mark.parametrize("tool_mode_name", ["generic", "per_model"])
@pytest.mark.parametrize("output_schema", ["full", "compact"])
def test_output_schemas_document_fields(
    super_client: Client, settings, monkeypatch, tool_mode_name: str, output_schema: str
) -> None:
    monkeypatch.setitem(DEFAULTS, "TOOL_MODE", tool_mode_name)
    settings.DJANGO_MCP_ADMIN = {"OUTPUT_SCHEMA": output_schema}
    for tool in tool_definitions(super_client).values():
        summary = tool["outputSchema"].get("description", "")
        assert output_schema == "compact" or not summary
        for name, prop in tool["outputSchema"]["properties"].items():
            assert prop.get("description") or f"`{name}`" in summary, (tool["name"], name)


def test_model_without_docstring(super_client: Client, call_tool: McpCall) -> None:
    assert describe(super_client, call_tool, "library.author")["description"] == ""
