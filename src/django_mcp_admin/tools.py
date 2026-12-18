from __future__ import annotations

import copy
import json
import sys
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

from django.contrib.admin.exceptions import DisallowedModelAdminLookup
from django.contrib.admin.filters import (
    AllValuesFieldListFilter,
    BooleanFieldListFilter,
    ChoicesFieldListFilter,
    DateFieldListFilter,
    EmptyFieldListFilter,
    FieldListFilter,
    RelatedFieldListFilter,
    SimpleListFilter,
)
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.contrib.admin.models import ADDITION, CHANGE, DELETION, LogEntry
from django.contrib.admin.options import IncorrectLookupParameters
from django.contrib.admin.utils import (
    flatten_fieldsets,
    get_fields_from_path,
    label_for_field,
    lookup_field,
    model_format_dict,
)
from django.contrib.admin.widgets import ForeignKeyRawIdWidget, ManyToManyRawIdWidget
from django.contrib.auth import SESSION_KEY, update_session_auth_hash
from django.contrib.contenttypes.models import ContentType
from django.contrib.messages.storage.base import Message
from django.core.exceptions import (
    BadRequest,
    FieldDoesNotExist,
    ImproperlyConfigured,
    ObjectDoesNotExist,
    PermissionDenied,
    SuspiciousOperation,
    ValidationError,
)
from django.core.paginator import Paginator
from django.db import models, router, transaction
from django.forms import ModelChoiceField, ModelMultipleChoiceField
from django.forms.formsets import DELETION_FIELD_NAME, ORDERING_FIELD_NAME, all_valid
from django.http import Http404, HttpRequest, HttpResponseBase, QueryDict
from django.http.response import HttpResponseRedirectBase
from django.utils.datastructures import MultiValueDict
from django.utils.html import strip_tags
from django.utils.safestring import SafeData
from django.views.decorators.debug import sensitive_variables

