from typing import Any

import pytest
from django.test import Client
from jsonschema import Draft202012Validator

from django_mcp_admin.conf import DEFAULTS
from django_mcp_admin.publication import publish_schema

from .conftest import tool_definitions
from .strict import strict_problems

pytestmark = pytest.mark.django_db


def walk(node: Any) -> list[dict[str, Any]]:
    if isinstance(node, dict):
        return [node, *[found for value in node.values() for found in walk(value)]]

    if isinstance(node, list):
        return [found for value in node for found in walk(value)]

    return []


@pytest.mark.parametrize("tool_mode_name", ["per_model", "generic"])
@pytest.mark.parametrize("output_schema", ["none", "compact", "full"])
def test_published_schemas_are_strict(
    super_client: Client, library_data, settings, monkeypatch, tool_mode_name: str, output_schema: str
) -> None:
    monkeypatch.setitem(DEFAULTS, "TOOL_MODE", tool_mode_name)
    settings.DJANGO_MCP_ADMIN = {"OUTPUT_SCHEMA": output_schema}
    tools = tool_definitions(super_client)
    assert len(tools) > 20
    problems = []
    for name, tool in tools.items():
        assert ("outputSchema" in tool) is (output_schema != "none")
        for key in ("inputSchema", "outputSchema"):
            if key in tool:
                Draft202012Validator.check_schema(tool[key])
                problems += [f"{name}.{key} {problem}" for problem in strict_problems(tool[key])]

    assert problems == []


def test_strict_check_catches_what_ajv_refuses() -> None:
    schema = {
        "type": "object",
        "properties": {
            "a": {"type": ["string", "null"]},
            "b": {"type": "integer", "x-related-model": "library.author"},
            "c": {"maxLength": 3},
            "d": {"properties": {"e": {"type": "string"}}},
        },
    }
    assert strict_problems(schema) == [
        "#/properties/a: union type ['string', 'null']",
        "#/properties/b: unknown keyword x-related-model",
        "#/properties/c: maxLength without type string",
        "#/properties/d: properties without type object",
    ]


def test_union_types_become_any_of() -> None:
    published = publish_schema(
        {
            "type": ["string", "number"],
            "pattern": "^1$",
            "minimum": 0,
            "title": "Price",
            "default": 0,
            "x-max-digits": 6,
            "x-decimal-places": 2,
        }
    )
    assert published == {
        "title": "Price",
        "default": 0,
        "description": "At most 6 digits, 2 of them decimal places.",
        "anyOf": [{"type": "string", "pattern": "^1$"}, {"type": "number", "minimum": 0}],
    }
    nullable_file = publish_schema(
        {"type": ["object", "null"], "properties": {"name": {"type": "string"}}, "required": ["name"]}
    )
    assert nullable_file["anyOf"][0] == {
        "type": "object",
        "properties": {"name": {"type": "string"}},
        "required": ["name"],
    }
    assert publish_schema({"type": ["integer"], "title": "n"}) == {"type": "integer", "title": "n"}


def test_extensions_are_folded_into_the_description() -> None:
    published = publish_schema(
        {
            "type": "string",
            "description": "Shown on the cover.",
            "readOnly": True,
            "x-unique": True,
            "x-readonly-reason": "The model field has `editable=False`.",
            "x-related-model": "library.author",
        }
    )
    assert published == {
        "type": "string",
        "description": "Shown on the cover. Unique. Read-only: The model field has `editable=False`.",
        "readOnly": True,
    }
    assert publish_schema({"type": "integer", "x-primary-key": True})["description"] == "Primary key."


def test_choices_state_their_type() -> None:
    choices = [{"const": "a", "title": "A"}, {"const": "b", "title": "B"}]
    assert publish_schema({"oneOf": choices, "title": "Kind"}) == {
        "type": "string",
        "oneOf": choices,
        "title": "Kind",
    }
    assert publish_schema({"oneOf": [{"const": 1, "title": "One"}]})["type"] == "integer"
    assert publish_schema({"enum": ["a", "-a"]}) == {"type": "string", "enum": ["a", "-a"]}
    blank = [{"const": "", "title": "---------"}, *choices]
    assert publish_schema({"oneOf": [*blank, {"type": "null"}]}) == {"type": "string", "oneOf": blank}
    assert publish_schema({"oneOf": [*choices, {"type": "null"}], "title": "Kind"}) == {
        "title": "Kind",
        "anyOf": [{"type": "string", "oneOf": choices}, {"type": "null"}],
    }
    mixed = {"oneOf": [{"const": 1, "title": "One"}, {"const": "x", "title": "X"}]}
    assert publish_schema(mixed) == mixed


@pytest.mark.per_model
def test_choices_render_as_selects(super_client: Client, library_data) -> None:
    tools = tool_definitions(super_client)
    gadget = tools["create_library_gadget"]["inputSchema"]["properties"]["data"]["properties"]
    assert gadget["category"]["type"] == "string"
    assert {"const": "toy", "title": "Toy"} in gadget["category"]["oneOf"]
    assert gadget["size"]["type"] == "integer"
    action = tools["run_library_book_action"]["inputSchema"]["properties"]["action"]
    assert action["type"] == "string"
    assert "archive" in action["enum"]
    assert {"const": "archive", "title": "Archive selected books"} in action["oneOf"]
    listing = tools["list_library_book"]["inputSchema"]["properties"]
    assert listing["filters"]["properties"]["status__exact"]["type"] == "string"
    assert listing["ordering"]["items"]["type"] == "string"
    choices = [
        node
        for tool in tools.values()
        for node in walk(tool["inputSchema"])
        if any(isinstance(option, dict) and "const" in option for option in node.get("oneOf", ()))
    ]
    assert len(choices) > 15
    assert all(node.get("type") in {"string", "integer"} for node in choices)


@pytest.mark.per_model
def test_internal_annotations_stay_in_describe_model(super_client: Client, call_tool, settings) -> None:
    settings.DJANGO_MCP_ADMIN = {"OUTPUT_SCHEMA": "none"}
    described = call_tool(super_client, "describe_model", {"model": "library.book"})["structuredContent"]
    assert described["read_schema"]["properties"]["author"]["x-related-model"] == "library.author"
