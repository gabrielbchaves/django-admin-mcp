from __future__ import annotations

import datetime as dt
import decimal
import uuid
from collections.abc import Iterable
from typing import Any

from django.db import models
from django.db.models.fields.files import FieldFile
from django.utils.functional import Promise
from django.utils.html import strip_tags


def to_json(value: Any) -> Any:  # noqa: C901
    """Convert a Python value coming from a model or the admin into JSON data."""
    result: Any
    match value:
        case None | bool() | int() | float() | str():
            result = value
        case Promise():
            result = str(value)
        case dt.datetime() | dt.date() | dt.time():
            result = value.isoformat()
        case dt.timedelta():
            result = value.total_seconds()
        case decimal.Decimal() | uuid.UUID():
            result = str(value)
        case FieldFile():
            result = value.name or None
        case models.Model():
            result = {"pk": to_json(value.pk), "str": str(value)}
        case dict():
            result = {str(k): to_json(v) for k, v in value.items()}
        case models.QuerySet():
            result = [to_json(item) for item in value]
        case list() | tuple() | set() | frozenset():
            result = [to_json(item) for item in value]
        case bytes() | memoryview():
            result = bytes(value).hex()
        case _:
            result = strip_tags(str(value))

    return result


def field_value(obj: models.Model, field: models.Field[Any, Any]) -> Any:
    """Return the JSON value of a concrete or many-to-many field."""
    if field.many_to_many:
        return [to_json(pk) for pk in getattr(obj, field.name).values_list("pk", flat=True)]

    if field.is_relation:
        return to_json(getattr(obj, field.attname))

    return to_json(field.value_from_object(obj))


def form_initial_to_data(value: Any) -> Any:
    """Convert a form initial value into the shape a bound form expects."""
    if isinstance(value, models.Model):
        return value.pk

    if isinstance(value, Iterable) and not isinstance(value, str | bytes | dict):
        return [item.pk if isinstance(item, models.Model) else item for item in value]

    return value
