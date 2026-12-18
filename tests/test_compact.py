import json
from typing import Any

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import ImproperlyConfigured
from django.test import Client
from jsonschema import Draft202012Validator

from django_mcp_admin.conf import DEFAULTS
from django_mcp_admin.outputs import without_descriptions
from django_mcp_admin.protocol import INVALID_PARAMS, decode_cursor, encode_cursor
from django_mcp_admin.serialization import dump_json

from .conftest import McpCall, post_mcp, tool_definitions

pytestmark = [pytest.mark.django_db, pytest.mark.per_model]

V020_PER_MODEL_BYTES = 173_032
V020_GENERIC_BYTES = 93_577
DOCUMENTATION = (
    "title",
    "description",
    "readOnly",
    "const",
)


def definitions(client: Client, settings: Any, output_schema: str) -> dict[str, Any]:
    settings.DJANGO_MCP_ADMIN = {"OUTPUT_SCHEMA": output_schema}
    return tool_definitions(client)


def size(tools: dict[str, Any], *keys: str) -> int:
    return sum(len(dump_json({key: tool[key] for key in keys or tool}).encode()) for tool in tools.values())


def model_fields(tool: dict[str, Any]) -> dict[str, Any]:
    properties = tool["outputSchema"]["properties"]
    if "results" in properties:
        return {"fields": properties["results"]["items"]["properties"]["fields"]["properties"]}

    inlines = {
        prefix: inline["properties"]["rows"]["items"]["properties"]["fields"]["properties"]
        for prefix, inline in properties["inlines"].get("properties", {}).items()
    }
    return {"fields": properties["fields"]["properties"], **inlines}


def documentation(node: Any) -> list[Any]:
    if isinstance(node, list):
        return [item for child in node for item in documentation(child)]

    if not isinstance(node, dict):
        return []

    found = [(key, json.dumps(node[key], sort_keys=True)) for key in DOCUMENTATION if key in node]
    return found + [item for child in node.values() for item in documentation(child)]


def per_model_reads(tools: dict[str, Any]) -> list[str]:
    return [
        name
        for name in tools
        if name.startswith(("list_", "get_")) and name not in {"list_models", "get_object_history"}
    ]


def test_per_model_size_budget(super_client: Client, settings) -> None:
    full = definitions(super_client, settings, "full")
    compact = definitions(super_client, settings, "compact")
    bare = definitions(super_client, settings, "none")
    assert size(bare) <= 82_000
    assert size(bare) <= V020_PER_MODEL_BYTES * 0.48
    assert size(compact) <= 145_000
    assert size(compact) <= V020_PER_MODEL_BYTES * 0.84
    assert size(compact, "outputSchema") <= size(full, "outputSchema") * 0.72
    assert size(compact, "name", "description", "inputSchema") <= 64_000


def test_generic_size_budget(super_client: Client, settings, monkeypatch) -> None:
    monkeypatch.setitem(DEFAULTS, "TOOL_MODE", "generic")
    assert size(definitions(super_client, settings, "compact")) <= V020_GENERIC_BYTES * 0.97
    assert size(definitions(super_client, settings, "none")) <= 43_000


@pytest.mark.default_output
def test_default_publishes_no_output_schema(super_client: Client, settings) -> None:
    assert DEFAULTS["OUTPUT_SCHEMA"] == "none"
    tools = tool_definitions(super_client)
    assert not any("outputSchema" in tool for tool in tools.values())
    assert "Returns `pk`, `str`, `inlines` and `fields`" in tools["get_library_book"]["description"]
    assert tools == definitions(super_client, settings, "none")


def test_compact_keeps_inputs_and_descriptions(super_client: Client, settings) -> None:
    full = definitions(super_client, settings, "full")
    compact = definitions(super_client, settings, "compact")
    assert set(full) == set(compact)
    for name, tool in full.items():
        assert compact[name]["inputSchema"] == tool["inputSchema"], name
        assert compact[name]["description"] == tool["description"], name
        assert compact[name]["annotations"] == tool["annotations"], name


def test_compact_keeps_model_documentation(super_client: Client, settings) -> None:
    full = definitions(super_client, settings, "full")
    compact = definitions(super_client, settings, "compact")
    reads = per_model_reads(full)
    assert len(reads) >= 16
    for name in reads:
        assert model_fields(compact[name]) == model_fields(full[name]), name
        assert documentation(model_fields(compact[name])), name


