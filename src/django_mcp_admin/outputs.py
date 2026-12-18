import copy
from typing import Any


def d(schema: dict[str, Any], description: str) -> dict[str, Any]:
    """Return ``schema`` with a description."""
    return {**schema, "description": description}


STR: dict[str, Any] = {"type": "string"}
BOOL: dict[str, Any] = {"type": "boolean"}
INT: dict[str, Any] = {"type": "integer"}
STRINGS: dict[str, Any] = {"type": "array", "items": STR}
PK: dict[str, Any] = {"type": ["string", "integer"], "description": "Primary key of the object."}
MODEL: dict[str, Any] = {"type": "string", "description": "Model label, `app_label.model_name`."}
OBJECT_STR: dict[str, Any] = {"type": "string", "description": "String representation of the object."}
MESSAGES: dict[str, Any] = {
    "type": "array",
    "description": "Messages the admin emitted (`message_user`), as it would show them after the request.",
    "items": {
        "type": "object",
        "properties": {
            "level": d(STR, "Message level: debug, info, success, warning or error."),
            "message": d(STR, "Message text."),
        },
        "required": ["level", "message"],
    },
}
PERMISSIONS: dict[str, Any] = {
    "type": "object",
    "description": "Your permissions on the model, as `ModelAdmin.get_model_perms` reports them.",
    "properties": {
        name: d(BOOL, f"Whether you have the {name} permission.")
        for name in ("add", "change", "delete", "view")
    },
}


def obj(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    """Build an object schema requiring every property unless told otherwise."""
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties) if required is None else required,
    }


COLUMN = obj(
    {
        "name": d(STR, "Name in `list_display`: a field, a ModelAdmin or model method, or `__str__`."),
        "label": d(
            STR, "Column header shown by the admin (`verbose_name` or `@admin.display(description=...)`)."
        ),
        "field": d(
            {"type": ["string", "null"]},
            "Model field the column shows or sorts by (`admin_order_field`); null for computed columns.",
        ),
        "boolean": d(
            BOOL, "Whether the admin renders the column as a yes/no icon (`@admin.display(boolean=True)`)."
        ),
        "sortable": d(BOOL, "Whether the column can be used in the `ordering` argument of `list_objects`."),
    }
)

LIST_MODELS = obj(
    {
        "models": d(
            {
                "type": "array",
                "items": obj(
                    {
                        "model": MODEL,
                        "app_label": d(STR, "Application label."),
                        "app_verbose_name": d(STR, "Application name shown on the admin index."),
                        "verbose_name": d(STR, "Model `verbose_name`."),
                        "verbose_name_plural": d(STR, "Model `verbose_name_plural`."),
                        "permissions": PERMISSIONS,
                    }
                ),
            },
            "Models registered in the admin that you can access.",
        )
    }
)