from . import outputs
from .conf import get_setting
from .formdata import (
    FormDataError,
    current_values,
    encode_field,
    encode_form,
    management_form,
    prepopulate,
    unwrap_widget,
)
from .publication import publish_schema
from .readschema import (
    compact_refs,
    generic_fks,
    generic_ref_schema,
    model_field_read_schema,
    model_metadata,
    schema_digest,
)
from .responses import ResponseTooLargeError, describe_response
from .schema import editable_fields, form_schema, model_field_schema, omit_instead_of_null, pk_schema
from .serialization import (
    dump_json,
    field_value,
    generic_ref,
    is_password_field,
    password_summary,
    ref,
    to_json,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from django.contrib.admin import AdminSite, ModelAdmin
    from django.contrib.admin.options import InlineModelAdmin

ACTION_FLAGS = {ADDITION: "addition", CHANGE: "change", DELETION: "deletion"}
MAX_FILTER_CHOICES = 50
HISTORY_LIMIT = 50
AUTOCOMPLETE_PAGE_SIZE = 20
RESERVED_PARAMS = {"p", "o", "q", "e", "_to_field", "_popup", "_changelist_filters", "all"}
MCP_DENIED = "This operation is not available through MCP for this model."
DOCUMENTED_FIRST = ("list", "get", "create", "update", "bulk_edit")
PER_MODEL_REPLACED = {"describe_model", "list_objects", "get_object", "run_action"}
SEARCH_LOOKUPS = {"^": "istartswith", "=": "iexact", "@": "search"}
UNAVAILABLE_REASONS = {
    "describe_model": "Needs view or change permission.",
    "list_objects": "Needs view or change permission.",
    "get_object": "Needs view or change permission.",
    "get_object_history": "Needs view or change permission.",
    "autocomplete": (
        "Needs add or change permission: the admin only offers relation lookups in its add and change "
        "forms. Search the related model with `list_objects` instead."
    ),
    "delete_object": "Needs delete permission.",
    "run_action": "No admin action is available to you on this model.",
    "change_password": "Only for user admins, with change permission.",
    "create": "Needs add permission.",
    "update": "Needs change permission.",
    "bulk_edit": "Needs change permission and `list_editable` columns.",
}
FILTER_VALUE_TYPES = ["string", "integer", "number", "boolean"]
DATE_FORMATS = {"DateTimeField": "date-time", "DateField": "date"}
IS_NULL_SCHEMA: dict[str, Any] = {
    "enum": ["True", "False"],
    "description": "`True` keeps the objects without a value, `False` those with one.",
}
STATIC_FILTERS = (BooleanFieldListFilter, ChoicesFieldListFilter, EmptyFieldListFilter, SimpleListFilter)
DISABLED_REASON = "Disabled by the `DJANGO_MCP_ADMIN` settings or the ModelAdmin `mcp_has_permission` hook."


def static_choices(spec: Any) -> bool:
    """Tell whether the choices of a list filter are fixed rather than read from the current data.

    Choice, boolean and empty-value filters and ``SimpleListFilter`` lookups are fixed; date, related and
    all-values filters are not. A filter class says otherwise with a ``mcp_static_choices`` attribute.
    """
    declared = getattr(spec, "mcp_static_choices", None)
    return isinstance(spec, STATIC_FILTERS) if declared is None else bool(declared)


def action_description(entry: Any, opts: Any) -> str:
    """Interpolate an action description with the model names, like the admin action menu."""
    description = str(action_parts(entry)[1])
    try:
        return description % model_format_dict(opts)
    except (KeyError, TypeError, ValueError):
        return description


def action_parts(entry: Any) -> tuple[Callable[..., Any], Any]:
    """Return ``(func, description)`` from an action tuple or a Django 6.1+ ``Action``."""
    if isinstance(entry, tuple):
        return entry[0], entry[2]

    return entry.func, entry.description


def tool_label(label: str) -> str:
    """Turn a model label into a tool name fragment."""
    return label.replace(".", "_")


class UnknownToolError(LookupError):
    """Raised when a tool does not exist or is not available to the user."""


class ToolError(Exception):
    """An error reported back to the MCP client as a tool execution error."""

    def __init__(self, message: str, details: Any = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details


class MessageCollector:
    """Minimal ``django.contrib.messages`` storage that keeps messages in memory."""

    def __init__(self) -> None:
        self.messages: list[Message] = []

    def add(self, level: int, message: Any, extra_tags: str = "") -> None:
        """Store a message emitted by the admin."""
        self.messages.append(Message(level, message, extra_tags=extra_tags))

    def __iter__(self) -> Iterator[Message]:
        return iter(self.messages)

    def __len__(self) -> int:
        return len(self.messages)

    def as_json(self) -> list[dict[str, str]]:
        """Return the collected messages as JSON data."""
        return [{"level": m.level_tag or str(m.level), "message": strip_tags(str(m.message))} for m in self]


@dataclass
class Tool:
    """An MCP tool definition and the handler that runs it."""

    name: str
    title: str
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    handler: Callable[..., Any]
    read_only: bool
    destructive: bool = False
    bound: dict[str, Any] = field(default_factory=dict)
    kind: str = ""
    doc: str = ""
    doc_summary: str = ""
    returns: str = ""

    def definition(self, *, output_schema: bool = True) -> dict[str, Any]:
        """Return the ``tools/list`` entry."""
        definition = {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": self.input_schema,
            "outputSchema": self.output_schema,
            "annotations": {
                "title": self.title,
                "readOnlyHint": self.read_only,
                "destructiveHint": self.destructive,
                "idempotentHint": self.read_only,
                "openWorldHint": False,
            },
        }
        if not output_schema:
            del definition["outputSchema"]
            definition["description"] = f"{self.description}{self.returns}"

        return definition


def _input(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required

    return {**schema, "additionalProperties": False}


def _has_models(tool: Tool) -> bool:
    model = tool.input_schema["properties"].get("model")
    return model is None or bool(model["enum"])


def _model_enum(labels: list[str]) -> dict[str, Any]:
    return {"type": "string", "enum": labels, "description": "Model label, `app_label.model_name`."}


DESCRIPTIONS = {
    "list_models": (
        "List the models registered in the Django admin that you can access, with your "
        "add/change/delete/view permissions on each."
    ),
    "describe_model": (
        "Describe a model as configured in its models and ModelAdmin: the read schema of every displayed "
        "field (types, labels, help texts, choices, relations, readonly reasons), JSON Schemas of the add "
        "and change forms and inlines, list columns with their labels, search fields and what they search, "
        "filters with their choices and parameters, date hierarchy, ordering, unique constraints, actions, "
        "the model tools and why other tools are not available."
    ),
    "list_objects": (
        "List objects like the admin change list: search, filters (including date hierarchy parameters "
        "such as `published_at__year`), ordering and pagination behave exactly as in the admin."
    ),
    "get_object": (
        "Get one object with the fields of its admin change form, its inline rows and its `view_on_site` URL."
    ),
    "get_object_history": ("Get the admin change history (LogEntry) of an object."),
    "autocomplete": (
        "Search the objects a foreign key or many-to-many field of a form accepts. Uses the admin "
        "autocomplete view for `autocomplete_fields`. Other fields search with the related ModelAdmin "
        "`get_search_results` when you can view the related model, and match the labels otherwise; "
        "`raw_id_fields` require that permission. Only models you can add or change are listed, because the "
        "admin only offers lookups in its add and change forms; search view-only models with `list_objects`."
    ),
    "delete_object": (
        "Delete an object, cascading like the admin delete view. Fails when related objects are protected"
        " or you lack permission to delete them."
    ),
    "run_action": (
        "Run an admin action (see `describe_model`) on the selected objects. Actions that show an "
        "intermediate page (like `delete_selected`) return `status: page` with the page text and form "
        "fields: call again with `confirm: true` and any `form_data` to proceed. Actions that return a "
        "file return it base64-encoded."
    ),
    "change_password": ("Set or disable the password of a user, like the admin password change form."),
}

PK_ARG = {"type": ["string", "integer"], "description": "Primary key of the object."}


@dataclass
class InlineInfo:
    """An inline formset of a change form, with the prefix the admin gives it."""

    prefix: str
    formset_class: Any
    inline: InlineModelAdmin[Any, Any]


class AdminTools:
    """Admin operations exposed as MCP tools for one authenticated request."""

    def __init__(self, admin_site: AdminSite, request: HttpRequest) -> None:
        self.admin_site = admin_site
        self.messages = MessageCollector()
        self.request = copy.copy(request)
        self.request._messages = self.messages  # type: ignore[attr-defined]
        self._model_admins: dict[str, ModelAdmin[Any]] | None = None
        self._tools: dict[str, Tool] | None = None
        self._per_model: bool | None = None

    @property
    def model_admins(self) -> dict[str, ModelAdmin[Any]]:
        """Registered model admins the user can see, keyed by model label."""
        if self._model_admins is None:
            self._model_admins = {}
            excluded = {str(label).lower() for label in get_setting("EXCLUDE_MODELS")}
            for model, model_admin in self.admin_site._registry.items():
                if model._meta.label_lower in excluded or model._meta.app_label.lower() in excluded:
                    continue

                if not model_admin.has_module_permission(self.request):
                    continue

                if not any(model_admin.get_model_perms(self.request).values()):
                    continue

                self._model_admins[model._meta.label_lower] = model_admin

            self._model_admins = dict(sorted(self._model_admins.items()))

        return self._model_admins

    def _sub_request(
        self,
        method: str,
        get: QueryDict | None = None,
        post: QueryDict | None = None,
        files: MultiValueDict[str, Any] | None = None,
    ) -> HttpRequest:
        request = copy.copy(self.request)
        request.method = method
        request.GET = get if get is not None else QueryDict()  # type: ignore[assignment]
        request.POST = post if post is not None else QueryDict()  # type: ignore[assignment]
        request._files = files if files is not None else MultiValueDict()  # type: ignore[attr-defined]
        return request

    def _mcp_allowed(self, model_admin: ModelAdmin[Any], tool: str, obj: models.Model | None = None) -> bool:
        hook = getattr(model_admin, "mcp_has_permission", None)
        return hook is None or bool(hook(self.request, tool, obj))

    def _require_mcp(self, model_admin: ModelAdmin[Any], tool: str, obj: models.Model | None = None) -> None:
        if not self._mcp_allowed(model_admin, tool, obj):
            raise PermissionDenied(MCP_DENIED)

    def _can_add(self, model_admin: ModelAdmin[Any]) -> bool:
        if not model_admin.has_add_permission(self.request):
            return False

        auth_admin = sys.modules.get("django.contrib.auth.admin")
        if auth_admin is not None and isinstance(model_admin, auth_admin.UserAdmin):
            return bool(model_admin.has_change_permission(self.request))

        return True

    def _labels(self, tool: str, check: Callable[[ModelAdmin[Any]], bool]) -> list[str]:
        return [
            label
            for label, model_admin in self.model_admins.items()
            if check(model_admin) and self._mcp_allowed(model_admin, tool)
        ]

    def tools(self, *, with_schemas: bool = True) -> dict[str, Tool]:
        """Return the tools available to the user, keyed by name."""
        if self._tools is not None and with_schemas:
            return self._tools

        if with_schemas and self._per_model is None and get_setting("TOOL_MODE") == "auto":
            self._per_model = True
            candidate = self._build_tools(with_schemas=True)
            size = len(dump_json(self._definitions(candidate)))
            if size <= int(get_setting("MAX_TOOLS_LIST_BYTES")):
                self._tools = candidate
                return candidate

            self._per_model = False

        result = self._build_tools(with_schemas=with_schemas)
        if with_schemas:
            self._tools = result

        return result

    def _build_tools(self, *, with_schemas: bool) -> dict[str, Tool]:
        tools = [tool for tool in self._generic_tools(with_schemas=with_schemas) if tool is not None]
        for label, model_admin in self.model_admins.items():
            tools.extend(self._model_tools(label, model_admin, with_schemas=with_schemas))

        if self.per_model:
            for label, model_admin in self.model_admins.items():
                tools.extend(self._read_tools(label, model_admin, with_schemas=with_schemas))

            replaced = PER_MODEL_REPLACED - (
                {"describe_model"} if self.output_mode == outputs.NONE else set()
            )
            tools = [tool for tool in tools if tool.name not in replaced]

        excluded = {str(name) for name in get_setting("EXCLUDE_TOOLS")}
        available = [tool for tool in tools if tool.name not in excluded and tool.kind not in excluded]
        documented: dict[str, Tool] = {}
        summarised = [tool for tool in available if tool.doc and tool.doc != tool.doc_summary]
        for tool in sorted(summarised, key=lambda tool: DOCUMENTED_FIRST.index(tool.kind)):
            first = documented.setdefault(tool.bound["label"], tool)
            if first is not tool:
                tool.description = tool.description.replace(
                    tool.doc, f"{tool.doc_summary} More about the model in `{first.name}`."
                )

        return {tool.name: tool for tool in available}

    @property
    def output_mode(self) -> str:
        """How output schemas are published: ``full``, ``compact`` or ``none``."""
        mode = str(get_setting("OUTPUT_SCHEMA"))
        if mode not in outputs.MODES:
            msg = f"DJANGO_MCP_ADMIN['OUTPUT_SCHEMA'] must be one of {', '.join(outputs.MODES)}."
            raise ImproperlyConfigured(msg)

        return mode

    def _output(self, name: str) -> dict[str, Any]:
        return outputs.repeated(name, self.output_mode)

    def _definitions(self, tools: dict[str, Tool]) -> list[dict[str, Any]]:
        with_output = self.output_mode != outputs.NONE
        definitions = [tool.definition(output_schema=with_output) for tool in tools.values()]
        for definition in definitions:
            for key in ("inputSchema", "outputSchema"):
                if key in definition:
                    definition[key] = publish_schema(definition[key])

        return definitions

    @property
    def per_model(self) -> bool:
        """Whether reads and actions are exposed as one tool per model."""
        if self._per_model is None:
            mode = get_setting("TOOL_MODE")
            if mode == "auto":
                self.tools()
                return bool(self._per_model)

            self._per_model = mode == "per_model"

        return self._per_model

    def list_tools(self) -> list[dict[str, Any]]:
        """Return the MCP tool definitions available to the user."""
        return self._definitions(self.tools())

    @sensitive_variables()
    def call(self, name: str, arguments: dict[str, Any]) -> Any:
        """Run a tool by name."""
        tool = self.tools(with_schemas=False).get(name)
        if tool is None:
            raise UnknownToolError(name)

        tool = self.tools()[name]
        schema = tool.input_schema
        missing = [arg for arg in schema.get("required", []) if arg not in arguments]
        if missing:
            msg = f"Missing required arguments: {', '.join(missing)}."
            raise ToolError(msg)

        unknown = sorted(set(arguments) - set(schema["properties"]))
        if unknown:
            msg = f"Unknown arguments: {', '.join(unknown)}."
            raise ToolError(msg)

        try:
            return tool.handler(**tool.bound, **arguments)
        except PermissionDenied as exc:
            raise ToolError(str(exc) or "Permission denied.") from exc
        except (FormDataError, ResponseTooLargeError, DisallowedModelAdminLookup) as exc:
            raise ToolError(str(exc)) from exc
        except (ObjectDoesNotExist, Http404) as exc:
            msg = "Object not found."
            raise ToolError(msg) from exc
        except IncorrectLookupParameters as exc:
            msg = "Invalid filter parameters."
            raise ToolError(msg) from exc
        except (SuspiciousOperation, BadRequest, ValueError, TypeError) as exc:
            msg = "Invalid arguments."
            raise ToolError(msg) from exc

    def _per_model_output(
        self, base: dict[str, Any], labels: list[str], then: Callable[[ModelAdmin[Any]], dict[str, Any]]
    ) -> dict[str, Any]:
        schema = copy.deepcopy(base)
        schema["allOf"] = [
            {
                "if": {"type": "object", "properties": {"model": {"const": label}}, "required": ["model"]},
                "then": then(self.model_admins[label]),
            }
            for label in labels
        ]
        return compact_refs(schema, terse=self.output_mode != outputs.FULL)

    def _generic_tools(self, *, with_schemas: bool = True) -> list[Tool | None]:
        def can_view(model_admin: ModelAdmin[Any]) -> bool:
            return bool(model_admin.has_view_or_change_permission(self.request))

        describable = self._labels("describe_model", can_view)
        listable = self._labels("list_objects", can_view)
        gettable = self._labels("get_object", can_view)
        with_history = self._labels("get_object_history", can_view)
        deletable = self._labels("delete_object", lambda ma: ma.has_delete_permission(self.request))
        with_actions = self._labels(
            "run_action", lambda ma: can_view(ma) and bool(ma.get_actions(self.request))
        )
        writable = self._labels(
            "autocomplete", lambda ma: self._can_add(ma) or ma.has_change_permission(self.request)
        )
        passwords = self._labels(
            "change_password",
            lambda ma: hasattr(ma, "change_password_form") and ma.has_change_permission(self.request),
        )
        model_arg = _model_enum
        tools: list[Tool | None] = [
            Tool(
                name="list_models",
                title="List admin models",
                description=DESCRIPTIONS["list_models"],
                input_schema=_input({}, []),
                output_schema=outputs.LIST_MODELS,
                handler=self.tool_list_models,
                read_only=True,
            )
        ]
        if describable or listable or gettable or with_history:
            tools += [
                Tool(
                    name="describe_model",
                    title="Describe an admin model",
                    description=DESCRIPTIONS["describe_model"],
                    input_schema=_input({"model": model_arg(describable)}, ["model"]),
                    output_schema=outputs.DESCRIBE_MODEL,
                    handler=self.tool_describe_model,
                    read_only=True,
                ),
                Tool(
                    name="list_objects",
                    title="List objects",
                    description=DESCRIPTIONS["list_objects"],
                    input_schema=_input(
                        {
                            "model": model_arg(listable),
                            "search": {
                                "type": "string",
                                "description": "Search term for the admin `search_fields`.",
                            },
                            "filters": {
                                "type": "object",
                                "description": "Change list query parameters, e.g. "
                                '{"status__exact": "draft"}. '
                                "See `describe_model` for the available filters.",
                                "additionalProperties": {"type": ["string", "integer", "number", "boolean"]},
                            },
                            "ordering": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "Sortable column names, prefixed with `-` for "
                                "descending order.",
                            },
                            "page": {"type": "integer", "minimum": 1, "default": 1},
                            "page_size": {"type": "integer", "minimum": 1},
                        },
                        ["model"],
                    ),
                    output_schema=self._per_model_output(
                        outputs.LIST_OBJECTS,
                        listable,
                        lambda ma: {
                            "type": "object",
                            "properties": {
                                "results": {
                                    "type": "array",
                                    "items": {
                                        "type": "object",
                                        "properties": {
                                            "fields": {
                                                "type": "object",
                                                "properties": {
                                                    c["name"]: c["schema"] for c in self._columns(ma)
                                                },
                                            }
                                        },
                                    },
                                }
                            },
                        },
                    )
                    if with_schemas
                    else outputs.LIST_OBJECTS,
                    handler=self.tool_list_objects,
                    read_only=True,
                ),
                Tool(
                    name="get_object",
                    title="Get an object",
                    description=DESCRIPTIONS["get_object"],
                    input_schema=_input({"model": model_arg(gettable), "pk": PK_ARG}, ["model", "pk"]),
                    output_schema=self._per_model_output(
                        outputs.GET_OBJECT,
                        gettable,
                        lambda ma: {"type": "object", "properties": {"fields": self._model_read_schema(ma)}},
                    )
                    if with_schemas
                    else outputs.GET_OBJECT,
                    handler=self.tool_get_object,
                    read_only=True,
                ),
                Tool(
                    name="get_object_history",
                    title="Get object history",
                    description=DESCRIPTIONS["get_object_history"],
                    input_schema=_input({"model": model_arg(with_history), "pk": PK_ARG}, ["model", "pk"]),
                    output_schema=outputs.HISTORY,
                    handler=self.tool_get_object_history,
                    read_only=True,
                ),
            ]

        if writable:
            tools.append(
                Tool(
                    name="autocomplete",
                    title="Find values for a relation field",
                    description=DESCRIPTIONS["autocomplete"],
                    input_schema=_input(
                        {
                            "model": model_arg(writable),
                            "field": {"type": "string", "description": "Relation field name on `model`."},
                            "term": {"type": "string", "default": ""},
                            "page": {"type": "integer", "minimum": 1, "default": 1},
                        },
                        ["model", "field"],
                    ),
                    output_schema=outputs.AUTOCOMPLETE,
                    handler=self.tool_autocomplete,
                    read_only=True,
                )
            )

        if deletable:
            tools.append(
                Tool(
                    name="delete_object",
                    title="Delete an object",
                    description=DESCRIPTIONS["delete_object"],
                    input_schema=_input({"model": model_arg(deletable), "pk": PK_ARG}, ["model", "pk"]),
                    output_schema=outputs.DELETE_RESULT,
                    handler=self.tool_delete_object,
                    read_only=False,
                    destructive=True,
                )
            )

        if with_actions:
            tools.append(
                Tool(
                    name="run_action",
                    title="Run an admin action",
                    description=DESCRIPTIONS["run_action"],
                    input_schema=_input(
                        {
                            "model": model_arg(with_actions),
                            "action": {"type": "string", "description": "Action name."},
                            "pks": {"type": "array", "items": PK_ARG, "minItems": 1},
                            "confirm": {
                                "type": "boolean",
                                "default": False,
                                "description": "Submit the confirmation step (`post=yes`).",
                            },
                            "form_data": {
                                "type": "object",
                                "description": "Extra form fields to submit with the action.",
                                "additionalProperties": {
                                    "type": ["string", "integer", "number", "boolean", "array"],
                                },
                            },
                        },
                        ["model", "action", "pks"],
                    ),
                    output_schema=outputs.ACTION_RESULT,
                    handler=self.tool_run_action,
                    read_only=False,
                    destructive=True,
                )
            )

        if passwords:
            tools.append(
                Tool(
                    name="change_password",
                    title="Change a user's password",
                    description=DESCRIPTIONS["change_password"],
                    input_schema=_input(
                        {
                            "model": model_arg(passwords),
                            "pk": PK_ARG,
                            "password1": {"type": "string", "writeOnly": True},
                            "password2": {"type": "string", "writeOnly": True},
                            "usable_password": {
                                "type": "boolean",
                                "default": True,
                                "description": "Set to false to disable password-based authentication.",
                            },
                        },
                        ["model", "pk"],
                    ),
                    output_schema=outputs.CHANGE_PASSWORD,
                    handler=self.tool_change_password,
                    read_only=False,
                )
            )

        return [tool for tool in tools if tool is not None and _has_models(tool)]

    def _model_tools(self, label: str, model_admin: ModelAdmin[Any], *, with_schemas: bool) -> list[Tool]:
        tools = []
        name = str(model_admin.opts.verbose_name)
        empty: dict[str, Any] = {"type": "object", "properties": {}}
        context = ""
        writes = ""
        doc: dict[str, Any] = {}
        if with_schemas:
            context = self._model_context(model_admin)
            writes = context + self._readonly_context(model_admin)
            full, summary = self._model_doc(model_admin)
            doc = {"doc": full, "doc_summary": summary}

        if self._can_add(model_admin) and self._mcp_allowed(model_admin, "create"):
            tools.append(
                Tool(
                    name=f"create_{tool_label(label)}",
                    title=f"Create {name}",
                    description=f"Create a {name} (`{label}`) through the admin add form and its inlines, "
                    f"with the same validation, hooks and history.{writes}",
                    input_schema=self._create_schema(model_admin) if with_schemas else empty,
                    output_schema=self._output("save"),
                    handler=self.tool_create,
                    read_only=False,
                    bound={"label": label},
                    kind="create",
                    **doc,
                )
            )

        if model_admin.has_change_permission(self.request) and self._mcp_allowed(model_admin, "update"):
            tools.append(
                Tool(
                    name=f"update_{tool_label(label)}",
                    title=f"Update {name}",
                    description=f"Update a {name} (`{label}`) through the admin change form. Only the given "
                    "fields change and `null` clears an optional one; inline rows with `pk` are changed (or "
                    f"deleted with `DELETE: true`), rows without `pk` are added.{writes}",
                    input_schema=self._update_schema(model_admin) if with_schemas else empty,
                    output_schema=self._output("save"),
                    handler=self.tool_update,
                    read_only=False,
                    bound={"label": label},
                    kind="update",
                    **doc,
                )
            )

        if (
            model_admin.list_editable
            and model_admin.has_change_permission(self.request)
            and self._mcp_allowed(model_admin, "bulk_edit")
        ):
            tools.append(
                Tool(
                    name=f"bulk_edit_{tool_label(label)}",
                    title=f"Bulk edit {model_admin.opts.verbose_name_plural}",
                    description=f"Edit the `list_editable` columns of several {name} objects (`{label}`) at "
                    "once, like saving the admin change list. Only the given columns change and `null` "
                    f"clears an optional one.{context}",
                    input_schema=self._bulk_schema(model_admin) if with_schemas else empty,
                    output_schema=self._output("bulk_edit"),
                    handler=self.tool_bulk_edit,
                    read_only=False,
                    bound={"label": label},
                    kind="bulk_edit",
                    **doc,
                )
            )

        return tools

    def _get_model_admin(self, label: Any) -> ModelAdmin[Any]:
        model_admin = self.model_admins.get(str(label).lower())
        if model_admin is None:
            msg = f"Unknown model {label!r}."
            raise ToolError(msg)

        return model_admin

    def _get_object(
        self, model_admin: ModelAdmin[Any], pk: Any, request: HttpRequest | None = None
    ) -> models.Model:
        obj: models.Model | None = model_admin.get_object(request or self.request, str(pk))
        if obj is None:
            msg = f"{model_admin.opts.verbose_name} with pk {pk!r} does not exist."
            raise ToolError(msg)

        return obj

    def _placeholder(self, model_admin: ModelAdmin[Any]) -> models.Model:
        placeholder: models.Model = model_admin.model()
        return placeholder

    def _form_class(self, model_admin: ModelAdmin[Any], obj: models.Model | None, *, change: bool) -> Any:
        fieldsets = model_admin.get_fieldsets(self.request, obj)
        return model_admin.get_form(self.request, obj, change=change, fields=flatten_fieldsets(fieldsets))

    def _inlines(
        self, model_admin: ModelAdmin[Any], request: HttpRequest, obj: models.Model | None
    ) -> list[InlineInfo]:
        args: list[Any] = [request] if obj is None else [request, obj]
        prefixes: dict[str, int] = {}
        result = []
        for formset_class, inline in model_admin.get_formsets_with_inlines(*args):
            prefix = formset_class.get_default_prefix()
            prefixes[prefix] = prefixes.get(prefix, 0) + 1
            if prefixes[prefix] != 1 or not prefix:
                prefix = f"{prefix}-{prefixes[prefix]}"

            result.append(InlineInfo(prefix, formset_class, inline))

        return result

    def _inline_skip(self, formset: Any) -> set[str]:
        skip = {DELETION_FIELD_NAME, ORDERING_FIELD_NAME, formset.model._meta.pk.name}
        fk = getattr(formset, "fk", None)
        if fk is not None:
            skip.add(fk.name)

        for attr in ("ct_field", "ct_fk_field"):
            if (field_obj := getattr(formset, attr, None)) is not None:
                skip.add(field_obj.name)

        return skip

    def _inline_schemas(self, model_admin: ModelAdmin[Any], obj: models.Model | None) -> dict[str, Any]:
        parent = obj if obj is not None else self._placeholder(model_admin)
        schemas: dict[str, Any] = {}
        for info in self._inlines(model_admin, self.request, obj):
            formset = info.formset_class(
                instance=parent, prefix=info.prefix, queryset=info.inline.get_queryset(self.request).none()
            )
            extra: dict[str, Any] = {
                "pk": {
                    **pk_schema(info.inline.model),
                    "description": "Existing row to change; omit to add a row.",
                }
            }
            if formset.can_delete:
                extra[DELETION_FIELD_NAME] = {"type": "boolean", "description": "Delete this existing row."}

            row = form_schema(formset.empty_form, exclude=self._inline_skip(formset), extra=extra)
            schemas[info.prefix] = {
                "type": "array",
                "title": str(info.inline.opts.verbose_name_plural),
                "description": f"Rows of `{info.inline.opts.label_lower}`. Permissions: "
                f"add={info.inline.has_add_permission(self.request, obj)}, "
                f"change={info.inline.has_change_permission(self.request, obj)}, "
                f"delete={info.inline.has_delete_permission(self.request, obj)}.",
                "items": row,
            }
            max_num = info.inline.get_max_num(self.request, obj)
            if max_num is not None:
                schemas[info.prefix]["maxItems"] = max_num

        return schemas

    def _data_schema(
        self, model_admin: ModelAdmin[Any], obj: models.Model | None, *, change: bool
    ) -> dict[str, Any]:
        form = self._form_class(model_admin, obj, change=change)()
        schema = form_schema(form, partial=change)
        prepopulated = model_admin.get_prepopulated_fields(self.request, obj)
        for target, sources in prepopulated.items():
            if target in schema["properties"]:
                schema["properties"][target]["description"] = (
                    schema["properties"][target].get("description", "")
                    + f" Filled from {', '.join(sources)} when empty."
                ).strip()
                if "required" in schema and target in schema["required"]:
                    schema["required"].remove(target)

        return schema

    def _create_schema(self, model_admin: ModelAdmin[Any]) -> dict[str, Any]:
        data = omit_instead_of_null(self._data_schema(model_admin, None, change=False))
        properties: dict[str, Any] = {"data": data}
        inlines = {
            prefix: {**schema, "items": omit_instead_of_null(schema["items"])}
            for prefix, schema in self._inline_schemas(model_admin, None).items()
        }
        if inlines:
            properties["inlines"] = {"type": "object", "properties": inlines, "additionalProperties": False}

        return _input(properties, ["data"])

    def _update_schema(self, model_admin: ModelAdmin[Any]) -> dict[str, Any]:
        placeholder = self._placeholder(model_admin)
        properties: dict[str, Any] = {
            "pk": {**pk_schema(model_admin.model), "description": "Primary key of the object."},
            "data": self._data_schema(model_admin, placeholder, change=True),
        }
        inlines = self._inline_schemas(model_admin, placeholder)
        if inlines:
            properties["inlines"] = {"type": "object", "properties": inlines, "additionalProperties": False}

        if model_admin.save_as and self._can_add(model_admin):
            properties["save_as_new"] = {
                "type": "boolean",
                "default": False,
                "description": "Save as a new object (the admin `save_as` button) instead of changing "
                "this one.",
            }

        return _input(properties, ["pk"])

    def _bulk_schema(self, model_admin: ModelAdmin[Any]) -> dict[str, Any]:
        formset_class = model_admin.get_changelist_formset(self.request)
        form = formset_class(queryset=model_admin.model._default_manager.none()).empty_form
        pk_name = model_admin.opts.pk.name
        row = form_schema(form, partial=True, exclude={pk_name}, extra={"pk": pk_schema(model_admin.model)})
        row["required"] = ["pk"]
        return _input({"rows": {"type": "array", "items": row, "minItems": 1}}, ["rows"])

    def _changelist(self, model_admin: ModelAdmin[Any], params: QueryDict, page_size: int) -> Any:
        request = self._sub_request("GET", get=params)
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

    def _display_value(self, name: str, obj: models.Model, admin_obj: Any) -> Any:  # noqa: PLR0911
        gfk = next((item for item in generic_fks(type(obj)) if item.name == name), None)
        if gfk is not None:
            return generic_ref(obj, gfk)

        try:
            field_obj, attr, value = lookup_field(name, obj, admin_obj)
        except (AttributeError, ObjectDoesNotExist):
            return None

        if field_obj is not None and field_obj.many_to_many:
            return [ref(item) for item in value.all()]

        if field_obj is not None and is_password_field(field_obj):
            return password_summary(value)

        if isinstance(value, SafeData):
            return strip_tags(str(value))

        if attr is not None and getattr(attr, "boolean", False):
            return None if value is None else bool(value)

        return to_json(value)

    def _object_fields(self, admin_obj: Any, obj: models.Model, names: list[str]) -> dict[str, Any]:
        fields: dict[str, Any] = {}
        for name in names:
            try:
                model_field = admin_obj.opts.get_field(name)
            except FieldDoesNotExist:
                fields[name] = self._display_value(name, obj, admin_obj)
            else:
                fields[name] = (
                    password_summary(model_field.value_from_object(obj))
                    if is_password_field(model_field)
                    else field_value(obj, model_field)
                )

        for gfk in generic_fks(type(obj)):
            if gfk.name not in fields and (gfk.ct_field in names or gfk.fk_field in names):
                fields[gfk.name] = generic_ref(obj, gfk)

        return fields

    def _computed_read_schema(self, admin_obj: Any, name: str) -> dict[str, Any]:
        try:
            label, attr = label_for_field(name, admin_obj.model, admin_obj, return_attr=True)
        except AttributeError:
            label, attr = name, None

        schema: dict[str, Any] = {
            "title": str(label),
            "readOnly": True,
            "x-readonly-reason": "Computed by the ModelAdmin or the model; not editable.",
        }
        if getattr(attr, "boolean", False):
            schema["type"] = ["boolean", "null"]

        return schema

    def _field_read_schema(self, admin_obj: Any, name: str, readonly: set[str], *, can_change: bool) -> Any:
        gfks = {gfk.name: gfk for gfk in generic_fks(admin_obj.model)}
        if name in gfks:
            return {**generic_ref_schema(gfks[name]), "readOnly": True}

        try:
            model_field = admin_obj.opts.get_field(name)
        except FieldDoesNotExist:
            return self._computed_read_schema(admin_obj, name)

        schema = model_field_read_schema(model_field, password=is_password_field(model_field))
        reasons = (
            (not getattr(model_field, "editable", True), "The model field has `editable=False`."),
            (name in readonly, "Listed in the ModelAdmin `readonly_fields`."),
            (not can_change, "You only have view permission."),
        )
        reason = next((text for applies, text in reasons if applies), None)
        if reason:
            schema["readOnly"] = True
            schema["x-readonly-reason"] = reason

        notes = [
            f"Content type of the generic relation `{gfk.name}`; see `{gfk.name}` for the object."
            for gfk in gfks.values()
            if name == gfk.ct_field
        ] + [
            f"Primary key of the object referenced by the generic relation `{gfk.name}`."
            for gfk in gfks.values()
            if name == gfk.fk_field
        ]
        if notes:
            schema["description"] = " ".join([schema.get("description", ""), *notes]).strip()

        return schema

    def _read_schema(
        self, admin_obj: Any, names: list[str], obj: models.Model | None = None
    ) -> dict[str, Any]:
        readonly = set(admin_obj.get_readonly_fields(self.request, obj))
        can_change = bool(admin_obj.has_change_permission(self.request, obj))
        properties = {
            name: self._field_read_schema(admin_obj, name, readonly, can_change=can_change) for name in names
        }
        for gfk in generic_fks(admin_obj.model):
            if gfk.name not in properties and (gfk.ct_field in names or gfk.fk_field in names):
                properties[gfk.name] = {**generic_ref_schema(gfk), "readOnly": True}

        return {"type": "object", "properties": properties}

    def _model_read_schema(self, model_admin: ModelAdmin[Any]) -> dict[str, Any]:
        placeholder = self._placeholder(model_admin)
        names = flatten_fieldsets(model_admin.get_fieldsets(self.request, placeholder))
        return self._read_schema(model_admin, names, placeholder)

    def _columns(
        self, model_admin: ModelAdmin[Any], request: HttpRequest | None = None
    ) -> list[dict[str, Any]]:
        request = request or self._sub_request("GET")
        list_display = model_admin.get_list_display(request)
        sortable_by = model_admin.get_sortable_by(request)
        gfks = {gfk.name: gfk for gfk in generic_fks(model_admin.model)}
        columns = []
        for name in list_display:
            if name == "action_checkbox" or callable(name):
                continue

            try:
                label, attr = label_for_field(name, model_admin.model, model_admin, return_attr=True)
            except AttributeError:
                label, attr = name, None

            source: Any = None
            boolean = False
            if name in gfks:
                schema: dict[str, Any] = generic_ref_schema(gfks[name])
                source = name
            else:
                try:
                    model_field = model_admin.opts.get_field(name)
                except FieldDoesNotExist:
                    source = getattr(attr, "admin_order_field", None)
                    boolean = bool(getattr(attr, "boolean", False))
                    schema = {"type": ["boolean", "null"]} if boolean else {}
                    if name == "__str__":
                        schema = {"type": "string"}

                else:
                    source = name
                    boolean = model_field.get_internal_type() == "BooleanField"
                    schema = model_field_read_schema(
                        cast("models.Field[Any, Any]", model_field), password=is_password_field(model_field)
                    )
                    if model_field.many_to_many:
                        schema = {}

            schema["title"] = str(label)
            sortable = source is not None and (sortable_by is None or name in sortable_by)
            columns.append(
                {
                    "name": name,
                    "label": str(label),
                    "field": None if source is None else str(source).lstrip("-"),
                    "boolean": boolean,
                    "sortable": sortable,
                    "schema": schema,
                }
            )

        return columns

    def tool_list_models(self) -> Any:
        """List registered models visible to the user."""
        return {
            "models": [
                {
                    "model": label,
                    "app_label": model_admin.opts.app_label,
                    "app_verbose_name": str(model_admin.opts.app_config.verbose_name),
                    "verbose_name": str(model_admin.opts.verbose_name),
                    "verbose_name_plural": str(model_admin.opts.verbose_name_plural),
                    "permissions": model_admin.get_model_perms(self.request),
                }
                for label, model_admin in self.model_admins.items()
            ]
        }

    def _require_view(self, model_admin: ModelAdmin[Any], obj: models.Model | None = None) -> None:
        if not model_admin.has_view_or_change_permission(self.request, obj):
            msg = (
                "You do not have permission to view this model."
                if obj is None
                else ("You do not have permission to view this object.")
            )
            raise ToolError(msg)

    def tool_describe_model(self, model: str) -> Any:
        """Describe the admin configuration of a model."""
        model_admin = self._get_model_admin(model)
        self._require_view(model_admin)
        self._require_mcp(model_admin, "describe_model")
        changelist = self._changelist(model_admin, QueryDict(), int(get_setting("DEFAULT_PAGE_SIZE")))
        filters = self._filters(model_admin, changelist)
        label = model_admin.opts.label_lower
        result: dict[str, Any] = {
            "model": label,
            "verbose_name": str(model_admin.opts.verbose_name),
            "permissions": model_admin.get_model_perms(self.request),
            "list_display": [name for name in changelist.list_display if name != "action_checkbox"],
            "list_editable": list(changelist.list_editable),
            "sortable_columns": self._sortable_columns(changelist),
            "search_fields": list(model_admin.get_search_fields(self.request)),
            "filters": filters,
            "date_hierarchy": model_admin.date_hierarchy,
            "actions": self._actions(model_admin),
            "readonly_fields": list(model_admin.get_readonly_fields(self.request)),
            "autocomplete_fields": list(model_admin.get_autocomplete_fields(self.request)),
            "raw_id_fields": list(model_admin.raw_id_fields),
            "prepopulated_fields": {
                k: list(v) for k, v in model_admin.get_prepopulated_fields(self.request).items()
            },
            "save_as": bool(model_admin.save_as),
            "tools": [
                name
                for name, tool in self.tools(with_schemas=False).items()
                if tool.bound.get("label") == label
            ],
        }
        return self._describe_extra(model_admin, label, result)

    def _actions(self, model_admin: ModelAdmin[Any]) -> list[dict[str, str]]:
        return [
            {"name": name, "description": action_description(entry, model_admin.opts)}
            for name, entry in model_admin.get_actions(self.request).items()
        ]

    def _filter_choices(self, changelist: Any, spec: Any) -> list[dict[str, Any]]:
        choices = []
        for choice in list(spec.choices(changelist))[:MAX_FILTER_CHOICES]:
            query = QueryDict(choice["query_string"].lstrip("?"))
            choices.append(
                {
                    "display": to_json(choice["display"]),
                    "filters": {key: query[key] for key in query if key not in RESERVED_PARAMS},
                }
            )

        return choices

    def _filters(self, model_admin: ModelAdmin[Any], changelist: Any) -> list[dict[str, Any]]:
        return [
            {
                "title": to_json(spec.title),
                "parameters": [str(param) for param in spec.expected_parameters()],
                "choices": self._label_content_types(
                    model_admin, spec, self._filter_choices(changelist, spec)
                ),
                "static": static_choices(spec),
            }
            for spec in changelist.filter_specs
        ]

    def _describe_extra(self, model_admin: ModelAdmin[Any], label: str, result: dict[str, Any]) -> Any:
        metadata = model_metadata(model_admin.model)
        date_hierarchy = model_admin.date_hierarchy
        result.update(
            {
                "app_label": model_admin.opts.app_label,
                "verbose_name_plural": str(model_admin.opts.verbose_name_plural),
                "description": metadata["description"],
                "ordering": [str(item) for item in (model_admin.get_ordering(self.request) or ())]
                or metadata["ordering"],
                "unique_together": metadata["unique_together"],
                "constraints": metadata["constraints"],
                "columns": self._columns(model_admin),
                "read_schema": self._model_read_schema(model_admin),
                "search": self._search_info(model_admin),
                "search_help_text": str(model_admin.search_help_text or ""),
                "date_hierarchy_parameters": (
                    [f"{date_hierarchy}__{part}" for part in ("year", "month", "day")]
                    if date_hierarchy
                    else []
                ),
                "list_per_page": model_admin.list_per_page,
                "empty_value_display": str(model_admin.get_empty_value_display()),
                "tools_unavailable": self._unavailable(label),
            }
        )
        if self._can_add(model_admin):
            result["add_schema"] = self._create_schema(model_admin)

        if model_admin.has_change_permission(self.request):
            result["change_schema"] = self._update_schema(model_admin)

        return result

    def _search_info(self, model_admin: ModelAdmin[Any]) -> list[dict[str, Any]]:
        info = []
        for search_field in model_admin.get_search_fields(self.request):
            name = str(search_field)
            prefix = name[0] if name[:1] in SEARCH_LOOKUPS else ""
            path = name[len(prefix) :]
            lookup = SEARCH_LOOKUPS.get(prefix, "icontains")
            try:
                chain = get_fields_from_path(model_admin.model, path)
            except (FieldDoesNotExist, AttributeError, ValueError, LookupError):
                head, _, explicit = path.rpartition("__")
                try:
                    chain = get_fields_from_path(model_admin.model, head) if head else []
                except (FieldDoesNotExist, AttributeError, ValueError, LookupError):
                    chain = []

                lookup = explicit if chain else lookup

            info.append(
                {
                    "field": name,
                    "lookup": lookup,
                    "label": " > ".join(str(getattr(item, "verbose_name", item.name)) for item in chain),
                }
            )

        return info

    def _label_content_types(
        self, model_admin: ModelAdmin[Any], spec: Any, choices: list[dict[str, Any]]
    ) -> Any:
        field_obj = getattr(spec, "field", None)
        if getattr(field_obj, "related_model", None) is not ContentType:
            return choices

        lookup = getattr(spec, "lookup_kwarg", None)
        present = {
            str(value)
            for value in model_admin.get_queryset(self.request)
            .order_by()
            .values_list(field_obj.attname, flat=True)  # type: ignore[union-attr]
            .distinct()
        }
        result = []
        for choice in choices:
            value = choice["filters"].get(lookup) if lookup else None
            if value is None:
                result.append(choice)
                continue

            if value not in present:
                continue

            content_type = ContentType.objects.get_for_id(int(value))
            result.append({**choice, "display": f"{content_type.app_label}.{content_type.model}"})

        return result

    def _unavailable(self, label: str) -> dict[str, str]:
        tools = self.tools(with_schemas=False)
        model_admin = self.model_admins[label]
        can_change = bool(model_admin.has_change_permission(self.request))
        permitted = {
            "create": self._can_add(model_admin),
            "update": can_change,
            "bulk_edit": can_change and bool(model_admin.list_editable),
        }
        excluded = {str(item) for item in get_setting("EXCLUDE_TOOLS")}
        reasons = {}
        for name, reason in UNAVAILABLE_REASONS.items():
            if name in permitted:
                tool_name = f"{name}_{tool_label(label)}"
                if tool_name not in tools:
                    reasons[tool_name] = DISABLED_REASON if permitted[name] else reason

                continue

            tool = tools.get(name)
            if tool is not None and label in tool.input_schema["properties"]["model"]["enum"]:
                continue

            disabled = name in excluded or not self._mcp_allowed(model_admin, name)
            reasons[name] = DISABLED_REASON if disabled else reason

        return reasons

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
        self._require_view(model_admin)
        self._require_mcp(model_admin, "list_objects")
        max_page_size = int(get_setting("MAX_PAGE_SIZE"))
        size = max(1, min(int(page_size or get_setting("DEFAULT_PAGE_SIZE")), max_page_size))
        params = QueryDict(mutable=True)
        for key, value in (filters or {}).items():
            if key in RESERVED_PARAMS:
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
        labels = {column["name"]: column for column in self._columns(model_admin)}
        return {
            "model": model_admin.opts.label_lower,
            "count": changelist.result_count,
            "total_count": changelist.full_result_count,
            "page": changelist.page_num,
            "page_size": size,
            "num_pages": changelist.paginator.num_pages,
            "columns": [
                {
                    key: value
                    for key, value in labels.get(
                        name,
                        {"name": name, "label": name, "field": None, "boolean": False, "sortable": False},
                    ).items()
                    if key != "schema"
                }
                for name in columns
            ],
            "results": [
                {
                    "pk": to_json(obj.pk),
                    "str": str(obj),
                    "fields": {name: self._display_value(name, obj, model_admin) for name in columns},
                }
                for obj in changelist.result_list
            ],
        }

    def tool_get_object(self, model: str, pk: Any) -> Any:
        """Return one object with its change form fields and inline rows."""
        model_admin = self._get_model_admin(model)
        obj = self._get_object(model_admin, pk)
        self._require_view(model_admin, obj)
        self._require_mcp(model_admin, "get_object", obj)
        names = flatten_fieldsets(model_admin.get_fieldsets(self.request, obj))
        inlines = {}
        for info in self._inlines(model_admin, self.request, obj):
            if not info.inline.has_view_or_change_permission(self.request, obj):
                continue

            formset = info.formset_class(
                instance=obj, prefix=info.prefix, queryset=info.inline.get_queryset(self.request)
            )
            skip = self._inline_skip(formset)
            inline_names = [
                name
                for name in flatten_fieldsets(info.inline.get_fieldsets(self.request, obj))
                if name not in skip
            ]
            inlines[info.prefix] = {
                "model": info.inline.opts.label_lower,
                "verbose_name": str(info.inline.opts.verbose_name),
                "rows": [
                    {
                        "pk": to_json(form.instance.pk),
                        "str": str(form.instance),
                        "fields": self._object_fields(info.inline, form.instance, inline_names),
                    }
                    for form in formset.initial_forms
                ],
            }

        return {
            "model": model_admin.opts.label_lower,
            "pk": to_json(obj.pk),
            "str": str(obj),
            "fields": self._object_fields(model_admin, obj, names),
            "readonly_fields": list(model_admin.get_readonly_fields(self.request, obj)),
            "permissions": {
                "change": model_admin.has_change_permission(self.request, obj),
                "delete": model_admin.has_delete_permission(self.request, obj),
            },
            "view_on_site": model_admin.get_view_on_site_url(obj),
            "inlines": inlines,
        }

    def tool_get_object_history(self, model: str, pk: Any) -> Any:
        """Return the LogEntry history of an object."""
        model_admin = self._get_model_admin(model)
        obj = self._get_object(model_admin, pk)
        self._require_view(model_admin, obj)
        self._require_mcp(model_admin, "get_object_history", obj)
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

    @sensitive_variables()
    def _encode_inlines(  # noqa: C901, PLR0912
        self,
        model_admin: ModelAdmin[Any],
        source: models.Model | None,
        target: models.Model | None,
        rows_by_prefix: dict[str, Any],
        post: QueryDict,
        files: MultiValueDict[str, Any],
    ) -> None:
        source_formsets = {}
        if source is not None:
            for info in self._inlines(model_admin, self.request, source):
                source_formsets[info.prefix] = info.formset_class(
                    instance=source, prefix=info.prefix, queryset=info.inline.get_queryset(self.request)
                )

        parent = target if target is not None else self._placeholder(model_admin)
        infos = self._inlines(model_admin, self.request, target)
        unknown = sorted(set(rows_by_prefix) - {info.prefix for info in infos})
        if unknown:
            available = ", ".join(info.prefix for info in infos)
            msg = f"Unknown inlines: {', '.join(unknown)}. Available inlines: {available}."
            raise ToolError(msg)

        for info in infos:
            formset = info.formset_class(
                instance=parent, prefix=info.prefix, queryset=info.inline.get_queryset(self.request).none()
            )
            skip = self._inline_skip(formset)
            pk_name = info.inline.model._meta.pk.name
            existing = source_formsets[info.prefix].initial_forms if info.prefix in source_formsets else []
            entries: list[dict[str, Any]] = [
                {"form": form, "values": current_values(form, skip), "delete": False, "pk": form.instance.pk}
                for form in existing
            ]
            by_pk = {str(entry["pk"]): entry for entry in entries}
            rows = rows_by_prefix.get(info.prefix) or []
            if not isinstance(rows, list):
                msg = f"Inline {info.prefix!r} expects a list of rows."
                raise ToolError(msg)

            for row in rows:
                if not isinstance(row, dict):
                    msg = f"Inline {info.prefix!r} rows must be objects."
                    raise ToolError(msg)

                values = dict(row)
                row_pk = values.pop("pk", None)
                delete = bool(values.pop(DELETION_FIELD_NAME, False))
                if delete and not formset.can_delete:
                    msg = f"You cannot delete rows of inline {info.prefix!r}."
                    raise ToolError(msg)

                if row_pk is None:
                    entries.append(
                        {"form": formset.empty_form, "values": values, "delete": delete, "pk": None}
                    )
                    continue

                entry = by_pk.get(str(row_pk))
                if entry is None:
                    msg = f"Inline {info.prefix!r} has no row with pk {row_pk!r}."
                    raise ToolError(msg)

                entry["values"].update(values)
                entry["delete"] = delete

            management_form(post, info.prefix, len(entries), len(existing))
            for index, entry in enumerate(entries):
                allowed = editable_fields(entry["form"], skip)
                unknown_fields = sorted(set(entry["values"]) - set(allowed))
                if unknown_fields:
                    msg = (
                        f"Fields not editable in inline {info.prefix!r}: {', '.join(unknown_fields)}. "
                        f"Editable fields: {', '.join(allowed)}."
                    )
                    raise ToolError(msg)

                row_prefix = f"{info.prefix}-{index}"
                for name, value in entry["values"].items():
                    encode_field(allowed[name], f"{row_prefix}-{name}", value, post, files)

                if entry["pk"] is not None:
                    post[f"{row_prefix}-{pk_name}"] = str(entry["pk"])

                if entry["delete"]:
                    post[f"{row_prefix}-{DELETION_FIELD_NAME}"] = "on"

    def _formset_errors(self, formsets: list[Any]) -> dict[str, Any]:
        errors = {}
        for formset in formsets:
            if formset.is_valid():
                continue

            errors[formset.prefix] = {
                "rows": [form.errors.get_json_data() for form in formset.forms],
                "non_form_errors": list(formset.non_form_errors()),
            }

        return errors

    @sensitive_variables()
    def _save(
        self,
        model_admin: ModelAdmin[Any],
        obj: models.Model | None,
        data: dict[str, Any],
        inlines: dict[str, Any] | None,
        *,
        save_as_new: bool = False,
    ) -> dict[str, Any]:
        if not isinstance(data, dict):
            msg = "`data` must be an object."
            raise ToolError(msg)

        add = obj is None or save_as_new
        target = None if add else obj
        form_class = self._form_class(model_admin, target, change=not add)
        if obj is not None:
            change_form = self._form_class(model_admin, obj, change=True)(instance=obj)
            allowed = set(editable_fields(form_class()))
            current = {k: v for k, v in current_values(change_form).items() if k in allowed}
        else:
            current = current_values(form_class())

        values = {**current, **data}

        if add:
            values = prepopulate(
                model_admin.get_prepopulated_fields(self.request, target), form_class(), values
            )

        post = QueryDict(mutable=True)
        files: MultiValueDict[str, Any] = MultiValueDict()
        encode_form(form_class(), values, post, files)
        self._encode_inlines(model_admin, obj, target, inlines or {}, post, files)
        if save_as_new:
            post["_saveasnew"] = "Save as new"

        request = self._sub_request("POST", post=post, files=files)
        with transaction.atomic(using=router.db_for_write(model_admin.model)):
            form = form_class(request.POST, request.FILES, instance=target)
            formsets, _inline_instances = model_admin._create_formsets(  # type: ignore[attr-defined]
                request, form.instance, change=not add
            )
            form_validated = form.is_valid()
            new_object = (
                model_admin.save_form(request, form, change=not add) if form_validated else form.instance
            )
            if not (all_valid(formsets) and form_validated):
                msg = "The form is not valid."
                raise ToolError(
                    msg, {"form": form.errors.get_json_data(), "inlines": self._formset_errors(formsets)}
                )

            model_admin.save_model(request, new_object, form, not add)
            model_admin.save_related(request, form, formsets, not add)
            change_message = model_admin.construct_change_message(request, form, formsets, add)
            if add:
                model_admin.log_addition(request, new_object, change_message)
            else:
                model_admin.log_change(request, new_object, change_message)

        return {
            "model": model_admin.opts.label_lower,
            "pk": to_json(new_object.pk),
            "str": str(new_object),
            "created": add,
            "changed_fields": list(form.changed_data),
            "change_message": to_json(change_message),
            "messages": self.messages.as_json(),
        }

    @sensitive_variables()
    def tool_create(self, label: str, data: dict[str, Any], inlines: dict[str, Any] | None = None) -> Any:
        """Create an object through the admin add form."""
        model_admin = self._get_model_admin(label)
        if not self._can_add(model_admin):
            raise PermissionDenied

        self._require_mcp(model_admin, "create")
        return self._save(model_admin, None, data, inlines)

    @sensitive_variables()
    def tool_update(
        self,
        label: str,
        pk: Any,
        data: dict[str, Any] | None = None,
        inlines: dict[str, Any] | None = None,
        save_as_new: bool = False,  # noqa: FBT001, FBT002
    ) -> Any:
        """Update an object through the admin change form."""
        model_admin = self._get_model_admin(label)
        obj = self._get_object(model_admin, pk)
        if save_as_new:
            if not (model_admin.save_as and self._can_add(model_admin)):
                raise PermissionDenied

            self._require_view(model_admin, obj)
        elif not model_admin.has_change_permission(self.request, obj):
            msg = "You do not have permission to change this object."
            raise ToolError(msg)

        self._require_mcp(model_admin, "update", obj)
        return self._save(model_admin, obj, data or {}, inlines, save_as_new=save_as_new)

    @sensitive_variables()
    def tool_bulk_edit(self, label: str, rows: list[dict[str, Any]]) -> Any:
        """Save ``list_editable`` columns like the admin change list."""
        model_admin = self._get_model_admin(label)
        if not model_admin.has_change_permission(self.request):
            raise PermissionDenied

        self._require_mcp(model_admin, "bulk_edit")
        formset_class = model_admin.get_changelist_formset(self.request)
        prefix = formset_class.get_default_prefix()
        pk_name = model_admin.opts.pk.name
        pks = [str(row.get("pk")) for row in rows]
        queryset = model_admin.get_queryset(self.request).filter(pk__in=pks)
        forms_by_pk = {str(form.instance.pk): form for form in formset_class(queryset=queryset).forms}
        missing = [pk for pk in pks if pk not in forms_by_pk]
        if missing:
            msg = f"Objects not found: {', '.join(missing)}."
            raise ToolError(msg)

        post = QueryDict(mutable=True)
        files: MultiValueDict[str, Any] = MultiValueDict()
        management_form(post, prefix, len(rows), len(rows))
        for index, row in enumerate(rows):
            form = forms_by_pk[str(row["pk"])]
            allowed = editable_fields(form, {pk_name})
            values = {k: v for k, v in row.items() if k != "pk"}
            unknown = sorted(set(values) - set(allowed))
            if unknown:
                msg = f"Columns not editable: {', '.join(unknown)}. Editable columns: {', '.join(allowed)}."
                raise ToolError(msg)

            for name, value in {**current_values(form, {pk_name}), **values}.items():
                encode_field(allowed[name], f"{prefix}-{index}-{name}", value, post, files)

            post[f"{prefix}-{index}-{pk_name}"] = str(row["pk"])

        request = self._sub_request("POST", post=post, files=files)
        formset = formset_class(
            request.POST, request.FILES, queryset=model_admin.get_queryset(request).filter(pk__in=pks)
        )
        if not formset.is_valid():
            msg = "The change list form is not valid."
            raise ToolError(msg, self._formset_errors([formset]))

        changed = []
        with transaction.atomic(using=router.db_for_write(model_admin.model)):
            for form in formset.forms:
                if not form.has_changed():
                    continue

                obj = model_admin.save_form(request, form, change=True)
                model_admin.save_model(request, obj, form, change=True)
                model_admin.save_related(request, form, formsets=[], change=True)
                model_admin.log_change(
                    request, obj, model_admin.construct_change_message(request, form, None)
                )
                changed.append(to_json(obj.pk))

        return {
            "model": model_admin.opts.label_lower,
            "changed": changed,
            "messages": self.messages.as_json(),
        }

    def tool_delete_object(self, model: str, pk: Any) -> Any:
        """Delete an object like the admin delete view."""
        model_admin = self._get_model_admin(model)
        obj = self._get_object(model_admin, pk)
        if not model_admin.has_delete_permission(self.request, obj):
            msg = "You do not have permission to delete this object."
            raise ToolError(msg)

        self._require_mcp(model_admin, "delete_object", obj)
        _deleted, model_count, perms_needed, protected = model_admin.get_deleted_objects([obj], self.request)
        if perms_needed:
            msg = "You do not have permission to delete related objects."
            raise ToolError(msg, {"missing_permissions": sorted(str(p) for p in perms_needed)})

        if protected:
            msg = "Deleting this object would require deleting protected related objects."
            raise ToolError(msg, {"protected": [strip_tags(str(p)) for p in protected]})

        result = {"model": model_admin.opts.label_lower, "pk": to_json(obj.pk), "str": str(obj)}
        with transaction.atomic(using=router.db_for_write(model_admin.model)):
            model_admin.log_deletions(self.request, [obj])  # type: ignore[arg-type]
            model_admin.delete_model(self.request, obj)

        return {
            **result,
            "deleted": {str(k): v for k, v in model_count.items()},
            "messages": self.messages.as_json(),
        }

    @sensitive_variables()
    def tool_run_action(
        self,
        model: str,
        action: str,
        pks: list[Any],
        confirm: bool = False,  # noqa: FBT001, FBT002
        form_data: dict[str, Any] | None = None,
    ) -> Any:
        """Run an admin action on the selected objects."""
        model_admin = self._get_model_admin(model)
        self._require_view(model_admin)
        self._require_mcp(model_admin, "run_action")
        actions = model_admin.get_actions(self.request)
        if action not in actions:
            msg = f"Unknown action {action!r}. Available actions: {', '.join(actions)}."
            raise ToolError(msg)

        selected = [str(pk) for pk in pks]
        queryset = model_admin.get_queryset(self.request).filter(pk__in=selected)
        if not queryset.exists():
            msg = "None of the selected objects exist."
            raise ToolError(msg)

        post = QueryDict(mutable=True)
        for key, value in (form_data or {}).items():
            if isinstance(value, list):
                post.setlist(key, [str(item) for item in value])
            else:
                post[key] = ("on" if value else "") if isinstance(value, bool) else str(value)

        post["action"] = action
        post["index"] = "0"
        post.setlist(ACTION_CHECKBOX_NAME, selected)
        if confirm:
            post["post"] = "yes"

        request = self._sub_request("POST", post=post)
        func = action_parts(actions[action])[0]
        try:
            response = func(model_admin, request, queryset)
        except ValidationError as exc:
            raise ToolError("; ".join(exc.messages)) from exc

        result: dict[str, Any] = {"model": model_admin.opts.label_lower, "action": action, "status": "done"}
        if isinstance(response, HttpResponseRedirectBase):
            result.update(status="redirect", redirect=response.url)
        elif isinstance(response, HttpResponseBase):
            result.update(describe_response(response))

        result["messages"] = self.messages.as_json()
        return result

    def tool_autocomplete(self, model: str, field: str, term: str = "", page: int = 1) -> Any:
        """Search the values a relation field accepts."""
        model_admin = self._get_model_admin(model)
        if not (self._can_add(model_admin) or model_admin.has_change_permission(self.request)):
            raise PermissionDenied

        self._require_mcp(model_admin, "autocomplete")
        if field in model_admin.get_autocomplete_fields(self.request):
            params = QueryDict(mutable=True)
            params.update(
                {
                    "app_label": model_admin.opts.app_label,
                    "model_name": str(model_admin.opts.model_name),
                    "field_name": field,
                    "term": term,
                    "page": str(page),
                }
            )
            response = self.admin_site.autocomplete_view(self._sub_request("GET", get=params))
            if response.status_code != 200:  # noqa: PLR2004
                raise PermissionDenied

            payload = json.loads(response.content)
            return {
                "results": [{"id": str(r["id"]), "text": str(r["text"])} for r in payload["results"]],
                "more": bool(payload["pagination"]["more"]),
            }

        form_field, queryset = self._relation_field(model_admin, field)
        choices = self._relation_choices(form_field, queryset, field, term)
        page_obj = Paginator(choices, AUTOCOMPLETE_PAGE_SIZE).get_page(page)
        to_field = form_field.to_field_name or "pk"
        return {
            "results": [
                {"id": str(getattr(obj, to_field)), "text": str(obj)} for obj in page_obj.object_list
            ],
            "more": page_obj.has_next(),
        }

    def _relation_field(self, model_admin: ModelAdmin[Any], field: str) -> tuple[Any, Any]:
        change = model_admin.has_change_permission(self.request)
        form = self._form_class(model_admin, None, change=change)()
        form_field = form.fields.get(field)
        if not isinstance(form_field, ModelChoiceField | ModelMultipleChoiceField):
            msg = f"{field!r} is not an editable relation field of {model_admin.opts.label_lower}."
            raise ToolError(msg)

        queryset = form_field.queryset
        if queryset is None:
            msg = f"{field!r} has no choices."
            raise ToolError(msg)

        return form_field, queryset

    def _relation_choices(self, form_field: Any, queryset: Any, field: str, term: str) -> Any:
        remote_admin = self.admin_site._registry.get(queryset.model)
        can_view_remote = remote_admin is not None and remote_admin.has_view_or_change_permission(
            self.request
        )
        widget = unwrap_widget(form_field.widget)
        if isinstance(widget, ForeignKeyRawIdWidget | ManyToManyRawIdWidget):
            if remote_admin is None or not can_view_remote:
                msg = f"You do not have permission to look up values for {field!r}."
                raise ToolError(msg)

            queryset = queryset.filter(pk__in=remote_admin.get_queryset(self.request).values("pk"))

        if not queryset.ordered:
            queryset = queryset.order_by("pk")

        if not term:
            return queryset

        if remote_admin is None or not can_view_remote:
            needle = term.casefold()
            return [obj for obj in queryset if needle in str(obj).casefold()]

        choices, may_have_duplicates = remote_admin.get_search_results(self.request, queryset, term)
        return choices.distinct() if may_have_duplicates else choices

    @sensitive_variables()
    def tool_change_password(
        self,
        model: str,
        pk: Any,
        password1: str = "",
        password2: str = "",
        usable_password: bool = True,  # noqa: FBT001, FBT002
    ) -> Any:
        """Change a user's password like ``UserAdmin.user_change_password``."""
        model_admin = self._get_model_admin(model)
        form_class = getattr(model_admin, "change_password_form", None)
        if form_class is None:
            msg = "This model has no password change form."
            raise ToolError(msg)

        user = self._get_object(model_admin, pk)
        if not model_admin.has_change_permission(self.request, user):
            raise PermissionDenied

        self._require_mcp(model_admin, "change_password", user)
        post = QueryDict(mutable=True)
        post.update({"password1": password1, "password2": password2})
        probe = form_class(user)
        if "usable_password" in probe.fields:
            post["usable_password"] = "true" if usable_password else "false"
            if not usable_password:
                post["unset-password"] = "1"

        request = self._sub_request("POST", post=post)
        form = form_class(user, request.POST)
        if not form.is_valid():
            msg = "The form is not valid."
            raise ToolError(msg, form.errors.get_json_data())

        user = form.save()
        model_admin.log_change(request, user, model_admin.construct_change_message(request, form, None))
        if hasattr(request, "session") and SESSION_KEY in request.session:
            update_session_auth_hash(request, form.user)

        return {
            "model": model_admin.opts.label_lower,
            "pk": to_json(user.pk),
            "str": str(user),
            "usable_password": user.has_usable_password(),
            "messages": self.messages.as_json(),
        }

    def _model_doc(self, model_admin: ModelAdmin[Any]) -> tuple[str, str]:
        doc = model_metadata(model_admin.model)["description"]
        if not doc:
            return "", ""

        full = " ".join(doc.split()).rstrip(".") + "."
        summary = " ".join(doc.split("\n\n", 1)[0].split()).rstrip(".") + "."
        return full, summary

    def _model_context(self, model_admin: ModelAdmin[Any], *, ordering: bool = False) -> str:
        metadata = model_metadata(model_admin.model)
        parts = [self._model_doc(model_admin)[0]]
        order = [str(item) for item in (model_admin.get_ordering(self.request) or ())] or metadata["ordering"]
        if ordering and order:
            parts.append(f"Default ordering: {', '.join(order)}.")

        if metadata["unique_together"]:
            unique = "; ".join(", ".join(fields) for fields in metadata["unique_together"])
            parts.append(f"Unique: {unique}.")

        return "".join(f" {part}" for part in parts if part)

    def _returns(self, model_admin: ModelAdmin[Any], kind: str) -> str:
        if self.output_mode != outputs.NONE:
            return ""

        if kind == "list":
            columns = {column["name"]: column["schema"] for column in self._columns(model_admin)}
            return (
                f" Returns a page of `results`, each with `pk`, `str` and `fields`: {schema_digest(columns)}."
            )

        fields = schema_digest(self._model_read_schema(model_admin)["properties"])
        inlines = ""
        for prefix, schema in self._inline_read_schemas(model_admin).items():
            inline = schema["properties"]
            rows = schema_digest(inline["rows"]["items"]["properties"]["fields"]["properties"])
            inlines += (
                f" Inline `{prefix}` rows of `{inline['model']['const']}`, each with `pk`, `str` and "
                f"`fields`: {rows}."
            )

        return f" Returns `pk`, `str`, `inlines` and `fields`: {fields}.{inlines}"

    def _readonly_context(self, model_admin: ModelAdmin[Any]) -> str:
        properties = self._model_read_schema(model_admin)["properties"]
        readonly = [
            f"{name} ({schema['x-readonly-reason'].rstrip('.')})"
            for name, schema in properties.items()
            if schema.get("x-readonly-reason") and "view permission" not in schema["x-readonly-reason"]
        ]
        return f" Read-only: {'; '.join(readonly)}." if readonly else ""

    def _related_filter_schema(self, model: type[models.Model]) -> dict[str, Any]:
        label = model._meta.label_lower
        schema: dict[str, Any] = {
            **pk_schema(model),
            "x-related-model": label,
            "description": f"Primary key of a `{label}` ({model._meta.verbose_name}).",
        }
        if model is ContentType:
            visible = {
                ContentType.objects.get_for_model(model_admin.model, for_concrete_model=False).pk: name
                for name, model_admin in self.model_admins.items()
            }
            listed = ", ".join(f"{pk} = `{name}`" for pk, name in sorted(visible.items()))
            schema["description"] += f" Models you can access: {listed}."
        elif label in self.model_admins and self.model_admins[label].has_view_or_change_permission(
            self.request
        ):
            finder = f"`list_{tool_label(label)}`" if self.per_model else f"`list_objects` on `{label}`"
            schema["description"] += f" Find values with {finder} or the `autocomplete` tool."
        else:
            schema["description"] += " Find values with the `autocomplete` tool."

        return schema

    def _filter_schemas(self, changelist: Any, spec: Any) -> dict[str, dict[str, Any]]:
        parameters = [str(param) for param in spec.expected_parameters()]
        field_obj = getattr(spec, "field", None)
        if static_choices(spec):
            schemas: dict[str, dict[str, Any]] = {}
            choices = self._filter_choices(changelist, spec) if spec.has_output() else []
            for param in parameters:
                options: dict[str, str] = {}
                for choice in choices:
                    if param in choice["filters"]:
                        options.setdefault(choice["filters"][param], str(choice["display"]))

                if options:
                    schemas[param] = {
                        "oneOf": [{"const": value, "title": text} for value, text in options.items()]
                    }
                elif param == getattr(spec, "lookup_kwarg_isnull", None):
                    schemas[param] = dict(IS_NULL_SCHEMA)
                else:
                    schemas[param] = {"type": "string"}

            return schemas

        if isinstance(spec, DateFieldListFilter):
            kind = DATE_FORMATS.get(type(field_obj).__name__, "date")
            bounds = {
                spec.lookup_kwarg_since: f"Keeps objects on or after this {kind} (inclusive bound).",
                spec.lookup_kwarg_until: f"Keeps objects before this {kind} (exclusive bound).",
            }
            return {
                param: {"type": "string", "format": kind, "description": bounds[param]}
                if param in bounds
                else dict(IS_NULL_SCHEMA)
                for param in parameters
            }

        is_null = getattr(spec, "lookup_kwarg_isnull", None)
        related = (
            getattr(field_obj, "related_model", None) if isinstance(spec, RelatedFieldListFilter) else None
        )
        if related is not None:
            value = self._related_filter_schema(related)
        elif isinstance(spec, AllValuesFieldListFilter) and isinstance(field_obj, models.Field):
            value = {**model_field_schema(field_obj), "description": "Any value of the field."}
        else:
            value = {"type": "string"}

        return {param: dict(IS_NULL_SCHEMA) if param == is_null else dict(value) for param in parameters}

    def _declared_filter_specs(self, model_admin: ModelAdmin[Any], changelist: Any) -> list[Any]:
        request = self._sub_request("GET")
        model = model_admin.model
        specs = []
        for item in changelist.list_filter:
            if callable(item):
                specs.append(item(request, {}, model, model_admin))
                continue

            path, filter_class = item if isinstance(item, list | tuple) else (item, FieldListFilter.create)
            field_obj = path if isinstance(path, models.Field) else get_fields_from_path(model, path)[-1]
            field_path = field_obj.name if isinstance(path, models.Field) else path
            specs.append(filter_class(field_obj, request, {}, model, model_admin, field_path=field_path))

        return specs

    def _filter_properties(self, model_admin: ModelAdmin[Any], changelist: Any) -> dict[str, Any]:
        properties: dict[str, Any] = {}
        for spec in self._declared_filter_specs(model_admin, changelist):
            for param, schema in self._filter_schemas(changelist, spec).items():
                properties[param] = {"title": to_json(spec.title), **schema}

        date_hierarchy = model_admin.date_hierarchy
        if date_hierarchy:
            for part in ("year", "month", "day"):
                properties[f"{date_hierarchy}__{part}"] = {
                    "type": "integer",
                    "description": f"Date hierarchy: {part} of `{date_hierarchy}`.",
                }

        return properties

    def _list_input(self, model_admin: ModelAdmin[Any]) -> dict[str, Any]:
        changelist = self._changelist(model_admin, QueryDict(), int(get_setting("DEFAULT_PAGE_SIZE")))
        columns = {column["name"]: column for column in self._columns(model_admin)}
        properties: dict[str, Any] = {}
        search = self._search_info(model_admin)
        if search:
            searched = ", ".join(f"{item['label'] or item['field']} ({item['lookup']})" for item in search)
            help_text = str(model_admin.search_help_text or "")
            properties["search"] = {
                "type": "string",
                "description": f"{help_text} Searches: {searched}.".strip(),
            }

        filters = self._filter_properties(model_admin, changelist)
        if filters:
            properties["filters"] = {
                "type": "object",
                "description": "Change list filters (`list_filter` and date hierarchy).",
                "properties": filters,
                "additionalProperties": {"type": FILTER_VALUE_TYPES},
            }

        sortable = self._sortable_columns(changelist)
        if sortable:
            labels = {name: str(columns.get(name, {}).get("label", name)) for name in sortable}
            labelled = [
                f"{name} ({label})"
                for name, label in labels.items()
                if label.casefold() != name.replace("_", " ").casefold()
            ]
            properties["ordering"] = {
                "type": "array",
                "items": {"enum": [value for name in sortable for value in (name, f"-{name}")]},
                "uniqueItems": True,
                "description": "Columns to sort by, in priority order; prefix `-` for descending."
                + (f" Column labels: {', '.join(labelled)}." if labelled else ""),
            }

        max_size = int(get_setting("MAX_PAGE_SIZE"))
        properties["page"] = {"type": "integer", "minimum": 1, "default": 1}
        properties["page_size"] = {
            "type": "integer",
            "minimum": 1,
            "maximum": max_size,
            "default": min(int(get_setting("DEFAULT_PAGE_SIZE")), max_size),
        }
        return _input(properties, [])

    def _list_output(self, model_admin: ModelAdmin[Any]) -> dict[str, Any]:
        columns = self._columns(model_admin)
        schema = self._output("list")
        row = schema["properties"]["results"]["items"]
        row["properties"]["fields"] = {
            **row["properties"]["fields"],
            "properties": {column["name"]: column["schema"] for column in columns},
            "required": [column["name"] for column in columns],
        }
        return compact_refs(schema, terse=self.output_mode != outputs.FULL)

    def _inline_read_schemas(self, model_admin: ModelAdmin[Any]) -> dict[str, Any]:
        placeholder = self._placeholder(model_admin)
        result = {}
        for info in self._inlines(model_admin, self.request, placeholder):
            formset = info.formset_class(
                instance=placeholder, prefix=info.prefix, queryset=info.inline.model._default_manager.none()
            )
            skip = self._inline_skip(formset)
            names = [
                name
                for name in flatten_fieldsets(info.inline.get_fieldsets(self.request, placeholder))
                if name not in skip
            ]
            row = self._output("row")
            row["properties"]["fields"] = {
                **row["properties"]["fields"],
                **self._read_schema(info.inline, names, placeholder),
            }
            result[info.prefix] = {
                "type": "object",
                "description": (
                    f"Inline {info.inline.opts.verbose_name_plural} (`{info.inline.opts.label_lower}`)."
                ),
                "properties": {
                    "model": {"const": info.inline.opts.label_lower},
                    "verbose_name": {"type": "string"},
                    "rows": {"type": "array", "items": row},
                },
            }

        return result

    def _get_output(self, model_admin: ModelAdmin[Any]) -> dict[str, Any]:
        schema = self._output("get")
        schema["properties"]["fields"] = {
            **schema["properties"]["fields"],
            **self._model_read_schema(model_admin),
        }
        inlines = self._inline_read_schemas(model_admin)
        if self.output_mode != outputs.FULL:
            schema["properties"]["inlines"] = {"type": "object"}

        if inlines:
            schema["properties"]["inlines"] = {
                **schema["properties"]["inlines"],
                "properties": inlines,
            }

        return compact_refs(schema, terse=self.output_mode != outputs.FULL)

    def _action_input(self, model_admin: ModelAdmin[Any]) -> dict[str, Any]:
        actions = self._actions(model_admin)
        return _input(
            {
                "action": {
                    "description": "Admin action to run.",
                    "enum": [action["name"] for action in actions],
                    "oneOf": [
                        {"const": action["name"], "title": action["description"]} for action in actions
                    ],
                },
                "pks": {
                    "type": "array",
                    "items": {**pk_schema(model_admin.model), "description": "Primary key of the object."},
                    "minItems": 1,
                },
                "confirm": {
                    "type": "boolean",
                    "default": False,
                    "description": "Submit the confirmation step (`post=yes`) of actions with an "
                    "intermediate page.",
                },
                "form_data": {
                    "type": "object",
                    "description": "Extra form fields to submit with the action.",
                    "additionalProperties": {"type": ["string", "integer", "number", "boolean", "array"]},
                },
            },
            ["action", "pks"],
        )

    def _read_tools(self, label: str, model_admin: ModelAdmin[Any], *, with_schemas: bool) -> list[Tool]:
        if not model_admin.has_view_or_change_permission(self.request):
            return []

        empty: dict[str, Any] = {"type": "object", "properties": {}}
        opts = model_admin.opts
        context = ""
        listing = ""
        doc: dict[str, Any] = {}
        if with_schemas:
            context = self._model_context(model_admin)
            listing = self._model_context(model_admin, ordering=True)
            full, summary = self._model_doc(model_admin)
            doc = {"doc": full, "doc_summary": summary}

        tools = []
        if self._mcp_allowed(model_admin, "list_objects"):
            tools.append(
                Tool(
                    name=f"list_{tool_label(label)}",
                    title=f"List {opts.verbose_name_plural}",
                    description=f"List {opts.verbose_name_plural} (`{label}`) like the admin change list "
                    f"(search, filters, ordering, pagination).{listing}",
                    input_schema=self._list_input(model_admin) if with_schemas else empty,
                    output_schema=self._list_output(model_admin) if with_schemas else outputs.LIST_OBJECTS,
                    handler=self.tool_list_model,
                    read_only=True,
                    bound={"label": label},
                    kind="list",
                    returns=self._returns(model_admin, "list") if with_schemas else "",
                    **doc,
                )
            )

        if self._mcp_allowed(model_admin, "get_object"):
            tools.append(
                Tool(
                    name=f"get_{tool_label(label)}",
                    title=f"Get {opts.verbose_name}",
                    description=f"Get one {opts.verbose_name} (`{label}`) with the fields of its admin "
                    f"change form and its inline rows.{context}",
                    input_schema=_input(
                        {"pk": {**pk_schema(model_admin.model), "description": "Primary key of the object."}},
                        ["pk"],
                    ),
                    output_schema=self._get_output(model_admin) if with_schemas else outputs.GET_OBJECT,
                    handler=self.tool_get_model,
                    read_only=True,
                    bound={"label": label},
                    kind="get",
                    returns=self._returns(model_admin, "get") if with_schemas else "",
                    **doc,
                )
            )

        if model_admin.get_actions(self.request) and self._mcp_allowed(model_admin, "run_action"):
            tools.append(
                Tool(
                    name=f"run_{tool_label(label)}_action",
                    title=f"Run an action on {opts.verbose_name_plural}",
                    description=f"Run an admin action on selected {opts.verbose_name_plural}. Actions with "
                    "an intermediate page (like delete) return `status: page`: call again with "
                    "`confirm: true`. "
                    "Actions that return a file return it base64-encoded.",
                    input_schema=self._action_input(model_admin) if with_schemas else empty,
                    output_schema=self._output("action"),
                    handler=self.tool_run_model_action,
                    read_only=False,
                    destructive=True,
                    bound={"label": label},
                    kind="action",
                )
            )

        return tools

    def tool_list_model(self, label: str, **arguments: Any) -> Any:
        """List the objects of one model."""
        return self.tool_list_objects(label, **arguments)

    def tool_get_model(self, label: str, pk: Any) -> Any:
        """Get one object of one model."""
        return self.tool_get_object(label, pk)

    def tool_run_model_action(self, label: str, **arguments: Any) -> Any:
        """Run an admin action on objects of one model."""
        return self.tool_run_action(label, **arguments)
