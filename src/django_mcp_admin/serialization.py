from __future__ import annotations

import datetime as dt
import decimal
import json
import uuid
from collections.abc import Iterable
from typing import Any

from django.contrib.auth import get_user_model
from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.hashers import UNUSABLE_PASSWORD_PREFIX, identify_hasher
from django.core.exceptions import ObjectDoesNotExist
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
            result = ref(value)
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


def ref(obj: models.Model) -> dict[str, Any]:
    """Return a reference to an object as ``{pk, str, model}``."""
    return {"pk": to_json(obj.pk), "str": str(obj), "model": obj._meta.label_lower}


def generic_ref(obj: models.Model, gfk: Any) -> dict[str, Any] | None:
    """Return a reference to the object behind a generic foreign key as ``{model, pk, str}``."""
    content_type = getattr(obj, gfk.ct_field, None)
    object_id = getattr(obj, gfk.fk_field, None)
    if content_type is None or object_id in (None, ""):
        return None

    target = getattr(obj, gfk.name, None)
    return {
        "model": f"{content_type.app_label}.{content_type.model}",
        "pk": to_json(target.pk if target is not None else object_id),
        "str": str(target) if target is not None else None,
    }


def is_password_field(field: Any) -> bool:
    """Whether ``field`` holds a user password hash, like ``display_for_field`` decides."""
    model = getattr(field, "model", None)
    return (
        getattr(field, "name", None) == "password"
        and isinstance(model, type)
        and (issubclass(model, AbstractBaseUser) or issubclass(get_user_model(), model))
    )


def password_summary(value: Any) -> dict[str, str]:
    """Describe a password hash without revealing it, like the admin password widget."""
    if not value or not isinstance(value, str) or value.startswith(UNUSABLE_PASSWORD_PREFIX):
        return {"status": "No password set."}

    try:
        summary = identify_hasher(value).safe_summary(value)
    except ValueError:
        return {"status": "Invalid password format or unknown hashing algorithm."}

    return {str(key): str(item) for key, item in summary.items()}


def field_value(obj: models.Model, field: models.Field[Any, Any]) -> Any:
    """Return the JSON value of a concrete or many-to-many field."""
    if field.many_to_many:
        return [ref(item) for item in getattr(obj, field.name).all()]

    if field.is_relation:
        if getattr(obj, field.attname) is None:
            return None

        try:
            related = getattr(obj, field.name)
        except ObjectDoesNotExist:
            return None

        return ref(related)

    return to_json(field.value_from_object(obj))


def form_initial_to_data(value: Any) -> Any:
    """Convert a form initial value into the shape a bound form expects."""
    if isinstance(value, models.Model):
        return value.pk

    if isinstance(value, Iterable) and not isinstance(value, str | bytes | dict):
        return [item.pk if isinstance(item, models.Model) else item for item in value]

    return value


def dump_json(value: Any) -> str:
    """Serialize JSON without insignificant whitespace or ASCII escapes."""
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)