DESCRIBE_MODEL = obj(
    {
        "model": MODEL,
        "app_label": d(STR, "Application label."),
        "verbose_name": d(STR, "Model `verbose_name`."),
        "verbose_name_plural": d(STR, "Model `verbose_name_plural`."),
        "description": d(STR, "Model docstring, empty when the model has none."),
        "permissions": PERMISSIONS,
        "read_schema": d(
            {"type": "object"},
            "JSON Schema of the `fields` returned by `get_object`: every field of the change form with its "
            "type, title (`verbose_name`), description (`help_text`), choices, relation target "
            "(`x-related-model`), "
            "generic relations (`x-generic-relation`) and, for fields you cannot write, `readOnly` with "
            "`x-readonly-reason`.",
        ),
        "columns": d(
            {
                "type": "array",
                "items": {**COLUMN, "properties": {**COLUMN["properties"], "schema": {"type": "object"}}},
            },
            "Change list columns (`list_display`) with their header label, source field, value schema and "
            "whether they are boolean or sortable.",
        ),
        "list_display": d(STRINGS, "Names of the change list columns."),
        "list_editable": d(STRINGS, "Columns editable with the `bulk_edit_*` tool."),
        "sortable_columns": d(STRINGS, "Columns usable in the `ordering` argument of `list_objects`."),
        "ordering": d(
            STRINGS, "Default ordering of the change list (ModelAdmin, else model `Meta.ordering`)."
        ),
        "search_fields": d(STRINGS, "ModelAdmin `search_fields`, as declared."),
        "search": d(
            {
                "type": "array",
                "items": obj(
                    {
                        "field": d(STR, "Search field as declared."),
                        "lookup": d(STR, "Lookup applied to the search term, e.g. `icontains`."),
                        "label": d(STR, "Verbose names along the field path."),
                    }
                ),
            },
            "What the `search` argument of `list_objects` matches.",
        ),
        "search_help_text": d(STR, "ModelAdmin `search_help_text`."),
        "filters": d(
            {
                "type": "array",
                "items": obj(
                    {
                        "title": d(STR, "Filter title shown in the admin sidebar."),
                        "parameters": d(STRINGS, "Query parameters the filter reads."),
                        "choices": d(
                            {
                                "type": "array",
                                "items": obj(
                                    {
                                        "display": d(STR, "Choice label."),
                                        "filters": d(
                                            {"type": "object", "additionalProperties": STR},
                                            "Value to pass as `filters` to `list_objects`.",
                                        ),
                                    }
                                ),
                            },
                            "Available choices right now (at most 50).",
                        ),
                        "static": d(
                            BOOL,
                            "Whether the choices are fixed; otherwise they are read from the current data.",
                        ),
                    }
                ),
            },
            "Change list filters (`list_filter`).",
        ),
        "date_hierarchy": d({"type": ["string", "null"]}, "Date field used for the date drill-down, if any."),
        "date_hierarchy_parameters": d(STRINGS, "Filter parameters of the date drill-down."),
        "unique_together": d(
            {"type": "array", "items": STRINGS},
            "Field sets that must be unique: unique fields, `unique_together` and unique constraints.",
        ),
        "constraints": d(
            {
                "type": "array",
                "items": obj({"name": d(STR, "Constraint name."), "type": d(STR, "Constraint class.")}),
            },
            "Model `Meta.constraints`.",
        ),
        "actions": d(
            {
                "type": "array",
                "items": obj(
                    {
                        "name": d(STR, "Action name for `run_action`."),
                        "description": d(STR, "Action label as the admin action menu shows it."),
                    }
                ),
            },
            "Admin actions available to you.",
        ),
        "readonly_fields": d(STRINGS, "ModelAdmin `readonly_fields`."),
        "autocomplete_fields": d(STRINGS, "Relation fields looked up with the admin autocomplete view."),
        "raw_id_fields": d(STRINGS, "Relation fields entered as raw primary keys."),
        "prepopulated_fields": d(
            {"type": "object"}, "Fields filled from others when left empty, e.g. slugs."
        ),
        "save_as": d(BOOL, "Whether updates can be saved as a new object (`save_as_new`)."),
        "list_per_page": d(INT, "Default page size of the admin change list."),
        "empty_value_display": d(STR, "Text the admin shows for empty values."),
        "add_schema": d({"type": "object"}, "Input schema of the `create_*` tool, when you can add."),
        "change_schema": d({"type": "object"}, "Input schema of the `update_*` tool, when you can change."),
        "inlines": d({"type": "object"}, "Inline schemas."),
        "tools": d(STRINGS, "Model-specific tools available to you."),
        "tools_unavailable": d(
            {"type": "object", "additionalProperties": STR},
            "Tools not available for this model, with the reason.",
        ),
    },
    required=[
        "model",
        "verbose_name",
        "permissions",
        "list_display",
        "actions",
        "tools",
        "read_schema",
        "columns",
    ],
)

ROW_FIELDS = d({"type": "object"}, "Values keyed by field or column name; relations are `{pk, str, model}`.")