def test_compact_keeps_output_structure(super_client: Client, settings) -> None:
    full = definitions(super_client, settings, "full")
    compact = definitions(super_client, settings, "compact")
    for name, tool in full.items():
        Draft202012Validator.check_schema(compact[name]["outputSchema"])
        if name.startswith("get_") and name != "get_object_history":
            continue

        expected = without_descriptions(tool["outputSchema"])
        actual = without_descriptions(compact[name]["outputSchema"])
        assert actual == expected, name


def test_compact_context_of_a_model(super_client: Client) -> None:
    tools = tool_definitions(super_client)
    book = model_fields(tools["get_library_book"])
    assert book["fields"]["author"]["description"] == "Reference to a `library.author` (author)."
    assert book["fields"]["author"]["$ref"] == "#/$defs/ref"
    assert {"const": "published", "title": "Published"} in book["fields"]["status"]["oneOf"]
    assert book["fields"]["internal_code"]["description"].startswith("Read-only: Listed in the ModelAdmin")
    assert book["chapters"]["number"]["title"] == "number"
    ref = tools["get_library_book"]["outputSchema"]["$defs"]["ref"]
    assert set(ref["properties"]) == {"pk", "str", "model"}
    assert ref["description"]
    note = model_fields(tools["list_library_note"])["fields"]
    assert note["is_urgent"]["title"] == "Urgent?"
    assert "`content_type` (content type)" in note["target"]["description"]
    gadget = tools["create_library_gadget"]["inputSchema"]["properties"]["data"]["properties"]
    assert gadget["name"]["title"] == "Name"
    assert gadget["name"]["description"] == "Display name."
    assert {"const": "toy", "title": "Toy"} in gadget["category"]["oneOf"]
    assert "`library.author` (author)" in gadget["maker"]["description"]
    actions = tools["run_library_book_action"]["inputSchema"]["properties"]["action"]["oneOf"]
    assert {"const": "archive", "title": "Archive selected books"} in actions
    filters = tools["list_library_book"]["inputSchema"]["properties"]["filters"]["properties"]
    assert filters["status__exact"]["title"] == "status"
    assert {"const": "draft", "title": "Draft"} in filters["status__exact"]["oneOf"]


@pytest.mark.parametrize("output_schema", ["full", "compact"])
def test_results_match_the_schemas(
    super_client: Client, call_tool: McpCall, settings, library_data: dict[str, Any], output_schema: str
) -> None:
    settings.DJANGO_MCP_ADMIN = {"OUTPUT_SCHEMA": output_schema}
    book = library_data["reviewed"]
    book.chapters.create(number=1, title="Opening")
    assert call_tool(super_client, "list_library_book")["structuredContent"]["count"] == 3
    assert call_tool(super_client, "get_library_book", {"pk": book.pk})["isError"] is False
    assert call_tool(super_client, "update_library_book", {"pk": book.pk, "data": {"title": "Delta"}})
    assert call_tool(super_client, "create_library_tag", {"data": {"name": "new"}})["isError"] is False
    call_tool(super_client, "run_library_book_action", {"action": "archive", "pks": [book.pk]})
    call_tool(super_client, "run_library_book_action", {"action": "delete_selected", "pks": [book.pk]})
    call_tool(super_client, "bulk_edit_library_book", {"rows": [{"pk": book.pk, "price": "3.00"}]})


def test_ordering_lists_columns_and_labels(super_client: Client) -> None:
    tools = tool_definitions(super_client)
    ordering = tools["list_django_mcp_admin_accesstoken"]["inputSchema"]["properties"]["ordering"]
    assert {"client", "-client", "created_at", "-created_at"} <= set(ordering["items"]["enum"])
    assert "client (OAuth client)" in ordering["description"]
    assert "created_at (" not in ordering["description"]
    plain = tools["list_library_book"]["inputSchema"]["properties"]["ordering"]
    assert "Column labels" not in plain["description"]
    assert "required" not in tools["list_library_book"]["inputSchema"]


def test_model_docstring_is_published_once(super_client: Client) -> None:
    tools = tool_definitions(super_client)
    doc = " ".join((Group.__doc__ or "").split())
    group_tools = [tool for name, tool in tools.items() if "auth_group" in name and "action" not in name]
    assert len(group_tools) == 4
    assert doc in tools["list_auth_group"]["description"]
    assert sum(doc in tool["description"] for tool in group_tools) == 1
    for tool in group_tools:
        assert "A user can belong to any number of groups." in tool["description"]
        if tool["name"] != "list_auth_group":
            assert "More about the model in `list_auth_group`." in tool["description"]

    events = [tool for name, tool in tools.items() if name.endswith("_library_auditevent")]
    assert all("An immutable audit trail entry" in tool["description"] for tool in events)
    assert not any("More about the model" in tool["description"] for tool in events)


