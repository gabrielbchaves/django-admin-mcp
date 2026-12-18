import json
from datetime import UTC, datetime
from typing import Any

import pytest
from django.test import Client
from library.models import AuditEvent, Note

from django_mcp_admin.conf import DEFAULTS

from .conftest import McpCall, post_mcp, tool_definitions
from .test_tools import login

pytestmark = [pytest.mark.django_db, pytest.mark.per_model]


@pytest.fixture
def notes(library_data: dict[str, Any]) -> dict[str, Any]:
    Note.objects.create(target=library_data["cheap"], text="Check the cover", priority=Note.Priority.HIGH)
    event = AuditEvent.objects.create(
        kind=AuditEvent.Kind.EXPORT, actor=library_data["ana"], happened_at=datetime(2026, 1, 2, tzinfo=UTC)
    )
    return {**library_data, "event": event}


def test_per_model_tool_set(super_client: Client) -> None:
    tools = tool_definitions(super_client)
    assert {"list_library_book", "get_library_book", "run_library_book_action"} <= set(tools)
    assert not {"describe_model", "list_objects", "get_object", "run_action"} & set(tools)
    assert {"list_models", "autocomplete", "delete_object", "get_object_history"} <= set(tools)


def test_list_input_schema_carries_admin_config(super_client: Client, notes: dict[str, Any]) -> None:
    tool = tool_definitions(super_client)["list_library_book"]
    props = tool["inputSchema"]["properties"]
    assert "title (icontains)" in props["search"]["description"]
    assert "author > name (icontains)" in props["search"]["description"]
    status = props["filters"]["properties"]["status__exact"]
    assert status["title"] == "status"
    assert {"const": "draft", "title": "Draft"} in status["oneOf"]
    assert props["filters"]["properties"]["published_at__year"]["type"] == "integer"
    ordering = props["ordering"]["items"]["enum"]
    assert {"price", "-price"} <= set(ordering)
    assert "is_expensive" not in ordering
    assert "prefix `-` for descending" in props["ordering"]["description"]
    assert "books" in tool["description"]
    assert "Default ordering: title." in tool["description"]


def test_list_output_schema_columns(super_client: Client, call_tool: McpCall, notes: dict[str, Any]) -> None:
    tool = tool_definitions(super_client)["list_library_note"]
    fields = tool["outputSchema"]["properties"]["results"]["items"]["properties"]["fields"]["properties"]
    assert fields["is_urgent"]["title"] == "Urgent?"
    assert "`content_type` (content type) and `object_id` (object id)" in fields["target"]["description"]
    assert "$defs" in tool["outputSchema"] or "$ref" not in json.dumps(tool["outputSchema"])
    result = call_tool(super_client, "list_library_note", {"filters": {"priority__exact": "high"}})
    assert result["structuredContent"]["count"] == 1
    assert result["structuredContent"]["results"][0]["fields"]["target"]["model"] == "library.book"


def test_get_output_schema_and_call(super_client: Client, call_tool: McpCall, notes: dict[str, Any]) -> None:
    tool = tool_definitions(super_client)["get_library_book"]
    schema = tool["outputSchema"]
    fields = schema["properties"]["fields"]["properties"]
    assert fields["author"]["$ref"] == "#/$defs/ref"
    assert fields["internal_code"]["description"] == "Read-only: Listed in the ModelAdmin `readonly_fields`."
    assert "chapters" in schema["properties"]["inlines"]["properties"]
    book = notes["cheap"]
    book.chapters.create(number=1, title="Opening")
    data = call_tool(super_client, "get_library_book", {"pk": book.pk})["structuredContent"]
    assert data["fields"]["author"]["model"] == "library.author"
    assert data["inlines"]["chapters"]["rows"][0]["fields"]["title"] == "Opening"


def test_create_description_lists_readonly(super_client: Client) -> None:
    tools = tool_definitions(super_client)
    description = tools["create_library_book"]["description"]
    assert "internal_code (Listed in the ModelAdmin `readonly_fields`)" in description


def test_run_action_enum(super_client: Client, call_tool: McpCall, notes: dict[str, Any]) -> None:
    tool = tool_definitions(super_client)["run_library_book_action"]
    options = tool["inputSchema"]["properties"]["action"]["oneOf"]
    assert {"const": "archive", "title": "Archive selected books"} in options
    result = call_tool(
        super_client, "run_library_book_action", {"action": "archive", "pks": [notes["cheap"].pk]}
    )
    assert result["structuredContent"]["status"] == "done"


def test_view_only_model_tools(client: Client, call_tool: McpCall, notes: dict[str, Any]) -> None:
    login(client, "view_auditevent")
    tools = tool_definitions(client)
    assert {"list_library_auditevent", "get_library_auditevent"} <= set(tools)
    assert "create_library_auditevent" not in tools
    get_tool = tools["get_library_auditevent"]
    assert "An immutable audit trail entry" in get_tool["description"]
    assert "Unique: actor, happened_at." in get_tool["description"]
    kind = get_tool["outputSchema"]["properties"]["fields"]["properties"]["kind"]
    assert {"const": "export", "title": "Data export"} in kind["oneOf"]
    data = call_tool(client, "get_library_auditevent", {"pk": notes["event"].pk})["structuredContent"]
    assert data["fields"]["kind"] == "export"


def test_tools_list_size(super_client: Client, notes: dict[str, Any], monkeypatch: Any) -> None:
    per_model = len(post_mcp(super_client, "tools/list").content)
    monkeypatch.setitem(DEFAULTS, "TOOL_MODE", "generic")
    generic = len(post_mcp(super_client, "tools/list").content)
    print(f"tools/list bytes: per_model={per_model} generic={generic}")  # noqa: T201
    assert per_model < 200_000


def test_auto_mode_falls_back_to_generic(super_client: Client, settings: Any, monkeypatch: Any) -> None:
    monkeypatch.setitem(DEFAULTS, "TOOL_MODE", "auto")
    assert "list_library_book" in tool_definitions(super_client)
    settings.DJANGO_MCP_ADMIN = {"MAX_TOOLS_LIST_BYTES": 1000}
    tools = tool_definitions(super_client)
    assert "list_library_book" not in tools
    assert "list_objects" in tools
