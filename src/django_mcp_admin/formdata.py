from __future__ import annotations

import base64
import binascii
import datetime as dt
import decimal
import json
import mimetypes
import uuid
from typing import TYPE_CHECKING, Any

from django import forms
from django.contrib.admin.widgets import RelatedFieldWidgetWrapper
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import models
from django.db.models.fields.files import FieldFile
from django.utils.dateparse import parse_datetime
from django.utils.duration import duration_string
from django.utils.text import slugify
from django.views.decorators.debug import sensitive_variables

from .schema import editable_fields

if TYPE_CHECKING:
    from django.http import QueryDict
    from django.utils.datastructures import MultiValueDict


class FormDataError(ValueError):
    """Raised when a client value cannot be turned into form data."""


def unwrap_widget(widget: forms.Widget) -> forms.Widget:
    """Return the widget wrapped by the admin related-field wrapper, if any."""
    while isinstance(widget, RelatedFieldWidgetWrapper):
        widget = widget.widget

    return widget


def to_post_value(value: Any) -> str:
    """Render a Python or JSON value the way a browser would submit it."""
    result: str
    match value:
        case None:
            result = ""
        case bool():
            result = "true" if value else "false"
        case dt.datetime() | dt.date() | dt.time():
            result = value.isoformat()
        case dt.timedelta():
            result = duration_string(value)
        case decimal.Decimal() | uuid.UUID() | int() | float():
            result = str(value)
        case models.Model():
            result = str(value.pk)
        case _:
            result = str(value)

    return result


@sensitive_variables()
def _uploaded_file(name: str, value: Any) -> SimpleUploadedFile:
    if not isinstance(value, dict) or "filename" not in value or "content" not in value:
        msg = f"Field {name!r} expects an object with `filename` and base64 `content`."
        raise FormDataError(msg)

    try:
        content = base64.b64decode(str(value["content"]), validate=True)
    except (binascii.Error, ValueError) as exc:
        msg = f"Field {name!r} content is not valid base64."
        raise FormDataError(msg) from exc

    filename = str(value["filename"])
    content_type = (
        value.get("content_type") or mimetypes.guess_type(filename)[0] or "application/octet-stream"
    )
    return SimpleUploadedFile(filename, content, content_type=str(content_type))


def _multiwidget_parts(widget: forms.MultiWidget, value: Any) -> list[Any]:
    if isinstance(value, list | tuple):
        return list(value)

    parsed = value
    if isinstance(widget, forms.SplitDateTimeWidget) and isinstance(value, str):
        parsed = parse_datetime(value) or value

    if isinstance(parsed, str) or parsed is None:
        return [parsed]

    return list(widget.decompress(parsed) or [])


@sensitive_variables()
def encode_field(  # noqa: C901, PLR0912
    field: forms.Field, html_name: str, value: Any, post: QueryDict, files: MultiValueDict[str, Any]
) -> None:
    """Write a client value for ``field`` into POST/FILES data."""
    widget = unwrap_widget(field.widget)
    if isinstance(field, forms.FileField):
        if isinstance(value, FieldFile):
            return

        if value is None or value is False:
            if isinstance(widget, forms.ClearableFileInput):
                post[widget.clear_checkbox_name(html_name)] = "on"

            return

        files[html_name] = _uploaded_file(html_name, value)
    elif isinstance(field, forms.NullBooleanField):
        post[html_name] = {True: "true", False: "false"}.get(value, "unknown")
    elif isinstance(field, forms.BooleanField):
        if value:
            post[html_name] = "on"

    elif isinstance(field, forms.JSONField):
        post[html_name] = json.dumps(value)
    elif isinstance(field, forms.MultipleChoiceField | forms.ModelMultipleChoiceField):
        if value is not None and not isinstance(value, list | tuple | set):
            msg = f"Field {html_name!r} expects a list."
            raise FormDataError(msg)

        post.setlist(html_name, [to_post_value(item) for item in value or []])
    elif isinstance(widget, forms.MultiWidget):
        for index, part in enumerate(_multiwidget_parts(widget, value)):
            post[f"{html_name}_{index}"] = to_post_value(part)

    elif isinstance(value, dict | list):
        msg = f"Field {html_name!r} does not accept {type(value).__name__} values."
        raise FormDataError(msg)
    else:
        post[html_name] = to_post_value(value)


def current_values(form: forms.BaseForm, exclude: set[str] | None = None) -> dict[str, Any]:
    """Return the values an unbound form would submit unchanged."""
    values: dict[str, Any] = {}
    for name, field in editable_fields(form, exclude or ()).items():
        if isinstance(field, forms.FileField):
            continue

        initial = form[name].initial
        if isinstance(initial, models.Model):
            initial = initial.pk
        elif isinstance(initial, list | tuple | models.QuerySet):
            initial = [item.pk if isinstance(item, models.Model) else item for item in initial]

        values[name] = initial

    return values


@sensitive_variables()
def encode_form(
    form: forms.BaseForm, values: dict[str, Any], post: QueryDict, files: MultiValueDict[str, Any]
) -> None:
    """Write the values of one form into POST/FILES data, checking field names."""
    allowed = editable_fields(form)
    unknown = sorted(set(values) - set(allowed))
    if unknown:
        msg = (
            f"Fields not editable in this form: {', '.join(unknown)}. Editable fields: {', '.join(allowed)}."
        )
        raise FormDataError(msg)

    for name, value in values.items():
        encode_field(allowed[name], form.add_prefix(name), value, post, files)


def prepopulate(
    prepopulated_fields: dict[str, Any], form: forms.BaseForm, values: dict[str, Any]
) -> dict[str, Any]:
    """Fill empty prepopulated fields from their sources, like the admin JavaScript does."""
    result = dict(values)
    for target, sources in prepopulated_fields.items():
        if target not in form.fields or result.get(target):
            continue

        parts = [str(result[source]) for source in sources if result.get(source)]
        if not parts:
            continue

        field = form.fields[target]
        allow_unicode = bool(getattr(field, "allow_unicode", False))
        slug = slugify(" ".join(parts), allow_unicode=allow_unicode)
        max_length = getattr(field, "max_length", None)
        result[target] = slug[:max_length] if max_length else slug

    return result


def management_form(post: QueryDict, prefix: str, total: int, initial: int) -> None:
    """Write formset management form data."""
    post[f"{prefix}-TOTAL_FORMS"] = str(total)
    post[f"{prefix}-INITIAL_FORMS"] = str(initial)
    post[f"{prefix}-MIN_NUM_FORMS"] = "0"
    post[f"{prefix}-MAX_NUM_FORMS"] = "1000"
