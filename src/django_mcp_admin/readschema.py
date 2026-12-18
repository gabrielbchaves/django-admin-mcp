from __future__ import annotations

import inspect
from typing import Any

from django.contrib.contenttypes.fields import GenericForeignKey
from django.db import models
from django.utils.html import strip_tags

from .schema import INTEGER_FIELD_TYPES, model_field_schema
from .serialization import to_json

STRING_FORMATS = {
    "EmailField": "email",
    "URLField": "uri",
    "UUIDField": "uuid",
    "DateField": "date",
    "DateTimeField": "date-time",
    "TimeField": "time",
}
PASSWORD_SUMMARY: dict[str, Any] = {
    "type": "object",
    "description": "Summary of the password hash (algorithm and settings); the hash is never returned.",
    "additionalProperties": {"type": "string"},
}


def ref_schema(model: type[models.Model], *, nullable: bool = False) -> dict[str, Any]:
    """Return the schema of a reference to an object: ``{pk, str, model}``."""
    label = model._meta.label_lower
    schema: dict[str, Any] = {
        "type": ["object", "null"] if nullable else "object",
        "description": f"Reference to a `{label}` ({model._meta.verbose_name}).",
        "properties": {
            "pk": {**model_field_schema(model._meta.pk), "description": "Primary key."},
            "str": {"type": "string", "description": "String representation, as the admin shows it."},
            "model": {"const": label, "description": "Model label of the referenced object."},
        },
        "required": ["pk", "str", "model"],
        "x-related-model": label,
    }
    return schema


def generic_ref_schema(gfk: GenericForeignKey, *, nullable: bool = True) -> dict[str, Any]:
    """Return the schema of a generic foreign key value: ``{model, pk, str}`` of any model."""
    return {
        "type": ["object", "null"] if nullable else "object",
        "title": gfk.name.replace("_", " "),
        "description": (
            f"Generic relation built from `{gfk.ct_field}` (content type) and `{gfk.fk_field}` (object id): "
            "the referenced object, of any model."
        ),
        "properties": {
            "model": {"type": "string", "description": "Model label, `app_label.model_name`."},
            "pk": {"type": ["string", "integer"], "description": "Primary key."},
            "str": {
                "type": ["string", "null"],
                "description": "String representation; null if it no longer exists.",
            },
        },
        "required": ["model", "pk", "str"],
        "x-generic-relation": {"content_type_field": gfk.ct_field, "object_id_field": gfk.fk_field},
    }


def generic_fks(model: type[models.Model]) -> list[GenericForeignKey]:
    """Return the generic foreign keys declared on a model."""
    return [field for field in model._meta.private_fields if isinstance(field, GenericForeignKey)]


def _choices_schema(field: models.Field[Any, Any]) -> list[dict[str, Any]]:
    choices = [{"const": to_json(value), "title": str(label)} for value, label in field.flatchoices]
    strings = all(isinstance(choice["const"], str) and choice["const"] for choice in choices)
    if field.blank and not field.null and strings:
        choices.append({"const": "", "title": "(empty)"})

    return choices


VALUE_SCHEMAS: dict[str, dict[str, Any]] = {
    "FloatField": {"type": "number"},
    "BooleanField": {"type": "boolean"},
    "DurationField": {"type": "number", "description": "Duration in seconds."},
    "JSONField": {"description": "Any JSON value."},
    "FileField": {
        "type": ["string", "null"],
        "description": "Stored file name, relative to the storage root.",
    },
    "ImageField": {
        "type": ["string", "null"],
        "description": "Stored file name, relative to the storage root.",
    },
    "BinaryField": {"type": "string", "description": "Hexadecimal bytes."},
    "GenericIPAddressField": {"type": "string", "description": "IP address."},
}


def _value_schema(field: models.Field[Any, Any]) -> dict[str, Any]:
    internal = field.get_internal_type()
    if internal in INTEGER_FIELD_TYPES:
        return {"type": "integer"}

    if internal == "DecimalField":
        return {
            "type": "string",
            "description": "Decimal number as a string.",
            "x-max-digits": getattr(field, "max_digits", None),
            "x-decimal-places": getattr(field, "decimal_places", None),
        }

    if internal in VALUE_SCHEMAS:
        return dict(VALUE_SCHEMAS[internal])

    schema: dict[str, Any] = {"type": "string"}
    if internal in STRING_FORMATS:
        schema["format"] = STRING_FORMATS[internal]

    max_length = getattr(field, "max_length", None)
    if max_length and internal in {"CharField", "SlugField", "TextField"}:
        schema["maxLength"] = max_length

    return schema


def _nullable(schema: dict[str, Any]) -> None:
    if "oneOf" in schema:
        schema["oneOf"] = [*schema["oneOf"], {"type": "null"}]
    elif "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if "null" not in types:
            schema["type"] = [*types, "null"]


