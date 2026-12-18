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

Add the MCP URLs **before** the admin URLs, otherwise the admin catch-all view answers `/admin/mcp`:

```python
from django.contrib import admin
from django.urls import path

from django_admin_mcp.urls import mcp_urls

urlpatterns = [
    *mcp_urls(),
    path("admin/", admin.site.urls),
]
```

`mcp_urls()` adds the endpoint at `/admin/mcp`, its OAuth endpoints under `/admin/mcp/oauth/` and the
`/.well-known/` metadata documents. For a custom `AdminSite`, pass its prefix and instance:

```python
from myproject.admin import partner_site

urlpatterns = [
    *mcp_urls("partner-admin/mcp", partner_site),
    path("partner-admin/", partner_site.urls),
]
```

`path("admin/mcp", include("django_admin_mcp.urls"))` still works if you only want the endpoint (session and
bearer tokens, no OAuth discovery).

## Tools

The tool list is computed per user and per request: a tool only appears when the user can use it, model
arguments are enums of the models the user may use it on, and the write tools are generated per model.

| Tool | Admin equivalent | Permission |
|---|---|---|
| `list_models` | Admin index | Any permission on the model (`has_module_permission`) |
| `describe_model` | Change list and change form layout: add/change JSON Schemas (with inlines), readonly fields, columns, `list_editable`, search fields, filters with their choices, `date_hierarchy`, sortable columns, actions, `autocomplete_fields`, `raw_id_fields`, `prepopulated_fields`, `save_as` | view or change |
| `list_objects` | Change list (`ChangeList`): `search`, `filters` (any query parameter the admin accepts, including date hierarchy ones such as `published_at__year`), `ordering` (sortable columns), `page`, `page_size` | view or change |
| `get_object` | Change form fields (fieldsets, readonly fields), inline rows, `view_on_site` URL | view or change on the object |
| `get_object_history` | History page | view or change on the object |
| `create_<app>_<model>` | Add form with inlines: `get_form`, `get_formsets_with_inlines`, validation, `save_model`, `save_related`, `log_addition`; prepopulated fields are filled like the admin JavaScript does | add (inline rows: inline permissions) |
| `update_<app>_<model>` | Change form with inlines, partial update; rows with `pk` change or delete (`DELETE: true`), rows without `pk` are added; `save_as_new` mirrors the *Save as new* button | change on the object (or add, for `save_as_new`) |
| `bulk_edit_<app>_<model>` | Saving `list_editable` columns on the change list | change |
| `delete_object` | Delete view: cascades, and refuses protected objects or related objects you cannot delete | delete on the object |
| `run_action` | Admin actions from `get_actions`. Intermediate pages (such as the `delete_selected` confirmation) come back as `status: page` with the page text and its form fields; call again with `confirm: true` and `form_data`. File responses come back base64-encoded | per action |
| `autocomplete` | `autocomplete_fields` lookups through the admin autocomplete view; other relation fields (including `raw_id_fields`) search the form field queryset with the related admin's `get_search_results` | add or change |
| `change_password` | `UserAdmin` password change form (set or disable the password) | change on the user |

Input schemas are generated from the actual form fields: JSON types and formats (email, uri, uuid, date,
date-time, time, duration, ipv4/ipv6), decimals with `max_digits`/`decimal_places`, integer bounds from
validators, choices as `oneOf` with labels, relation fields as primary keys of the related model, JSON fields,
files, regex patterns, `maxLength`, defaults, `help_text`, nullability and `required`. Readonly fields are not
writable. Files are sent as `{"filename": ..., "content": "<base64>"}` and `null` clears a file.