def test_docstring_moves_when_the_first_tool_is_excluded(super_client: Client, settings) -> None:
    settings.DJANGO_MCP_ADMIN = {"EXCLUDE_TOOLS": ["list"]}
    tools = tool_definitions(super_client)
    assert "list_auth_group" not in tools
    assert "members-only" in tools["get_auth_group"]["description"]
    assert "More about the model in `get_auth_group`." in tools["update_auth_group"]["description"]


def test_no_output_schema(super_client: Client, settings, library_data: dict[str, Any]) -> None:
    tools = definitions(super_client, settings, "none")
    assert not any("outputSchema" in tool for tool in tools.values())
    assert "describe_model" in tools
    book = tools["get_library_book"]["description"]
    assert "`author` ({pk, str, model} of `library.author`)" in book
    assert "`tags` (list of {pk, str, model} of `library.tag`)" in book
    assert "`status` ('draft' (Draft) | 'published' (Published))" in book
    assert "`published_at` (date-time or null)" in book
    assert "read-only: Listed in the ModelAdmin `readonly_fields`" in book
    assert "Inline `chapters` rows of `library.chapter`" in book
    assert "`is_urgent` “Urgent?” (boolean" in tools["list_library_note"]["description"]
    assert "{model, pk, str} of any model" in tools["list_library_note"]["description"]
    assert "`name` (string; Display name)" in tools["get_library_gadget"]["description"]
    response = post_mcp(
        super_client,
        "tools/call",
        {"name": "get_library_book", "arguments": {"pk": library_data["cheap"].pk}},
    )
    result = response.json()["result"]
    assert result["structuredContent"]["fields"]["author"]["model"] == "library.author"
    described = post_mcp(
        super_client, "tools/call", {"name": "describe_model", "arguments": {"model": "library.book"}}
    ).json()["result"]["structuredContent"]
    assert described["read_schema"]["properties"]["title"]["title"] == "title"


def test_schemas_do_not_grow_the_descriptions(super_client: Client, settings) -> None:
    compact = definitions(super_client, settings, "compact")
    assert "Returns" not in compact["get_library_book"]["description"]
    assert "describe_model" not in compact


def test_unknown_output_schema_mode(super_client: Client, settings) -> None:
    settings.DJANGO_MCP_ADMIN = {"OUTPUT_SCHEMA": "tiny"}
    with pytest.raises(ImproperlyConfigured, match="OUTPUT_SCHEMA"):
        post_mcp(super_client, "tools/list")


def test_responses_are_compact_json(super_client: Client, library_data: dict[str, Any]) -> None:
    response = post_mcp(super_client, "tools/list")
    assert response.content == dump_json(response.json()).encode()
    assert "“" in response.content.decode()
    called = post_mcp(super_client, "tools/call", {"name": "list_library_book", "arguments": {}}).json()
    text = called["result"]["content"][0]["text"]
    assert text == dump_json(called["result"]["structuredContent"])


def test_tools_list_is_not_paginated_by_default(super_client: Client) -> None:
    result = post_mcp(super_client, "tools/list").json()["result"]
    assert "nextCursor" not in result
    error = post_mcp(super_client, "tools/list", {"cursor": encode_cursor(10)}).json()["error"]
    assert error["code"] == INVALID_PARAMS


def test_tools_list_pagination(super_client: Client, settings) -> None:
    everything = [tool["name"] for tool in post_mcp(super_client, "tools/list").json()["result"]["tools"]]
    settings.DJANGO_MCP_ADMIN = {"TOOLS_LIST_PAGE_SIZE": 25}
    names: list[str] = []
    cursor = None
    pages = 0
    while True:
        params = {} if cursor is None else {"cursor": cursor}
        result = post_mcp(super_client, "tools/list", params).json()["result"]
        assert 0 < len(result["tools"]) <= 25
        names += [tool["name"] for tool in result["tools"]]
        pages += 1
        cursor = result.get("nextCursor")
        if cursor is None:
            break

    assert pages == 3
    assert names == everything


@pytest.mark.parametrize("cursor", ["", "not-a-cursor", "bzoxMDAw", "eDox", 7, "bzotMQ", "w6k"])
def test_tools_list_rejects_invalid_cursors(super_client: Client, settings, cursor: Any) -> None:
    settings.DJANGO_MCP_ADMIN = {"TOOLS_LIST_PAGE_SIZE": 25}
    error = post_mcp(super_client, "tools/list", {"cursor": cursor}).json()["error"]
    assert error["code"] == INVALID_PARAMS


def test_cursor_round_trip() -> None:
    assert decode_cursor(encode_cursor(0)) == 0
    assert decode_cursor(encode_cursor(125)) == 125