def model_field_read_schema(field: models.Field[Any, Any], *, password: bool = False) -> dict[str, Any]:
    """Return the schema of the value a model field has in tool outputs."""
    if password:
        schema = dict(PASSWORD_SUMMARY)
    elif field.many_to_many:
        schema = {"type": "array", "items": ref_schema(field.related_model)}  # type: ignore[arg-type]
    elif field.is_relation:
        schema = ref_schema(field.related_model, nullable=field.null)  # type: ignore[arg-type]
    elif field.choices:
        schema = {"oneOf": _choices_schema(field)}
        if field.null:
            _nullable(schema)

    else:
        schema = _value_schema(field)
        if field.null:
            _nullable(schema)

    schema["title"] = str(field.verbose_name)
    help_text = strip_tags(str(field.help_text)).strip() if field.help_text else ""
    if help_text:
        schema["description"] = f"{help_text} {schema.get('description', '')}".strip()

    if field.primary_key:
        schema["x-primary-key"] = True
    elif field.unique:
        schema["x-unique"] = True

    return schema


def model_metadata(model: type[models.Model]) -> dict[str, Any]:
    """Describe the documentation and constraints declared on a model."""
    opts = model._meta
    doc = inspect.cleandoc(model.__doc__ or "")
    if doc.startswith(f"{model.__name__}("):
        doc = ""

    unique = [[field.name] for field in opts.concrete_fields if field.unique and not field.primary_key]
    unique.extend([list(fields) for fields in opts.unique_together])
    for constraint in opts.constraints:
        fields = getattr(constraint, "fields", None)
        if isinstance(constraint, models.UniqueConstraint) and fields:
            unique.append(list(fields))

    return {
        "description": doc,
        "ordering": [str(item) for item in opts.ordering or ()],
        "unique_together": unique,
        "constraints": [
            {"name": constraint.name, "type": type(constraint).__name__} for constraint in opts.constraints
        ],
    }


REF_DEF: dict[str, Any] = {
    "type": "object",
    "description": "Reference to an object: `{pk, str, model}`.",
    "properties": {
        "pk": {"type": ["string", "integer"], "description": "Primary key."},
        "str": {"type": "string", "description": "String representation, as the admin shows it."},
        "model": {"type": "string", "description": "Model label of the referenced object."},
    },
    "required": ["pk", "str", "model"],
}


def _compact(node: Any) -> Any:
    if isinstance(node, list):
        return [_compact(item) for item in node]

    if not isinstance(node, dict):
        return node

    label = node.get("x-related-model")
    if label and set(node.get("properties", {})) == {"pk", "str", "model"}:
        types = node.get("type")
        compact: dict[str, Any] = {key: node[key] for key in ("title", "description") if key in node}
        compact["x-related-model"] = label
        if isinstance(types, list) and "null" in types:
            compact["anyOf"] = [{"$ref": "#/$defs/ref"}, {"type": "null"}]
        else:
            compact["$ref"] = "#/$defs/ref"

        return {**compact, **{k: v for k, v in node.items() if k in ("readOnly", "x-readonly-reason")}}

    return {key: _compact(value) for key, value in node.items()}


TERSE_REF_DEF: dict[str, Any] = {
    "type": "object",
    "description": "Reference to an object: its primary key, string representation and model label.",
    "properties": {
        "pk": {"type": ["string", "integer"]},
        "str": {"type": "string"},
        "model": {"type": "string"},
    },
    "required": ["pk", "str", "model"],
}


def compact_refs(schema: dict[str, Any], *, terse: bool = False) -> dict[str, Any]:
    """Replace inline ``{pk, str, model}`` reference schemas with a shared ``$defs`` entry."""
    result: dict[str, Any] = _compact(schema)
    if '"#/$defs/ref"' in str(result).replace("'", '"'):
        result["$defs"] = {**result.get("$defs", {}), "ref": TERSE_REF_DEF if terse else REF_DEF}

    return result


def _digest_type(schema: dict[str, Any]) -> str:
    items = schema.get("items")
    if isinstance(items, dict):
        return f"list of {_digest_type(items)}"

    if schema.get("x-related-model"):
        return f"{{pk, str, model}} of `{schema['x-related-model']}`"

    if "x-generic-relation" in schema:
        return "{model, pk, str} of any model"

    choices = [option for option in schema.get("oneOf", ()) if "const" in option]
    if choices:
        return " | ".join(f"{option['const']!r} ({option['title']})" for option in choices)

    types = schema.get("type", "any")
    names = [name for name in ([types] if isinstance(types, str) else types) if name != "null"]
    return str(schema.get("format") or "/".join(names) or "any")


def _digest_nullable(schema: dict[str, Any]) -> bool:
    types = schema.get("type", ())
    branches = [*schema.get("oneOf", ()), *schema.get("anyOf", ())]
    return "null" in types or any(branch.get("type") == "null" for branch in branches)


def schema_digest(properties: dict[str, Any]) -> str:
    """Summarise read schemas in one line of text: label, type, choices, relation target and help text."""
    parts = []
    for name, schema in properties.items():
        title = str(schema.get("title", ""))
        label = f" “{title}”" if title and title.casefold() != name.replace("_", " ").casefold() else ""
        kind = _digest_type(schema) + (" or null" if _digest_nullable(schema) else "")
        notes = []
        description = str(schema.get("description", ""))
        if description and not description.startswith("Reference to a `"):
            notes.append(description.rstrip("."))

        if schema.get("x-readonly-reason"):
            notes.append(f"read-only: {schema['x-readonly-reason'].rstrip('.')}")

        parts.append(f"`{name}`{label} ({kind}{''.join(f'; {note}' for note in notes)})")

    return ", ".join(parts)
