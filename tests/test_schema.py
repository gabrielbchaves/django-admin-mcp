from typing import Any

import pytest
from django import forms
from django.test import Client
from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import ValidationError

from django_admin_mcp.schema import form_field_schema

from .conftest import tool_definitions
from .test_parity import gadget_data

pytestmark = pytest.mark.django_db

RELATED_HINT = "Use the `autocomplete` tool to find values."


@pytest.fixture
def tools(super_client: Client) -> dict[str, Any]:
    return tool_definitions(super_client)


def data_schema(tools: dict[str, Any], name: str) -> dict[str, Any]:
    return tools[name]["inputSchema"]["properties"]["data"]


def test_gadget_create_schema(tools: dict[str, Any]) -> None:
    schema = data_schema(tools, "create_library_gadget")
    props = schema["properties"]
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {"name", "code", "slug", "quantity", "price"}
    assert props["name"] == {
        "type": "string",
        "maxLength": 50,
        "title": "Name",
        "description": "Display name.",
    }
    assert props["code"]["pattern"] == r"^[A-Z]{3}-\d{3}$"
    assert props["code"]["maxLength"] == 7
    assert props["description"]["type"] == ["string", "null"]
    assert props["slug"]["pattern"] == "^[-a-zA-Z0-9_]+$"
    assert props["email"]["format"] == "email"
    assert props["website"]["format"] == "uri"
    assert props["uuid"]["format"] == "uuid"
    assert props["quantity"]["type"] == "integer"
    assert (props["quantity"]["minimum"], props["quantity"]["maximum"]) == (1, 10)
    assert props["stock"]["minimum"] == 0
    assert props["stock"]["default"] == 0
    assert props["serial"]["type"] == ["integer", "null"]
    assert props["weight"]["type"] == ["number", "null"]
    assert props["price"]["pattern"] == r"^-?\d{1,4}(\.\d{1,2})?$"
    assert (props["price"]["x-max-digits"], props["price"]["x-decimal-places"]) == (6, 2)
    assert props["active"] == {"type": "boolean", "title": "Active", "default": True}
    assert props["certified"]["type"] == ["boolean", "null"]
    assert props["release_date"]["format"] == "date"
    assert props["launched_at"]["format"] == "date-time"
    assert props["alarm"]["format"] == "time"
    assert props["warranty"]["format"] == "duration"
    assert "type" not in props["specs"]
    assert props["photo"]["type"] == ["object", "null"]
    assert props["photo"]["required"] == ["filename", "content"]
    assert props["photo"]["properties"]["content"]["contentEncoding"] == "base64"
    assert props["manual"]["type"] == ["object", "null"]
    assert props["ip_address"]["format"] == "ipv4"
    assert props["size"]["oneOf"] == [{"const": 1, "title": "Small"}, {"const": 2, "title": "Large"}]
    assert props["size"]["default"] == 1
    assert props["category"]["oneOf"] == [
        {"const": "tool", "title": "Tool"},
        {"const": "toy", "title": "Toy"},
    ]
    assert props["maker"]["type"] == ["integer", "null"]
    assert props["maker"]["x-related-model"] == "library.author"
    assert RELATED_HINT in props["maker"]["description"]
    assert props["tags"]["type"] == ["array", "null"]
    assert props["tags"]["items"]["x-related-model"] == "library.tag"
    assert "description" not in props["tags"]


def test_gadget_schema_accepts_valid_and_rejects_invalid(tools: dict[str, Any], library_data) -> None:
    validator = Draft202012Validator(
        tools["create_library_gadget"]["inputSchema"], format_checker=FormatChecker()
    )
    data = gadget_data(library_data)
    validator.validate({"data": data})
    for field, value in [
        ("quantity", 11),
        ("code", "abc"),
        ("size", 3),
        ("price", "1.234"),
        ("email", "nope"),
    ]:
        with pytest.raises(ValidationError):
            validator.validate({"data": {**data, field: value}})

    with pytest.raises(ValidationError):
        validator.validate({"data": {**data, "unknown": 1}})


def test_update_schema_is_partial_and_excludes_readonly(tools: dict[str, Any]) -> None:
    schema = tools["update_library_book"]["inputSchema"]
    assert schema["required"] == ["pk"]
    assert schema["properties"]["pk"]["type"] == "integer"
    assert "required" not in schema["properties"]["data"]
    assert "internal_code" not in schema["properties"]["data"]["properties"]
    assert "created_by" not in schema["properties"]["data"]["properties"]
    assert schema["properties"]["save_as_new"]["type"] == "boolean"
    assert "Filled from title" in schema["properties"]["data"]["properties"]["slug"]["description"]


def test_inline_schema(tools: dict[str, Any]) -> None:
    chapters = tools["update_library_book"]["inputSchema"]["properties"]["inlines"]["properties"]["chapters"]
    assert chapters["type"] == "array"
    row = chapters["items"]
    assert set(row["properties"]) == {"pk", "number", "title", "DELETE"}
    assert row["required"] == ["number", "title"]
    assert row["properties"]["DELETE"]["type"] == "boolean"
    assert row["properties"]["number"]["minimum"] == 0
    assert "add=True" in chapters["description"]
    create_chapters = tools["create_library_book"]["inputSchema"]["properties"]["inlines"]["properties"][
        "chapters"
    ]
    assert "pk" in create_chapters["items"]["properties"]


def test_bulk_edit_schema(tools: dict[str, Any]) -> None:
    row = tools["bulk_edit_library_book"]["inputSchema"]["properties"]["rows"]["items"]
    assert set(row["properties"]) == {"pk", "status", "price"}
    assert row["required"] == ["pk"]


def test_user_add_form_schema(tools: dict[str, Any]) -> None:
    props = data_schema(tools, "create_auth_user")["properties"]
    assert props["password1"]["writeOnly"] is True
    assert "password" not in data_schema(tools, "update_auth_user")["properties"]
    assert tools["change_password"]["inputSchema"]["properties"]["password1"]["writeOnly"] is True


def test_schema_for_plain_form_fields() -> None:
    assert form_field_schema(forms.MultipleChoiceField(choices=[("a", "A"), ("Group", [("b", "B")])])) == {
        "type": "array",
        "items": {"oneOf": [{"const": "a", "title": "A"}, {"const": "b", "title": "B"}]},
        "uniqueItems": True,
        "title": "",
    }
    assert form_field_schema(forms.GenericIPAddressField(protocol="IPv6"))["format"] == "ipv6"
    assert "format" not in form_field_schema(forms.GenericIPAddressField())
    assert form_field_schema(forms.CharField(min_length=2, required=False)) == {
        "type": ["string", "null"],
        "minLength": 2,
        "title": "",
    }
    assert form_field_schema(forms.DecimalField())["type"] == ["string", "number"]
    assert form_field_schema(forms.ChoiceField(choices=[("x", "X")], required=False))["oneOf"][-1] == {
        "type": "null"
    }
    assert form_field_schema(forms.IntegerField(step_size=5))["multipleOf"] == 5


def test_tool_schemas_validate(tools: dict[str, Any]) -> None:
    for tool in tools.values():
        Draft202012Validator.check_schema(tool["inputSchema"])
        Draft202012Validator.check_schema(tool["outputSchema"])
