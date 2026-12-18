from typing import Any

PK: dict[str, Any] = {"type": ["string", "integer"]}
MESSAGES: dict[str, Any] = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {"level": {"type": "string"}, "message": {"type": "string"}},
        "required": ["level", "message"],
    },
}
PERMISSIONS: dict[str, Any] = {
    "type": "object",
    "properties": {name: {"type": "boolean"} for name in ("add", "change", "delete", "view")},
}


def obj(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    """Build an object schema requiring every property unless told otherwise."""
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties) if required is None else required,
    }


LIST_MODELS = obj(
    {
        "models": {
            "type": "array",
            "items": obj(
                {
                    "model": {"type": "string"},
                    "app_label": {"type": "string"},
                    "app_verbose_name": {"type": "string"},
                    "verbose_name": {"type": "string"},
                    "verbose_name_plural": {"type": "string"},
                    "permissions": PERMISSIONS,
                }
            ),
        }
    }
)

DESCRIBE_MODEL = obj(
    {
        "model": {"type": "string"},
        "verbose_name": {"type": "string"},
        "permissions": PERMISSIONS,
        "list_display": {"type": "array", "items": {"type": "string"}},
        "list_editable": {"type": "array", "items": {"type": "string"}},
        "sortable_columns": {"type": "array", "items": {"type": "string"}},
        "search_fields": {"type": "array", "items": {"type": "string"}},
        "filters": {"type": "array", "items": {"type": "object"}},
        "date_hierarchy": {"type": ["string", "null"]},
        "actions": {
            "type": "array",
            "items": obj({"name": {"type": "string"}, "description": {"type": "string"}}),
        },
        "readonly_fields": {"type": "array", "items": {"type": "string"}},
        "autocomplete_fields": {"type": "array", "items": {"type": "string"}},
        "raw_id_fields": {"type": "array", "items": {"type": "string"}},
        "prepopulated_fields": {"type": "object"},
        "save_as": {"type": "boolean"},
        "add_schema": {"type": "object"},
        "change_schema": {"type": "object"},
        "inlines": {"type": "object"},
        "tools": {"type": "array", "items": {"type": "string"}},
    },
    required=["model", "verbose_name", "permissions", "list_display", "actions", "tools"],
)

LIST_OBJECTS = obj(
    {
        "model": {"type": "string"},
        "count": {"type": "integer"},
        "total_count": {"type": ["integer", "null"]},
        "page": {"type": "integer"},
        "page_size": {"type": "integer"},
        "num_pages": {"type": "integer"},
        "columns": {"type": "array", "items": {"type": "string"}},
        "results": {
            "type": "array",
            "items": obj({"pk": PK, "str": {"type": "string"}, "fields": {"type": "object"}}),
        },
    }
)

ROW = obj({"pk": PK, "str": {"type": "string"}, "fields": {"type": "object"}})

GET_OBJECT = obj(
    {
        "model": {"type": "string"},
        "pk": PK,
        "str": {"type": "string"},
        "fields": {"type": "object"},
        "readonly_fields": {"type": "array", "items": {"type": "string"}},
        "permissions": obj({"change": {"type": "boolean"}, "delete": {"type": "boolean"}}),
        "view_on_site": {"type": ["string", "null"]},
        "inlines": {
            "type": "object",
            "additionalProperties": obj(
                {
                    "model": {"type": "string"},
                    "verbose_name": {"type": "string"},
                    "rows": {"type": "array", "items": ROW},
                }
            ),
        },
    }
)

HISTORY = obj(
    {
        "model": {"type": "string"},
        "pk": PK,
        "history": {
            "type": "array",
            "items": obj(
                {
                    "action_time": {"type": "string", "format": "date-time"},
                    "user": {"type": "string"},
                    "action": {"type": "string", "enum": ["addition", "change", "deletion"]},
                    "change_message": {"type": "string"},
                }
            ),
        },
    }
)

SAVE_RESULT = obj(
    {
        "model": {"type": "string"},
        "pk": PK,
        "str": {"type": "string"},
        "created": {"type": "boolean"},
        "changed_fields": {"type": "array", "items": {"type": "string"}},
        "change_message": {"type": "array"},
        "messages": MESSAGES,
    }
)

DELETE_RESULT = obj(
    {
        "model": {"type": "string"},
        "pk": PK,
        "str": {"type": "string"},
        "deleted": {"type": "object", "additionalProperties": {"type": "integer"}},
        "messages": MESSAGES,
    }
)

ACTION_RESULT = obj(
    {
        "model": {"type": "string"},
        "action": {"type": "string"},
        "status": {"type": "string", "enum": ["done", "redirect", "page", "file"]},
        "messages": MESSAGES,
        "redirect": {"type": "string"},
        "page": obj(
            {
                "status_code": {"type": "integer"},
                "text": {"type": "string"},
                "form_fields": {"type": "array", "items": {"type": "object"}},
            }
        ),
        "file": obj(
            {
                "filename": {"type": ["string", "null"]},
                "content_type": {"type": "string"},
                "size": {"type": "integer"},
                "content_base64": {"type": "string", "contentEncoding": "base64"},
            }
        ),
    },
    required=["model", "action", "status", "messages"],
)

AUTOCOMPLETE = obj(
    {
        "results": {"type": "array", "items": obj({"id": {"type": "string"}, "text": {"type": "string"}})},
        "more": {"type": "boolean"},
    }
)

BULK_EDIT = obj(
    {"model": {"type": "string"}, "changed": {"type": "array", "items": PK}, "messages": MESSAGES}
)

CHANGE_PASSWORD = obj(
    {
        "model": {"type": "string"},
        "pk": PK,
        "str": {"type": "string"},
        "usable_password": {"type": "boolean"},
        "messages": MESSAGES,
    }
)