LIST_OBJECTS = obj(
    {
        "model": MODEL,
        "count": d(INT, "Number of objects matching the search and filters."),
        "total_count": d(
            {"type": ["integer", "null"]},
            "Number of objects without search and filters; null when the ModelAdmin disables "
            "`show_full_result_count`.",
        ),
        "page": d(INT, "Current page, starting at 1."),
        "page_size": d(INT, "Objects per page."),
        "num_pages": d(INT, "Number of pages."),
        "columns": d({"type": "array", "items": COLUMN}, "Columns of `fields`, in admin order."),
        "results": d(
            {"type": "array", "items": obj({"pk": PK, "str": OBJECT_STR, "fields": ROW_FIELDS})},
            "Objects of the current page.",
        ),
    }
)

ROW = obj({"pk": PK, "str": OBJECT_STR, "fields": ROW_FIELDS})

GET_OBJECT = obj(
    {
        "model": MODEL,
        "pk": PK,
        "str": OBJECT_STR,
        "fields": d(
            {"type": "object"},
            "Change form fields; see `read_schema` in `describe_model`. Relations are `{pk, str, model}` and "
            "generic relations `{model, pk, str}`.",
        ),
        "readonly_fields": d(STRINGS, "Fields you cannot change on this object."),
        "permissions": d(
            obj({"change": d(BOOL, "You can change it."), "delete": d(BOOL, "You can delete it.")}),
            "Your permissions on this object.",
        ),
        "view_on_site": d({"type": ["string", "null"]}, "Admin `view_on_site` URL, if any."),
        "inlines": d(
            {
                "type": "object",
                "additionalProperties": obj(
                    {
                        "model": MODEL,
                        "verbose_name": d(STR, "Inline model `verbose_name`."),
                        "rows": d({"type": "array", "items": ROW}, "Inline rows."),
                    }
                ),
            },
            "Inline rows keyed by formset prefix.",
        ),
    }
)

HISTORY = obj(
    {
        "model": MODEL,
        "pk": PK,
        "history": d(
            {
                "type": "array",
                "items": obj(
                    {
                        "action_time": d({"type": "string", "format": "date-time"}, "When it happened."),
                        "user": d(STR, "Who did it."),
                        "action": d(
                            {"type": "string", "enum": ["addition", "change", "deletion"]}, "What happened."
                        ),
                        "change_message": d(STR, "Admin change message."),
                    }
                ),
            },
            "Admin log entries, newest first (at most 50).",
        ),
    }
)

SAVE_RESULT = obj(
    {
        "model": MODEL,
        "pk": PK,
        "str": OBJECT_STR,
        "created": d(BOOL, "Whether a new object was created."),
        "changed_fields": d(STRINGS, "Form fields that changed."),
        "change_message": d({"type": "array"}, "Structured change message recorded in the admin history."),
        "messages": MESSAGES,
    }
)

DELETE_RESULT = obj(
    {
        "model": MODEL,
        "pk": PK,
        "str": OBJECT_STR,
        "deleted": d(
            {"type": "object", "additionalProperties": INT},
            "Number of deleted objects per model, cascades included.",
        ),
        "messages": MESSAGES,
    }
)

ACTION_RESULT = obj(
    {
        "model": MODEL,
        "action": d(STR, "Action name."),
        "status": d(
            {"type": "string", "enum": ["done", "redirect", "page", "file"]},
            "`done`: finished; `redirect`: finished with a redirect; `page`: an intermediate page needs "
            "confirmation; `file`: the action returned a file.",
        ),
        "messages": MESSAGES,
        "redirect": d(STR, "Redirect target."),
        "page": d(
            obj(
                {
                    "status_code": d(INT, "HTTP status of the page."),
                    "text": d(STR, "Visible text of the page content."),
                    "form_fields": d(
                        {"type": "array", "items": {"type": "object"}},
                        "Form fields to send back as `form_data`.",
                    ),
                }
            ),
            "Intermediate page.",
        ),
        "file": d(
            obj(
                {
                    "filename": d({"type": ["string", "null"]}, "File name from Content-Disposition."),
                    "content_type": d(STR, "MIME type."),
                    "size": d(INT, "Size in bytes."),
                    "content_base64": d({"type": "string", "contentEncoding": "base64"}, "File content."),
                }
            ),
            "Returned file.",
        ),
    },
    required=["model", "action", "status", "messages"],
)

