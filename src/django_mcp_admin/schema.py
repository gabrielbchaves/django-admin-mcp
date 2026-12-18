from __future__ import annotations

from typing import TYPE_CHECKING, Any

from django import forms
from django.contrib.auth.forms import ReadOnlyPasswordHashField
from django.core import validators
from django.core.exceptions import FieldDoesNotExist
from django.db import models
from django.utils.html import strip_tags
from django.utils.translation import gettext_lazy

from .serialization import to_json

if TYPE_CHECKING:
    from collections.abc import Iterable

INTEGER_FIELD_TYPES = {
    "AutoField",
    "BigAutoField",
    "SmallAutoField",
    "IntegerField",
    "BigIntegerField",
    "SmallIntegerField",
    "PositiveIntegerField",
    "PositiveBigIntegerField",
    "PositiveSmallIntegerField",
}

MULTIPLE_SELECT_HINT = gettext_lazy("Hold down “Control”, or “Command” on a Mac, to select more than one.")

FILE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "filename": {"type": "string", "minLength": 1},
        "content": {
            "type": "string",
            "contentEncoding": "base64",
            "description": "Base64-encoded file content.",
        },
        "content_type": {"type": "string"},
    },
    "required": ["filename", "content"],
    "additionalProperties": False,
}


def model_field_schema(field: models.Field[Any, Any] | None) -> dict[str, Any]:
    """Return the JSON Schema of the value stored in a model field used as a key."""
    if field is None:
        return {"type": ["string", "integer"]}

    internal = field.get_internal_type()
    if internal in INTEGER_FIELD_TYPES:
        return {"type": "integer"}

    if internal == "UUIDField":
        return {"type": "string", "format": "uuid"}

    if internal == "ForeignKey":
        return model_field_schema(field.target_field)  # type: ignore[attr-defined]

    return {"type": "string"}


def pk_schema(model: type[models.Model]) -> dict[str, Any]:
    """Return the JSON Schema of a model primary key."""
    return model_field_schema(model._meta.pk)


def python_pattern_to_ecma(pattern: str) -> str:
    """Translate the Python-only anchors of a regex to ECMA-262."""
    return pattern.replace(r"\A", "^").replace(r"\Z", "$").replace(r"\z", "$")


def _apply_validators(schema: dict[str, Any], field_validators: Iterable[Any]) -> None:
    for validator in field_validators:
        if type(validator) is validators.RegexValidator and not validator.inverse_match:
            pattern = getattr(validator.regex, "pattern", validator.regex)
            if isinstance(pattern, str) and not validator.flags:
                schema["pattern"] = python_pattern_to_ecma(pattern)

        elif isinstance(validator, validators.MinValueValidator) and not callable(validator.limit_value):
            schema["minimum"] = to_json(validator.limit_value)
        elif isinstance(validator, validators.MaxValueValidator) and not callable(validator.limit_value):
            schema["maximum"] = to_json(validator.limit_value)
        elif isinstance(validator, validators.MinLengthValidator):
            schema["minLength"] = validator.limit_value
        elif isinstance(validator, validators.MaxLengthValidator):
            schema["maxLength"] = validator.limit_value
        elif isinstance(validator, validators.StepValueValidator) and not callable(validator.limit_value):
            schema["multipleOf"] = to_json(validator.limit_value)


def _choices(choices: Any) -> list[dict[str, Any]]:
    flat = []
    for value, label in choices:
        if isinstance(label, list | tuple):
            flat.extend(_choices(label))
        else:
            flat.append({"const": to_json(value), "title": str(label)})

    return flat


def _decimal_schema(field: forms.DecimalField) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": ["string", "number"]}
    if field.max_digits is not None and field.decimal_places is not None:
        whole = field.max_digits - field.decimal_places
        fraction = rf"(\.\d{{1,{field.decimal_places}}})?" if field.decimal_places else ""
        schema["pattern"] = rf"^-?\d{{1,{max(whole, 1)}}}{fraction}$"

    if field.max_digits is not None:
        schema["x-max-digits"] = field.max_digits

    if field.decimal_places is not None:
        schema["x-decimal-places"] = field.decimal_places

    return schema


def _related_schema(field: forms.ModelChoiceField[Any]) -> dict[str, Any]:
    model = field.queryset.model  # type: ignore[union-attr]
    key_field = model._meta.get_field(field.to_field_name) if field.to_field_name else model._meta.pk
    schema = model_field_schema(key_field)
    schema["x-related-model"] = model._meta.label_lower
    schema["description"] = (
        f"Primary key of `{model._meta.label_lower}` ({model._meta.verbose_name}). "
        "Use the `autocomplete` tool to find values."
    )
    return schema


def _ip_format(field: forms.Field) -> dict[str, str]:
    if validators.validate_ipv4_address in field.validators:
        return {"format": "ipv4"}

    if validators.validate_ipv6_address in field.validators:
        return {"format": "ipv6"}

    return {}


