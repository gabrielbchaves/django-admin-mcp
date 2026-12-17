from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from django.contrib.admin.models import ADDITION, CHANGE, DELETION, LogEntry
from django.contrib.admin.options import IncorrectLookupParameters
from django.contrib.admin.utils import flatten_fieldsets, lookup_field
from django.contrib.contenttypes.models import ContentType
from django.contrib.messages.storage.base import Message
from django.core.exceptions import (
    FieldDoesNotExist,
    ObjectDoesNotExist,
    PermissionDenied,
    SuspiciousOperation,
    ValidationError,
)
from django.db import models, transaction
from django.forms import BaseForm, ModelChoiceField, ModelMultipleChoiceField, MultiWidget
from django.forms.widgets import SplitDateTimeWidget
from django.http import HttpRequest, HttpResponseBase, QueryDict
from django.http.response import HttpResponseRedirectBase
from django.utils.datastructures import MultiValueDict
from django.utils.dateparse import parse_datetime
from django.utils.html import strip_tags
from django.utils.safestring import SafeData

from .conf import get_setting
from .serialization import field_value, form_initial_to_data, to_json

if TYPE_CHECKING:
    from collections.abc import Callable

    from django.contrib.admin import AdminSite, ModelAdmin

ACTION_FLAGS = {ADDITION: "addition", CHANGE: "change", DELETION: "deletion"}
ORDER_PARTS = 2
MAX_FILTER_CHOICES = 50
HISTORY_LIMIT = 50


def action_parts(entry: Any) -> tuple[Callable[..., Any], Any]:
    """Return ``(func, description)`` from an action tuple or a Django 6.1+ ``Action``."""
    if isinstance(entry, tuple):
        return entry[0], entry[2]

    return entry.func, entry.description


class ToolError(Exception):
    """An error reported back to the MCP client as a tool execution error."""

    def __init__(self, message: str, details: Any = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details


@dataclass(frozen=True)
class ToolSpec:
    """Static definition of an MCP tool backed by an admin operation."""

    name: str
    title: str
    description: str
    permission: str | None
    properties: dict[str, Any]
    required: tuple[str, ...]
    read_only: bool
    destructive: bool = False


class MessageCollector:
    """Minimal ``django.contrib.messages`` storage that keeps messages in memory."""

    def __init__(self) -> None:
        self.messages: list[Message] = []

    def add(self, level: int, message: Any, extra_tags: str = "") -> None:
        """Store a message emitted by an admin action."""
        self.messages.append(Message(level, message, extra_tags=extra_tags))

    def __iter__(self) -> Any:
        return iter(self.messages)

    def __len__(self) -> int:
        return len(self.messages)


MODEL_PROPERTY = {"type": "string", "description": "Model label, `app_label.model_name`."}
PK_PROPERTY = {"type": ["string", "integer"], "description": "Primary key of the object."}
DATA_PROPERTY = {
    "type": "object",
    "description": "Form field values keyed by field name, as returned by `describe_model`. "
    "Relations take primary keys; many-to-many fields take a list of primary keys.",
}

TOOL_SPECS = (
    ToolSpec(
        name="list_models",
        title="List admin models",
        description="List the models registered in the Django admin that you can access, "
        "with your add/change/delete/view permissions on each.",
        permission=None,
        properties={},
        required=(),
        read_only=True,
    ),
    ToolSpec(
        name="describe_model",
        title="Describe an admin model",
        description="Describe a model as configured in its ModelAdmin: form fields, readonly fields, "
        "list columns, search fields, filters with their choices, sortable columns and actions.",
        permission="view",
        properties={"model": MODEL_PROPERTY},
        required=("model",),
        read_only=True,
    ),
    ToolSpec(
        name="list_objects",
        title="List objects",
        description="List objects like the admin change list: search, filters, ordering and pagination "
        "behave exactly as in the admin.",
        permission="view",
        properties={
            "model": MODEL_PROPERTY,
            "search": {"type": "string", "description": "Search term, applied to the admin `search_fields`."},
            "filters": {
                "type": "object",
                "description": 'Change list filter query parameters, e.g. {"status__exact": "draft"}. '
                "See `describe_model` for the available filters.",
                "additionalProperties": {"type": ["string", "integer", "number", "boolean"]},
            },
            "ordering": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Sortable column names, prefixed with `-` for descending order.",
            },
            "page": {"type": "integer", "minimum": 1, "default": 1},
            "page_size": {"type": "integer", "minimum": 1},
        },
        required=("model",),
        read_only=True,
    ),
    ToolSpec(
        name="get_object",
        title="Get an object",
        description="Get one object with the fields shown on its admin change form.",
        permission="view",
        properties={"model": MODEL_PROPERTY, "pk": PK_PROPERTY},
        required=("model", "pk"),
        read_only=True,
    ),
    ToolSpec(
        name="get_object_history",
        title="Get object history",
        description="Get the admin change history (LogEntry) of an object.",
        permission="view",
        properties={"model": MODEL_PROPERTY, "pk": PK_PROPERTY},
        required=("model", "pk"),
        read_only=True,
    ),
    ToolSpec(
        name="create_object",
        title="Create an object",
        description="Create an object through the admin add form, with the same validation and hooks.",
        permission="add",
        properties={"model": MODEL_PROPERTY, "data": DATA_PROPERTY},
        required=("model", "data"),
        read_only=False,
    ),
    ToolSpec(
        name="update_object",
        title="Update an object",
        description="Update an object through the admin change form. Only the given fields change.",
        permission="change",
        properties={"model": MODEL_PROPERTY, "pk": PK_PROPERTY, "data": DATA_PROPERTY},
        required=("model", "pk", "data"),
        read_only=False,
    ),
    ToolSpec(
        name="delete_object",
        title="Delete an object",
        description="Delete an object, cascading like the admin delete view. Fails when related objects "
        "are protected or you lack permission to delete them.",
        permission="delete",
        properties={"model": MODEL_PROPERTY, "pk": PK_PROPERTY},
        required=("model", "pk"),
        read_only=False,
        destructive=True,
    ),
    ToolSpec(
        name="run_action",
        title="Run an admin action",
        description="Run an admin action (see `describe_model`) on the selected objects.",
        permission="action",
        properties={
            "model": MODEL_PROPERTY,
            "action": {"type": "string", "description": "Action name."},
            "pks": {"type": "array", "items": PK_PROPERTY, "minItems": 1},
        },
        required=("model", "action", "pks"),
        read_only=False,
        destructive=True,
    ),
)