Results come back as `structuredContent` (matching each tool's `outputSchema`) and as JSON text. Validation
and permission failures are tool errors (`isError: true`) carrying the form and inline errors.

### Not supported

- Custom admin views added with `get_urls()` and change-form object actions (Django 6.1 `ActionLocation.CHANGE_FORM`):
  they are arbitrary views without a declared input contract.
- Multi-step custom views such as `UserAdmin.user_change_password` are covered by a dedicated tool; other custom
  intermediate pages are reachable only through actions.
- Widgets that rely on JavaScript to compute values other than `prepopulated_fields`.

## Authentication

### Admin session

The endpoint accepts the admin session cookie. Because a browser would send that cookie on cross-site requests,
session requests are CSRF-checked exactly like a Django form post: send the `csrftoken` cookie and the
`X-CSRFToken` header (plus `Referer` over HTTPS). The user must pass `admin_site.has_permission()`
(active and staff by default).

### OAuth 2.1 and access tokens (opt-in)

Enable token authentication with the backend. It authenticates bearer tokens as a Django user and grants no
permissions by itself: permissions keep coming from your other backends (usually `ModelBackend`). It never
creates sessions, and bearer requests are not CSRF-checked since browsers do not attach them automatically.

```python
AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
    "django_admin_mcp.backends.AccessTokenBackend",
]
```

With the backend enabled, `mcp_urls()` implements the
[MCP authorization spec](https://modelcontextprotocol.io/specification/latest/basic/authorization) with plain
Django:

- `401` responses carry `WWW-Authenticate: Bearer resource_metadata="..."` (RFC 9728 protected resource metadata).
- Authorization server metadata (RFC 8414) at `/.well-known/oauth-authorization-server/admin/mcp` (and the
  OpenID-style and path-appended variants).
- Dynamic client registration (RFC 7591) for public clients with HTTPS, loopback or private-use redirect URIs.
- Authorization code grant with mandatory PKCE `S256`, `state`, `iss` (RFC 9207) and `resource` (RFC 8707)
  checks. The authorize step sends the user to the **admin login page** (so every configured authentication
  backend, password validation and login hardening applies), then shows a CSRF-protected consent page.
- Hashed access tokens (1 hour by default) and rotating refresh tokens (30 days), plus revocation (RFC 7009).

MCP clients such as Claude Code discover all of this from the first `401`: add the server URL and log in with
your admin username and password in the browser window they open.

You can also create a long-lived token for a staff user (shown once; only its SHA-256 hash is stored):

```bash
python manage.py create_mcp_token alice --name laptop --expires-in-days 30
```

Tokens and OAuth clients are listed and revoked in the admin under **Admin MCP**. A token stops working as soon
as the user is deactivated or loses staff status.

## Client configuration

Claude Code with OAuth (`.mcp.json`):

```json
{
  "mcpServers": {
    "django-admin": {
      "type": "http",
      "url": "https://example.com/admin/mcp"
    }
  }
}
```

With a token from `create_mcp_token`:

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

## Settings reference

All settings live in an optional `DJANGO_ADMIN_MCP` dict:

```python
DJANGO_ADMIN_MCP = {
    "ALLOWED_ORIGINS": ["https://tools.example.com"],
    "SERVER_NAME": "my-project-admin",
    "INSTRUCTIONS": "Prefer drafts; never delete orders.",
    "DEFAULT_PAGE_SIZE": 20,
    "MAX_PAGE_SIZE": 100,
    "MAX_RESPONSE_BYTES": 10 * 1024 * 1024,
    "OAUTH_ACCESS_TOKEN_TTL": 3600,
    "OAUTH_REFRESH_TOKEN_TTL": 30 * 24 * 3600,
    "OAUTH_CODE_TTL": 600,
    "OAUTH_DYNAMIC_REGISTRATION": True,
}
```

| Key | Default | Description |
|---|---|---|
| `ALLOWED_ORIGINS` | `[]` | Extra origins allowed in the `Origin` header. Same-origin is always allowed; requests without `Origin` (non-browser clients) are allowed |
| `SERVER_NAME` | `"django-admin-mcp"` | Name reported in `serverInfo` |
| `INSTRUCTIONS` | `None` | Instructions returned to clients on `initialize` / `server/discover` |
| `DEFAULT_PAGE_SIZE` | `20` | Page size of `list_objects` when none is given |
| `MAX_PAGE_SIZE` | `100` | Upper bound for `page_size` |
| `MAX_RESPONSE_BYTES` | `10 MiB` | Largest action response (file or page) returned to clients |
| `OAUTH_ACCESS_TOKEN_TTL` | `3600` | Lifetime of OAuth access tokens, in seconds |
| `OAUTH_REFRESH_TOKEN_TTL` | `2592000` | Lifetime of OAuth refresh tokens, in seconds |
| `OAUTH_CODE_TTL` | `600` | Lifetime of authorization codes, in seconds |
| `OAUTH_DYNAMIC_REGISTRATION` | `True` | Allow dynamic client registration; when `False`, create OAuth clients in the admin |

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
- Dynamic client registration is open, like in most MCP deployments; a registered client still needs a staff
  user to log in and consent. Disable it with `OAUTH_DYNAMIC_REGISTRATION` if you prefer to register clients
  in the admin, and rate-limit the OAuth endpoints at your proxy.
- Unexpected exceptions are logged server-side and reported to the client without details.

## Development

```bash
uv sync
uv run pre-commit install
uv run pytest tests/
uv run mypy src/django_admin_mcp
```

End-to-end tests run the demo project with `live_server` and drive it with a small MCP client
(`tests/e2e.py`), which can also target a running server:

```bash
uv run python -m tests.e2e http://127.0.0.1:8000 <username> <password> [<bearer token>]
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
