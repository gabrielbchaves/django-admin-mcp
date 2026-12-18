from __future__ import annotations

from typing import Any

SCHEMA_MAPS = ("properties", "$defs", "patternProperties", "dependentSchemas")
SCHEMA_LISTS = ("anyOf", "oneOf", "allOf", "prefixItems")
SCHEMA_VALUES = (
    "items",
    "additionalProperties",
    "contains",
    "not",
    "if",
    "then",
    "else",
    "propertyNames",
    "unevaluatedItems",
    "unevaluatedProperties",
    "contentSchema",
)
STRING_KEYWORDS = ("minLength", "maxLength", "pattern", "format", "contentEncoding", "contentMediaType")
NUMBER_KEYWORDS = ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf")
ARRAY_KEYWORDS = ("items", "prefixItems", "contains", "minItems", "maxItems", "uniqueItems")
OBJECT_KEYWORDS = (
    "properties",
    "required",
    "additionalProperties",
    "patternProperties",
    "propertyNames",
    "minProperties",
    "maxProperties",
)
TYPE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "string": STRING_KEYWORDS,
    "number": NUMBER_KEYWORDS,
    "integer": NUMBER_KEYWORDS,
    "array": ARRAY_KEYWORDS,
    "object": OBJECT_KEYWORDS,
}
TYPED_KEYWORDS = frozenset(keyword for keywords in TYPE_KEYWORDS.values() for keyword in keywords)
ANNOTATIONS = (
    "title",
    "description",
    "default",
    "examples",
    "deprecated",
    "readOnly",
    "writeOnly",
    "$comment",
)
KEYWORDS = frozenset(
    {
        "$schema",
        "$id",
        "$ref",
        "$anchor",
        "$dynamicRef",
        "$dynamicAnchor",
        "$vocabulary",
        "type",
        "enum",
        "const",
        "dependentRequired",
        "minContains",
        "maxContains",
        *SCHEMA_MAPS,
        *SCHEMA_LISTS,
        *SCHEMA_VALUES,
        *TYPED_KEYWORDS,
        *ANNOTATIONS,
    }
)


def _extension_notes(schema: dict[str, Any]) -> list[str]:
    notes = []
    if schema.get("x-primary-key"):
        notes.append("Primary key.")

    if schema.get("x-unique"):
        notes.append("Unique.")

    digits, places = schema.get("x-max-digits"), schema.get("x-decimal-places")
    if digits is not None and places is not None:
        notes.append(f"At most {digits} digits, {places} of them decimal places.")

    if schema.get("x-readonly-reason"):
        notes.append(f"Read-only: {schema['x-readonly-reason']}")

    return notes


def _split_types(schema: dict[str, Any]) -> dict[str, Any]:
    types = schema["type"]
    if len(types) == 1:
        return {**schema, "type": types[0]}

    outer = {key: value for key, value in schema.items() if key != "type" and key not in TYPED_KEYWORDS}
    branches = [
        {"type": name, **{key: schema[key] for key in TYPE_KEYWORDS.get(name, ()) if key in schema}}
        for name in types
    ]
    if "anyOf" in outer:
        outer["allOf"] = [*outer.get("allOf", []), {"anyOf": outer.pop("anyOf")}]

    return {**outer, "anyOf": branches}


def _choice_type(values: list[Any]) -> str | None:
    if values and all(isinstance(value, str) for value in values):
        return "string"

    if values and all(isinstance(value, int) and not isinstance(value, bool) for value in values):
        return "integer"

    return None


def _type_choices(schema: dict[str, Any]) -> dict[str, Any]:
    if "type" in schema:
        return schema

    if "enum" in schema:
        kind = _choice_type(schema["enum"])
        return {"type": kind, **schema} if kind else schema

    options = schema.get("oneOf")
    if not options:
        return schema

    choices = [option for option in options if "const" in option]
    others = [option for option in options if "const" not in option]
    kind = _choice_type([option["const"] for option in choices])
    if kind is None or others not in ([], [{"type": "null"}]):
        return schema

    blank = any(option["const"] == "" for option in choices)
    if not others or blank:
        return {"type": kind, **schema, "oneOf": choices}

    outer = {key: value for key, value in schema.items() if key != "oneOf"}
    return {**outer, "anyOf": [{"type": kind, "oneOf": choices}, {"type": "null"}]}


def publish_schema(node: Any) -> Any:
    """Return a schema as ``tools/list`` publishes it: JSON Schema 2020-12 that strict validators compile.

    The ``x-*`` annotations used internally are folded into the description, ``type`` lists become an
    ``anyOf`` of single types, each with the keywords that apply to it, and choices state their ``type``.
    """
    if not isinstance(node, dict):
        return node

    schema: dict[str, Any] = {}
    for key, value in node.items():
        if key.startswith("x-"):
            continue

        if key in SCHEMA_MAPS and isinstance(value, dict):
            schema[key] = {name: publish_schema(child) for name, child in value.items()}
        elif key in SCHEMA_LISTS and isinstance(value, list):
            schema[key] = [publish_schema(child) for child in value]
        elif key in SCHEMA_VALUES:
            schema[key] = publish_schema(value)
        else:
            schema[key] = value

    notes = _extension_notes(node)
    if notes:
        schema["description"] = " ".join([*filter(None, [schema.get("description")]), *notes])

    if isinstance(schema.get("type"), list):
        schema = _split_types(schema)

    return _type_choices(schema)