AUTOCOMPLETE = obj(
    {
        "results": d(
            {
                "type": "array",
                "items": obj(
                    {"id": d(STR, "Value to submit for the field."), "text": d(STR, "Object label.")}
                ),
            },
            "Matching objects.",
        ),
        "more": d(BOOL, "Whether another page exists."),
    }
)

BULK_EDIT = obj(
    {
        "model": MODEL,
        "changed": d({"type": "array", "items": PK}, "Primary keys of the objects that changed."),
        "messages": MESSAGES,
    }
)

CHANGE_PASSWORD = obj(
    {
        "model": MODEL,
        "pk": PK,
        "str": OBJECT_STR,
        "usable_password": d(BOOL, "Whether the user can log in with a password."),
        "messages": MESSAGES,
    }
)

FULL = "full"
COMPACT = "compact"
NONE = "none"
MODES = (FULL, COMPACT, NONE)

MESSAGES_SUMMARY = "`messages`: what the admin emitted (`message_user`), with the `level` of each."
REPEATED: dict[str, tuple[dict[str, Any], str]] = {
    "save": (
        SAVE_RESULT,
        (
            "The saved object (`model`, `pk`, `str`). `created`: whether it is new; `changed_fields`: form "
            f"fields that changed; `change_message`: the admin history entry. {MESSAGES_SUMMARY}"
        ),
    ),
    "bulk_edit": (
        BULK_EDIT,
        f"`changed`: primary keys of the `model` objects that changed. {MESSAGES_SUMMARY}",
    ),
    "list": (
        LIST_OBJECTS,
        (
            "A change list page of `model`. `results`: the objects of `page` (from 1, of `num_pages`, "
            "`page_size` each) with `fields` keyed by column. `count` matches the search and filters; "
            "`total_count` ignores them, null when the ModelAdmin disables `show_full_result_count`. "
            "`columns`: header `label`, source model `field` (null if computed), `boolean` icon and "
            "`sortable` flag of each column."
        ),
    ),
    "get": (
        GET_OBJECT,
        (
            "One object (`model`, `pk`, `str`). `fields`: the change form values; `readonly_fields`: those "
            "you cannot change; `permissions`: yours on it; `view_on_site`: its site URL, if any; "
            "`inlines`: rows keyed by formset prefix."
        ),
    ),
    "action": (
        ACTION_RESULT,
        (
            "Outcome of `action` on `model`. `status`: `done`, `redirect` (done, see `redirect`), `page` (an "
            "intermediate `page` to confirm, sending its `form_fields` back as `form_data`) or `file` (the "
            f"`file`, base64-encoded). {MESSAGES_SUMMARY}"
        ),
    ),
    "row": (ROW, ""),
}
SCHEMA_MAPS = ("properties", "$defs", "patternProperties")


def without_descriptions(node: Any) -> Any:
    """Return a schema without its ``description`` annotations, keeping the structure."""
    if isinstance(node, list):
        return [without_descriptions(item) for item in node]

    if not isinstance(node, dict):
        return node

    result: dict[str, Any] = {}
    for key, value in node.items():
        if key in SCHEMA_MAPS and isinstance(value, dict):
            result[key] = {name: without_descriptions(schema) for name, schema in value.items()}
        elif key != "description":
            result[key] = without_descriptions(value)

    return result


def repeated(name: str, mode: str) -> dict[str, Any]:
    """Return a copy of an output schema that many tools repeat, documented as the mode asks.

    ``full`` describes every property; ``compact`` keeps the structure and describes the properties once,
    in the description of the schema.
    """
    schema, summary = REPEATED[name]
    if mode == FULL:
        return copy.deepcopy(schema)

    compact: dict[str, Any] = without_descriptions(schema)
    return {"description": summary, **compact} if summary else compact