SPECS_BY_NAME = {spec.name: spec for spec in TOOL_SPECS}


class AdminTools:
    """Admin operations exposed as MCP tools for one authenticated request."""

    def __init__(self, admin_site: AdminSite, request: HttpRequest) -> None:
        self.admin_site = admin_site
        self.request = request
        self._model_admins: dict[str, ModelAdmin[Any]] | None = None

    @property
    def model_admins(self) -> dict[str, ModelAdmin[Any]]:
        """Registered model admins the user can see, keyed by model label."""
        if self._model_admins is None:
            self._model_admins = {}
            for model, model_admin in self.admin_site._registry.items():
                if not model_admin.has_module_permission(self.request):
                    continue

                if not any(model_admin.get_model_perms(self.request).values()):
                    continue

                self._model_admins[model._meta.label_lower] = model_admin

        return self._model_admins

    def _models_with(self, permission: str | None) -> list[str]:
        result = []
        for label, model_admin in sorted(self.model_admins.items()):
            if permission is None:
                result.append(label)
            elif permission == "view":
                if model_admin.has_view_or_change_permission(self.request):
                    result.append(label)
            elif permission == "action":
                if model_admin.get_actions(self.request):
                    result.append(label)
            elif model_admin.get_model_perms(self.request).get(permission):
                result.append(label)

        return result

    def list_tools(self) -> list[dict[str, Any]]:
        """Return the MCP tool definitions available to the user."""
        tools = []
        for spec in TOOL_SPECS:
            labels = self._models_with(spec.permission)
            if spec.permission is not None and not labels:
                continue

            properties = copy.deepcopy(spec.properties)
            if "model" in properties:
                properties["model"]["enum"] = labels

            tools.append(
                {
                    "name": spec.name,
                    "title": spec.title,
                    "description": spec.description,
                    "inputSchema": {
                        "type": "object",
                        "properties": properties,
                        "required": list(spec.required),
                        "additionalProperties": False,
                    },
                    "annotations": {
                        "title": spec.title,
                        "readOnlyHint": spec.read_only,
                        "destructiveHint": spec.destructive,
                        "idempotentHint": spec.read_only,
                        "openWorldHint": False,
                    },
                }
            )

        return tools

    def call(self, name: str, arguments: dict[str, Any]) -> Any:
        """Run a tool by name."""
        handler: Callable[..., Any] = getattr(self, f"tool_{name}")
        spec = SPECS_BY_NAME[name]
        missing = [arg for arg in spec.required if arg not in arguments]
        if missing:
            msg = f"Missing required arguments: {', '.join(missing)}."
            raise ToolError(msg)

        unknown = sorted(set(arguments) - set(spec.properties))
        if unknown:
            msg = f"Unknown arguments: {', '.join(unknown)}."
            raise ToolError(msg)

        try:
            return handler(**arguments)
        except PermissionDenied as exc:
            raise ToolError(str(exc) or "Permission denied.") from exc
        except (ObjectDoesNotExist, SuspiciousOperation, IncorrectLookupParameters, ValueError) as exc:
            raise ToolError(str(exc) or exc.__class__.__name__) from exc

    def _get_model_admin(self, label: Any) -> ModelAdmin[Any]:
        model_admin = self.model_admins.get(str(label).lower())
        if model_admin is None:
            msg = f"Unknown model {label!r}."
            raise ToolError(msg)

        return model_admin

    def _get_object(self, model_admin: ModelAdmin[Any], pk: Any) -> models.Model:
        obj: models.Model | None = model_admin.get_object(self.request, str(pk))
        if obj is None:
            msg = f"{model_admin.opts.verbose_name} with pk {pk!r} does not exist."
            raise ToolError(msg)

        return obj

    def _changelist(self, model_admin: ModelAdmin[Any], params: QueryDict, page_size: int) -> Any:
        request = copy.copy(self.request)
        request.GET = params  # type: ignore[assignment]
        list_display = model_admin.get_list_display(request)
        changelist_class = model_admin.get_changelist(request)
        return changelist_class(
            request,
            model_admin.model,
            list_display,
            model_admin.get_list_display_links(request, list_display),
            model_admin.get_list_filter(request),
            model_admin.date_hierarchy,
            model_admin.get_search_fields(request),
            model_admin.get_list_select_related(request),
            page_size,
            model_admin.list_max_show_all,
            model_admin.list_editable,
            model_admin,
            model_admin.get_sortable_by(request),  # type: ignore[arg-type]
            model_admin.search_help_text,  # type: ignore[arg-type]
        )

    def _sortable_columns(self, changelist: Any) -> list[str]:
        sortable_by = changelist.sortable_by
        columns = []
        for field_name in changelist.list_display:
            if field_name == "action_checkbox":
                continue

            if sortable_by is not None and field_name not in sortable_by:
                continue

            if changelist.get_ordering_field(field_name) is not None:
                columns.append(field_name)

        return columns

    def _display_value(self, name: str, obj: models.Model, model_admin: ModelAdmin[Any]) -> Any:
        try:
            field, attr, value = lookup_field(name, obj, model_admin)
        except (AttributeError, ObjectDoesNotExist):
            return None

        if field is not None and field.many_to_many:
            return [to_json(pk) for pk in value.values_list("pk", flat=True)]

        if isinstance(value, SafeData):
            return strip_tags(str(value))

        if attr is not None and getattr(attr, "boolean", False):
            return None if value is None else bool(value)

        return to_json(value)

    def tool_list_models(self) -> Any:
        """List registered models visible to the user."""
        models_ = []
        for label, model_admin in sorted(self.model_admins.items()):
            opts = model_admin.opts
            models_.append(
                {
                    "model": label,
                    "app_label": opts.app_label,
                    "app_verbose_name": str(opts.app_config.verbose_name),
                    "verbose_name": str(opts.verbose_name),
                    "verbose_name_plural": str(opts.verbose_name_plural),
                    "permissions": model_admin.get_model_perms(self.request),
                }
            )

        return {"models": models_}

    def tool_describe_model(self, model: str) -> Any:
        """Describe the admin configuration of a model."""
        model_admin = self._get_model_admin(model)
        if not model_admin.has_view_or_change_permission(self.request):
            msg = "You do not have permission to view this model."
            raise ToolError(msg)

        changelist = self._changelist(model_admin, QueryDict(), int(get_setting("DEFAULT_PAGE_SIZE")))
        filters = []
        for spec in changelist.filter_specs:
            choices = []
            for choice in list(spec.choices(changelist))[:MAX_FILTER_CHOICES]:
                query = QueryDict(choice["query_string"].lstrip("?"))
                choices.append(
                    {
                        "display": to_json(choice["display"]),
                        "filters": {key: query[key] for key in query},
                    }
                )

            filters.append({"title": to_json(spec.title), "choices": choices})

        result: dict[str, Any] = {
            "model": model_admin.opts.label_lower,
            "verbose_name": str(model_admin.opts.verbose_name),
            "permissions": model_admin.get_model_perms(self.request),
            "list_display": [name for name in changelist.list_display if name != "action_checkbox"],
            "sortable_columns": self._sortable_columns(changelist),
            "search_fields": list(model_admin.get_search_fields(self.request)),
            "filters": filters,
            "date_hierarchy": model_admin.date_hierarchy,
            "actions": [
                {"name": name, "description": to_json(action_parts(entry)[1])}
                for name, entry in model_admin.get_actions(self.request).items()
            ],
            "readonly_fields": list(model_admin.get_readonly_fields(self.request)),
        }
        if model_admin.has_add_permission(self.request):
            form_class = model_admin.get_form(self.request, None, change=False)
            result["add_form_fields"] = self._describe_form(form_class())

        if model_admin.has_change_permission(self.request):
            form_class = model_admin.get_form(self.request, None, change=True)
            result["change_form_fields"] = self._describe_form(form_class())

        return result

    def _describe_form(self, form: BaseForm) -> list[dict[str, Any]]:
        fields = []
        for name, field in form.fields.items():
            description: dict[str, Any] = {
                "name": name,
                "label": to_json(field.label) if field.label else name,
                "type": field.__class__.__name__,
                "required": field.required,
                "help_text": strip_tags(str(field.help_text)) if field.help_text else "",
            }
            if field.disabled:
                description["disabled"] = True

            if isinstance(field, ModelChoiceField):
                description["related_model"] = field.queryset.model._meta.label_lower  # type: ignore[union-attr]
                description["multiple"] = isinstance(field, ModelMultipleChoiceField)
            elif choices := getattr(field, "choices", None):
                description["choices"] = [
                    {"value": to_json(value), "label": to_json(label)}
                    for value, label in list(choices)[:MAX_FILTER_CHOICES]
                    if not isinstance(label, list | tuple)
                ]

            if (max_length := getattr(field, "max_length", None)) is not None:
                description["max_length"] = max_length

            fields.append(description)

        return fields

    def tool_list_objects(
        self,
        model: str,
        search: str | None = None,
        filters: dict[str, Any] | None = None,
        ordering: list[str] | None = None,
        page: int = 1,
        page_size: int | None = None,
    ) -> Any:
        """List objects through the admin change list."""
        model_admin = self._get_model_admin(model)
        if not model_admin.has_view_or_change_permission(self.request):
            msg = "You do not have permission to view this model."
            raise ToolError(msg)

        max_page_size = int(get_setting("MAX_PAGE_SIZE"))
        size = max(1, min(int(page_size or get_setting("DEFAULT_PAGE_SIZE")), max_page_size))
        params = QueryDict(mutable=True)
        for key, value in (filters or {}).items():
            if key in {"p", "o", "q", "e", "_to_field", "_popup", "all"}:
                msg = f"Reserved filter parameter {key!r}."
                raise ToolError(msg)

            params[key] = ("1" if value else "0") if isinstance(value, bool) else str(value)

        if search:
            params["q"] = search

        params["p"] = str(int(page))
        if ordering:
            changelist = self._changelist(model_admin, QueryDict(), size)
            sortable = self._sortable_columns(changelist)
            positions = []
            for item in ordering:
                name = item.removeprefix("-")
                if name not in sortable:
                    msg = f"Column {name!r} is not sortable. Sortable columns: {', '.join(sortable)}."
                    raise ToolError(msg)

                index = changelist.list_display.index(name)
                positions.append(f"{'-' if item.startswith('-') else ''}{index}")

            params["o"] = ".".join(positions)

        params._mutable = False
        changelist = self._changelist(model_admin, params, size)
        columns = [name for name in changelist.list_display if name != "action_checkbox"]
        results = [
            {
                "pk": to_json(obj.pk),
                "str": str(obj),
                "fields": {name: self._display_value(name, obj, model_admin) for name in columns},
            }
            for obj in changelist.result_list
        ]
        return {
            "model": model_admin.opts.label_lower,
            "count": changelist.result_count,
            "total_count": changelist.full_result_count,
            "page": changelist.page_num,
            "page_size": size,
            "num_pages": changelist.paginator.num_pages,
            "columns": columns,
            "results": results,
        }

    def tool_get_object(self, model: str, pk: Any) -> Any:
        """Return one object with its change form fields."""
        model_admin = self._get_model_admin(model)
        obj = self._get_object(model_admin, pk)
        if not model_admin.has_view_or_change_permission(self.request, obj):
            msg = "You do not have permission to view this object."
            raise ToolError(msg)

        fields: dict[str, Any] = {}
        for name in flatten_fieldsets(model_admin.get_fieldsets(self.request, obj)):
            try:
                field = model_admin.opts.get_field(name)
            except FieldDoesNotExist:
                fields[name] = self._display_value(name, obj, model_admin)
            else:
                fields[name] = field_value(obj, field)  # type: ignore[arg-type]

        return {
            "model": model_admin.opts.label_lower,
            "pk": to_json(obj.pk),
            "str": str(obj),
            "fields": fields,
            "readonly_fields": list(model_admin.get_readonly_fields(self.request, obj)),
            "permissions": {
                "change": model_admin.has_change_permission(self.request, obj),
                "delete": model_admin.has_delete_permission(self.request, obj),
            },
        }

    def tool_get_object_history(self, model: str, pk: Any) -> Any:
        """Return the LogEntry history of an object."""
        model_admin = self._get_model_admin(model)
        obj = self._get_object(model_admin, pk)
        if not model_admin.has_view_or_change_permission(self.request, obj):
            msg = "You do not have permission to view this object."
            raise ToolError(msg)

        entries = (
            LogEntry.objects.filter(
                object_id=str(obj.pk),
                content_type=ContentType.objects.get_for_model(model_admin.model, for_concrete_model=False),
            )
            .select_related("user")
            .order_by("-action_time")[:HISTORY_LIMIT]
        )
        return {
            "model": model_admin.opts.label_lower,
            "pk": to_json(obj.pk),
            "history": [
                {
                    "action_time": entry.action_time.isoformat(),
                    "user": str(entry.user),
                    "action": ACTION_FLAGS.get(entry.action_flag, str(entry.action_flag)),
                    "change_message": entry.get_change_message(),
                }
                for entry in entries
            ],
        }

    def _form_data(self, form: BaseForm, values: dict[str, Any]) -> dict[str, Any]:
        unknown = sorted(set(values) - set(form.fields))
        if unknown:
            msg = f"Fields not editable in this form: {', '.join(unknown)}."
            raise ToolError(msg, {"editable_fields": list(form.fields)})

        data: dict[str, Any] = {}
        for name, value in values.items():
            widget = form.fields[name].widget
            html_name = form.add_prefix(name)
            if isinstance(widget, MultiWidget):
                for index, part in enumerate(self._widget_parts(widget, value)):
                    data[f"{html_name}_{index}"] = part

            else:
                data[html_name] = value

        return data

    def _widget_parts(self, widget: MultiWidget, value: Any) -> list[Any]:
        if isinstance(value, list | tuple):
            return list(value)

        parsed = value
        if isinstance(widget, SplitDateTimeWidget) and isinstance(value, str):
            parsed = parse_datetime(value) or value

        if isinstance(parsed, str):
            return [parsed]

        return list(widget.decompress(parsed) or [])

    def _raise_form_errors(self, form: BaseForm) -> None:
        msg = "The form is not valid."
        raise ToolError(msg, form.errors.get_json_data())

    def tool_create_object(self, model: str, data: dict[str, Any]) -> Any:
        """Create an object through the admin add form."""
        model_admin = self._get_model_admin(model)
        if not model_admin.has_add_permission(self.request):
            msg = "You do not have permission to add this model."
            raise ToolError(msg)

        form_class = model_admin.get_form(self.request, None, change=False)
        form = form_class(data=self._form_data(form_class(), data), files=MultiValueDict())
        if not form.is_valid():
            self._raise_form_errors(form)

        with transaction.atomic(using=model_admin.model._default_manager.db):
            obj = model_admin.save_form(self.request, form, change=False)
            model_admin.save_model(self.request, obj, form, change=False)
            model_admin.save_related(self.request, form, formsets=[], change=False)
            change_message = model_admin.construct_change_message(self.request, form, None, add=True)
            model_admin.log_addition(self.request, obj, change_message)

        return {"model": model_admin.opts.label_lower, "pk": to_json(obj.pk), "str": str(obj)}

    def tool_update_object(self, model: str, pk: Any, data: dict[str, Any]) -> Any:
        """Update an object through the admin change form."""
        model_admin = self._get_model_admin(model)
        obj = self._get_object(model_admin, pk)
        if not model_admin.has_change_permission(self.request, obj):
            msg = "You do not have permission to change this object."
            raise ToolError(msg)

        form_class = model_admin.get_form(self.request, obj, change=True)
        unbound = form_class(instance=obj)
        current = {
            name: form_initial_to_data(unbound[name].initial)
            for name, field in unbound.fields.items()
            if not field.disabled and not field.widget.needs_multipart_form
        }
        form = form_class(
            data=self._form_data(unbound, {**current, **data}), files=MultiValueDict(), instance=obj
        )
        if not form.is_valid():
            self._raise_form_errors(form)

        with transaction.atomic(using=model_admin.model._default_manager.db):
            obj = model_admin.save_form(self.request, form, change=True)
            model_admin.save_model(self.request, obj, form, change=True)
            model_admin.save_related(self.request, form, formsets=[], change=True)
            change_message = model_admin.construct_change_message(self.request, form, None)
            model_admin.log_change(self.request, obj, change_message)

        return {
            "model": model_admin.opts.label_lower,
            "pk": to_json(obj.pk),
            "str": str(obj),
            "changed_fields": form.changed_data,
        }

    def tool_delete_object(self, model: str, pk: Any) -> Any:
        """Delete an object like the admin delete view."""
        model_admin = self._get_model_admin(model)
        obj = self._get_object(model_admin, pk)
        if not model_admin.has_delete_permission(self.request, obj):
            msg = "You do not have permission to delete this object."
            raise ToolError(msg)

        _deleted, model_count, perms_needed, protected = model_admin.get_deleted_objects([obj], self.request)
        if perms_needed:
            msg = "You do not have permission to delete related objects."
            raise ToolError(msg, {"missing_permissions": sorted(str(p) for p in perms_needed)})

        if protected:
            msg = "Deleting this object would require deleting protected related objects."
            raise ToolError(msg, {"protected": [strip_tags(str(p)) for p in protected]})

        result = {"model": model_admin.opts.label_lower, "pk": to_json(obj.pk), "str": str(obj)}
        with transaction.atomic(using=model_admin.model._default_manager.db):
            model_admin.log_deletions(self.request, [obj])  # type: ignore[arg-type]
            model_admin.delete_model(self.request, obj)

        return {**result, "deleted": {str(k): v for k, v in model_count.items()}}

    def tool_run_action(self, model: str, action: str, pks: list[Any]) -> Any:
        """Run an admin action on the selected objects."""
        model_admin = self._get_model_admin(model)
        actions = model_admin.get_actions(self.request)
        if action not in actions:
            msg = f"Unknown action {action!r}. Available actions: {', '.join(actions)}."
            raise ToolError(msg)

        queryset = model_admin.get_queryset(self.request).filter(pk__in=[str(pk) for pk in pks])
        if not queryset.exists():
            msg = "None of the selected objects exist."
            raise ToolError(msg)

        post = QueryDict(mutable=True)
        post["action"] = action
        post["post"] = "yes"
        post.setlist("_selected_action", [str(pk) for pk in pks])
        request = copy.copy(self.request)
        request.POST = post  # type: ignore[assignment]
        request.method = "POST"
        collector = MessageCollector()
        request._messages = collector  # type: ignore[attr-defined]
        func = action_parts(actions[action])[0]
        try:
            response = func(model_admin, request, queryset)
        except ValidationError as exc:
            raise ToolError("; ".join(exc.messages)) from exc

        messages = [{"level": m.level_tag or str(m.level), "message": str(m.message)} for m in collector]
        result: dict[str, Any] = {
            "model": model_admin.opts.label_lower,
            "action": action,
            "messages": messages,
        }
        if isinstance(response, HttpResponseRedirectBase):
            result["redirect"] = response.url
        elif isinstance(response, HttpResponseBase):
            msg = "The action needs an interactive admin page and cannot run over MCP."
            raise ToolError(msg, {"status_code": response.status_code, "messages": messages})

        return result