def _base_schema(field: forms.Field) -> dict[str, Any]:  # noqa: C901, PLR0911, PLR0912
    match field:
        case forms.FileField():
            return dict(FILE_SCHEMA)
        case forms.ModelMultipleChoiceField():
            return {"type": "array", "items": _related_schema(field), "uniqueItems": True}
        case forms.ModelChoiceField():
            return _related_schema(field)
        case forms.MultipleChoiceField():
            return {"type": "array", "items": {"oneOf": _choices(field.choices)}, "uniqueItems": True}
        case forms.ChoiceField():
            choices = _choices(field.choices)
            if field.required:
                choices = [choice for choice in choices if choice["const"] not in ("", None)]

            return {"oneOf": choices}
        case forms.NullBooleanField():
            return {"type": ["boolean", "null"]}
        case forms.BooleanField():
            return {"type": "boolean"}
        case forms.SplitDateTimeField() | forms.DateTimeField():
            return {"type": "string", "format": "date-time"}
        case forms.DateField():
            return {"type": "string", "format": "date"}
        case forms.TimeField():
            return {"type": "string", "format": "time"}
        case forms.DurationField():
            return {
                "type": "string",
                "format": "duration",
                "description": "ISO 8601 or `[DD] [HH:[MM:]]ss[.uuuuuu]`.",
            }
        case forms.DecimalField():
            return _decimal_schema(field)
        case forms.FloatField():
            return {"type": "number"}
        case forms.IntegerField():
            return {"type": "integer"}
        case forms.JSONField():
            return {"description": "Any JSON value."}
        case forms.EmailField():
            return {"type": "string", "format": "email"}
        case forms.URLField():
            return {"type": "string", "format": "uri"}
        case forms.UUIDField():
            return {"type": "string", "format": "uuid"}
        case forms.GenericIPAddressField():
            return {"type": "string", **_ip_format(field)}
        case _:
            return {"type": "string"}


def form_field_schema(  # noqa: C901, PLR0912
    field: forms.Field, model_field: models.Field[Any, Any] | None = None
) -> dict[str, Any]:
    """Build the JSON Schema of the value a form field accepts."""
    schema = _base_schema(field)
    extra_validators = list(field.validators)
    if model_field is not None and not isinstance(field, forms.ModelChoiceField | forms.FileField):
        extra_validators.extend(model_field.validators)

    if not isinstance(field, forms.ModelChoiceField | forms.FileField | forms.ChoiceField | forms.JSONField):
        _apply_validators(schema, extra_validators)

    if isinstance(field, forms.CharField) and not isinstance(field, forms.JSONField):
        if field.max_length is not None:
            schema["maxLength"] = int(field.max_length)

        if field.min_length is not None:
            schema["minLength"] = int(field.min_length)

    if isinstance(field, forms.IntegerField) and not isinstance(field, forms.DecimalField | forms.FloatField):
        if field.min_value is not None:
            schema["minimum"] = to_json(field.min_value)

        if field.max_value is not None:
            schema["maximum"] = to_json(field.max_value)

    if isinstance(field.widget, forms.PasswordInput):
        schema["writeOnly"] = True

    schema["title"] = str(field.label) if field.label else ""
    description = strip_tags(str(field.help_text)).strip() if field.help_text else ""
    if description == str(MULTIPLE_SELECT_HINT):
        description = ""

    if description:
        schema["description"] = f"{description} {schema.get('description', '')}".strip()

    if not field.required and not (
        isinstance(field, forms.BooleanField) and not isinstance(field, forms.NullBooleanField)
    ):
        _make_nullable(schema)

    initial = field.initial
    if initial is not None and not callable(initial) and not isinstance(field, forms.FileField):
        default = to_json(initial)
        if not isinstance(default, dict) or isinstance(field, forms.JSONField):
            schema["default"] = default

    return schema


def _make_nullable(schema: dict[str, Any]) -> None:
    if "oneOf" in schema:
        schema["oneOf"] = [*schema["oneOf"], {"type": "null"}]
    elif "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if "null" not in types:
            schema["type"] = [*types, "null"]


def _without_null(schema: dict[str, Any]) -> dict[str, Any]:
    result = dict(schema)
    types = result.get("type")
    if isinstance(types, list):
        kept = [name for name in types if name != "null"]
        result["type"] = kept[0] if len(kept) == 1 else kept

    if "oneOf" in result:
        result["oneOf"] = [option for option in result["oneOf"] if option != {"type": "null"}]

    return result


def omit_instead_of_null(schema: dict[str, Any]) -> dict[str, Any]:
    """Return an object schema whose optional properties are left out rather than sent as ``null``."""
    properties = {name: _without_null(prop) for name, prop in schema.get("properties", {}).items()}
    return {**schema, "properties": properties}


def editable_fields(form: forms.BaseForm, exclude: Iterable[str] = ()) -> dict[str, forms.Field]:
    """Return the form fields a client can send values for."""
    skipped = set(exclude)
    return {
        name: field
        for name, field in form.fields.items()
        if name not in skipped and not field.disabled and not isinstance(field, ReadOnlyPasswordHashField)
    }


def _model_field(form: forms.BaseForm, name: str) -> models.Field[Any, Any] | None:
    model = getattr(getattr(form, "_meta", None), "model", None)
    if model is None:
        return None

    try:
        field = model._meta.get_field(name)
    except FieldDoesNotExist:
        return None

    return field if isinstance(field, models.Field) else None


def form_schema(
    form: forms.BaseForm,
    *,
    partial: bool = False,
    exclude: Iterable[str] = (),
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the JSON Schema of an object holding values for a form."""
    properties: dict[str, Any] = {}
    required = []
    for name, field in editable_fields(form, exclude).items():
        properties[name] = form_field_schema(field, _model_field(form, name))
        if field.required and not partial and not isinstance(field, forms.BooleanField):
            initial = form[name].initial
            if initial is None or initial in ("", [], ()):
                required.append(name)

    properties.update(extra or {})
    schema: dict[str, Any] = {"type": "object", "properties": properties, "additionalProperties": False}
    if required:
        schema["required"] = required

    return schema
