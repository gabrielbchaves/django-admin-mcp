# django-admin-mcp

A reusable Django app that exposes your Django admin as a [Model Context Protocol](https://modelcontextprotocol.io)
(MCP) server at `/admin/mcp`, so AI agents and MCP clients can do what a staff user can do in the admin, and
nothing more.

- **Same login, same permissions.** Requests authenticate as a Django user and go through the `AdminSite` and
  `ModelAdmin` permission hooks (`has_permission`, `has_*_permission`, `get_queryset`, `get_actions`, ...).
- **Same behaviour.** Listing uses the admin `ChangeList` (search, filters, ordering, pagination); writes use the
  `ModelAdmin` forms, `save_model`, `save_related`, `delete_model` and record `LogEntry` history.
- **No dependencies beyond Django.** The MCP Streamable HTTP transport and JSON-RPC 2.0 are implemented with plain
  Django views; no MCP SDK.

> **Status: alpha.** The tool surface may change before 1.0.

## Requirements

- Python 3.12+
- Django 5.2, 6.0 or 6.1, with `django.contrib.admin` enabled

## Installation

```bash
pip install django-admin-mcp
```

## Setup

**1. `settings.py`**

```python
INSTALLED_APPS = [
    ...
    "django.contrib.admin",
    "django_admin_mcp",
]
```

Then run `python manage.py migrate` (it creates the table for the optional access tokens).

**2. `urls.py`**

Add the MCP endpoint **before** the admin URLs, otherwise the admin catch-all view answers `/admin/mcp`:

```python
from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/mcp", include("django_admin_mcp.urls")),
    path("admin/", admin.site.urls),
]
```

For a custom `AdminSite`, point the view at it:

```python
from django_admin_mcp.views import AdminMCPView

from myproject.admin import partner_site

urlpatterns = [
    path("partner-admin/mcp", AdminMCPView.as_view(admin_site=partner_site)),
    path("partner-admin/", partner_site.urls),
]
```

## Tools

The tool list is computed per user: a tool only appears when the user can use it on at least one model, and the
`model` argument is an enum of the models the user may use it on.

| Tool | Admin equivalent | Permission |
|---|---|---|
| `list_models` | Admin index | Any permission on the model (`has_module_permission`) |
| `describe_model` | Change list and change form layout: form fields, readonly fields, columns, search fields, filters with their choices, sortable columns, actions | view or change |
| `list_objects` | Change list with `search`, `filters` (change list query parameters), `ordering` (sortable columns), `page`, `page_size` | view or change |
| `get_object` | Change form fields (fieldsets, including readonly fields) | view or change on the object |
| `get_object_history` | History page | view or change on the object |
| `create_object` | Add form (`get_form`, validation, `save_model`, `save_related`, `log_addition`) | add |
| `update_object` | Change form, partial update (`log_change` with the change message) | change on the object |
| `delete_object` | Delete view: cascades, and refuses protected objects or related objects you cannot delete | delete on the object |
| `run_action` | Admin actions from `get_actions` (already filtered by permission), including `delete_selected` | per action |

Results come back as `structuredContent` and as JSON text. Validation and permission failures are tool errors
(`isError: true`) carrying the form errors.

Not supported yet: inline formsets, file uploads, and actions that render an intermediate page or return a file
(they are reported as tool errors).

## Authentication

### Admin session (default)

The endpoint accepts the admin session cookie. Because a browser would send that cookie on cross-site requests,
session requests are CSRF-checked exactly like a Django form post: send the `csrftoken` cookie and the
`X-CSRFToken` header (plus `Referer` over HTTPS). The user must pass `admin_site.has_permission()`
(active and staff by default).

This works well for browser-based tooling. For desktop and CLI agents, prefer tokens.

### Access tokens (opt-in)

Tokens authenticate as a Django user through a standard authentication backend, so all permission checks keep
coming from your existing backends (usually `ModelBackend`). The backend grants no permissions by itself and never
creates sessions. Bearer requests are not CSRF-checked, since browsers do not attach them automatically.

Enable it:

```python
AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
    "django_admin_mcp.backends.AccessTokenBackend",
]
```

Create a token for a staff user (shown once; only its SHA-256 hash is stored):

```bash
python manage.py create_mcp_token alice --name laptop --expires-in-days 30
```

Tokens are listed and revoked (deleted) in the admin under **Admin MCP > MCP access tokens**. A token stops
working as soon as the user is deactivated or loses staff status.

## Client configuration

Claude Code (`.mcp.json`):

```json
{
  "mcpServers": {
    "django-admin": {
      "type": "http",
      "url": "https://example.com/admin/mcp",
      "headers": {
        "Authorization": "Bearer ${DJANGO_ADMIN_MCP_TOKEN}"
      }
    }
  }
}
```

Or from the command line:

```bash
claude mcp add --transport http django-admin https://example.com/admin/mcp \
  --header "Authorization: Bearer $DJANGO_ADMIN_MCP_TOKEN"
```

## Settings reference

All settings live in an optional `DJANGO_ADMIN_MCP` dict:

```python
DJANGO_ADMIN_MCP = {
    "ALLOWED_ORIGINS": ["https://tools.example.com"],
    "SERVER_NAME": "my-project-admin",
    "INSTRUCTIONS": "Prefer drafts; never delete orders.",
    "DEFAULT_PAGE_SIZE": 20,
    "MAX_PAGE_SIZE": 100,
}
```

| Key | Default | Description |
|---|---|---|
| `ALLOWED_ORIGINS` | `[]` | Extra origins allowed in the `Origin` header. Same-origin is always allowed; requests without `Origin` (non-browser clients) are allowed |
| `SERVER_NAME` | `"django-admin-mcp"` | Name reported in `serverInfo` |
| `INSTRUCTIONS` | `None` | Instructions returned to clients on `initialize` / `server/discover` |
| `DEFAULT_PAGE_SIZE` | `20` | Page size of `list_objects` when none is given |
| `MAX_PAGE_SIZE` | `100` | Upper bound for `page_size` |

## Protocol support

- Streamable HTTP transport, single endpoint, `POST` only. Responses are plain JSON (no SSE); `GET` and `DELETE`
  return `405`. No `Mcp-Session-Id` is issued: the server is stateless.
- Protocol revisions `2025-03-26`, `2025-06-18`, `2025-11-25` (with `initialize`, `notifications/initialized`,
  `ping`) and `2026-07-28` (`server/discover`, per-request `_meta`, `resultType`).
- `tools/list` and `tools/call`. JSON-RPC batches are rejected.
- The `MCP-Protocol-Version` header is validated (`400` for unsupported versions), the `Origin` header is
  validated (`403`), and the request must be `application/json`.

## Security notes

- Everything goes through the admin permission hooks: an MCP client can never do more than the user could in the
  admin UI, including per-object permissions, custom `get_queryset` restrictions and per-request form field
  querysets.
- `list_objects` only accepts filters the admin itself accepts (`lookup_allowed`) and ordering by sortable columns.
- Run it over HTTPS. Treat tokens like passwords, give them an expiry, and prefer a dedicated staff user with only
  the permissions the agent needs.
- Writes are recorded in the admin `LogEntry` history under the authenticated user.
- Unexpected exceptions are logged server-side and reported to the client without details.

## Development

```bash
uv sync
uv run pre-commit install
uv run pytest tests/
uv run mypy src/django_admin_mcp
```

A demo project lives in `test-app/`:

```bash
cd test-app
uv run python manage.py migrate
uv run python manage.py createsuperuser
uv run python manage.py runserver
```

## License

MIT
