# django-mcp-admin

A reusable Django app that exposes your Django admin as a [Model Context Protocol](https://modelcontextprotocol.io)
(MCP) server at `/admin/mcp`, so AI agents and MCP clients can do what a staff user can do in the admin, behind
the same permission hooks.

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
pip install django-mcp-admin
```

## Setup

**1. `settings.py`**

```python
INSTALLED_APPS = [
    ...
    "django.contrib.admin",
    "django_mcp_admin",
]
```

Then run `python manage.py migrate` (it creates the table for the optional access tokens).

**2. `urls.py`**

Add the MCP URLs **before** the admin URLs, otherwise the admin catch-all view answers `/admin/mcp`:

```python
from django.contrib import admin
from django.urls import path

from django_mcp_admin.urls import mcp_urls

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

`path("admin/mcp", include("django_mcp_admin.urls"))` still works if you only want the endpoint (session and
bearer tokens, no OAuth discovery).

The views authenticate every request themselves, so they work with Django's `LoginRequiredMiddleware`: MCP
clients get the `401` they need for OAuth discovery instead of a redirect to the login page.

### A secondary admin site for MCP only

You may not want agents to see everything your staff sees in the admin. Register a smaller `AdminSite` with
only the models and `ModelAdmin` options you want to expose, and mount the MCP endpoint on it instead of on the
default site:

```python
# myproject/mcp_admin.py
from django.contrib import admin

from shop.models import Customer, Order


class MCPAdminSite(admin.AdminSite):
    site_header = "Agents"

    def has_permission(self, request):
        return super().has_permission(request) and request.user.groups.filter(name="agents").exists()


mcp_site = MCPAdminSite(name="mcp_admin")


@admin.register(Order, site=mcp_site)
class OrderAgentAdmin(admin.ModelAdmin):
    list_display = ["number", "customer", "status", "created_at"]
    list_filter = ["status", "created_at"]
    search_fields = ["number", "customer__name"]
    readonly_fields = ["number", "total", "created_at"]
    actions = None

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Customer, site=mcp_site)
class CustomerAgentAdmin(admin.ModelAdmin):
    list_display = ["name", "segment"]
    search_fields = ["name"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
```

```python
# urls.py
from django.contrib import admin
from django.urls import path

from django_mcp_admin.urls import mcp_urls
from myproject.mcp_admin import mcp_site

urlpatterns = [
    *mcp_urls("agents/mcp", mcp_site),
    path("agents/", mcp_site.urls),
    path("admin/", admin.site.urls),
]
```

- Agents connect to `/agents/mcp`. The default admin keeps working as usual and has no MCP endpoint.
- Mount `mcp_site.urls` too: the OAuth authorize step sends the user to that site's login page.
- `has_permission` decides who may use the site at all; the model permissions of each user still apply on
  top of what the `ModelAdmin` allows.
- Tokens from `create_mcp_token` need `--resource agents/mcp` to work on this endpoint.

## Tools

The tool list is computed per user and per request, from the models the user can see in the admin index
(`has_module_permission` and at least one model permission). A tool only appears when the user can use it:
models without add or change permission get no write tools, and models the user cannot see get no tool at all
and are absent from every `model` enum.

### Tool modes

`TOOL_MODE` decides how reads and actions are exposed:

- `per_model`: one `list_<app>_<model>`, `get_<app>_<model>` and `run_<app>_<model>_action` tool per model, so
  the model gets the whole admin context from `tools/list` without calling anything first:
  - tool descriptions carry the `verbose_name` (or `verbose_name_plural`), the model label, the model
    docstring, unique constraints, the default ordering (on `list_*`) and, for create/update, the readonly
    fields and why they are readonly. A long docstring is published in full once per model, on its first tool
    (`list_*`, else `get_*`, `create_*`, ...); the other tools carry its first paragraph and name that tool;
  - `list_*` inputs describe what `search` searches (`search_fields` with their lookups), every `list_filter`
    as a named property with its title and labelled choices, date hierarchy parameters, and `ordering` as an
    enum of the sortable columns (`-` prefix for descending) with their header labels;
  - what `list_*` and `get_*` return is described field by field (label, type/format, `help_text`, labelled
    choices, nullability, relation target, readonly reason, inline rows): in their descriptions by default, or
    in output schemas (see [Size of `tools/list`](#size-of-toolslist));
  - `run_*_action` inputs list the available actions with their admin labels.

  `list_objects`, `get_object` and `run_action` are dropped in this mode, and so is `describe_model` when
  output schemas are published: everything they return is already in the per-model tools.
- `generic`: the generic `describe_model`, `list_objects`, `get_object` and `run_action` tools with a `model`
  argument. Smaller `tools/list`; the model calls `describe_model` to learn a model (its result has the same
  information, including `read_schema`, `columns`, `search`, `tools_unavailable`, ...).
- `auto` (default): `per_model` while the `tools/list` payload stays under `MAX_TOOLS_LIST_BYTES`, `generic`
  otherwise.

### Size of `tools/list`

Most MCP clients show the model only the tool name, description and `inputSchema`; `outputSchema` is used to
validate results and by clients that generate typed code from tools. MCP also has no way to share a schema
between tools, so the result envelope of every per-model tool would be repeated. `OUTPUT_SCHEMA` decides what
is published:

- `none` (default): no `outputSchema`. Results are unchanged (`structuredContent` plus the JSON text). The
  `list_*` and `get_*` descriptions carry a one-line summary of the returned fields (label, type, choices,
  relation target, help text, readonly reason), so that documentation reaches the model in every client, and
  `describe_model` stays available in `per_model` mode for the full read schema.
- `compact`: output schemas with their whole structure (types, `required`, enums) and everything that comes
  from your models and admin (titles, help texts, labelled choices, relation targets, readonly reasons,
  inlines). The envelope the library adds around them is described once, in the `description` of the schema,
  instead of property by property.
- `full`: every envelope property carries its own description, in every tool.

`tools/list` of the demo app for a superuser (response bytes; tokens counted with `o200k_base`):

| | 0.2.0 | `none` (default) | `compact` | `full` |
|---|---|---|---|---|
| `per_model` | 185 KB / 39.6k | 78 KB / 18.8k | 141 KB / 33.8k | 172 KB / 39.5k |
| `generic` | 100 KB / 21.4k | 39 KB / 9.4k | 89 KB / 21.0k | 94 KB / 21.8k |

### Schema dialect

Published schemas are plain JSON Schema 2020-12 that strict validators compile without warnings (checked
against Ajv with its default strict mode, which the TypeScript MCP SDK and the MCP Inspector use):

- no `type` lists: a nullable or multi-type value is an `anyOf` of single types;
- `null` only where it means something: in `create_*` an optional field has its plain type and is simply
  left out (sending `null` still works); in `update_*` and `bulk_edit_*`, where leaving a field out keeps its
  value, optional fields also accept `null`, which clears them. Inline rows follow the tool they are in;
- no custom keywords: the related model, uniqueness, primary key, decimal precision, readonly reason and
  generic relation of a field are in its `description` (plus `readOnly` where it applies);
- choices state their `type` and keep their labels as `oneOf` of `const` / `title`, which form renderers show
  as a select. The `action` of `run_*_action` also carries a plain `enum`.

The schemas returned as data by `describe_model` (`read_schema`, `add_schema`, ...) keep the richer internal
form, with `x-related-model`, `x-readonly-reason` and the other `x-*` annotations.

### Filters in the schemas

Tool definitions never contain values read from your data, so they do not go stale and do not leak rows:

- filters with fixed choices (field `choices`, boolean and empty-value filters, `SimpleListFilter.lookups()`)
  are published with their labelled choices;
- relation filters (`RelatedFieldListFilter`, `RelatedOnlyFieldListFilter`) take a primary key, name the
  related model and say which tool finds values. Content type filters list the ids of
  the models the user can access;
- `AllValuesFieldListFilter` takes any value of the field type;
- every named filter has a single type (the related primary key type, the field type, or `string`), so form
  renderers show it;
- date filters take ISO values (`format` `date` or `date-time`): `__gte` is an inclusive lower bound, `__lt`
  an exclusive upper bound;
- `__isnull` parameters take `"True"` or `"False"`.

A filter is published even when the admin sidebar would hide it for having a single value. If the
`lookups()` of a `SimpleListFilter` come from the database, set `mcp_static_choices = False` on the class to
publish a free value instead; `mcp_static_choices = True` does the opposite for a custom filter class whose
choices are fixed. `describe_model` still returns the choices the admin shows right now, with a `static` flag.

Responses are serialized without insignificant whitespace. `TOOLS_LIST_PAGE_SIZE` paginates `tools/list` with
`nextCursor`; it is off by default because some clients only read the first page.

### Tool reference

Relations are always returned as `{"pk", "str", "model"}` and generic foreign keys as
`{"model", "pk", "str"}`.

| Tool | Mode | Admin equivalent | Permission |
|---|---|---|---|
| `list_models` | both | Admin index | Any permission on the model (`has_module_permission`) |
| `list_<app>_<model>` | `per_model` | Change list (`ChangeList`) with named `search`, `filters`, `ordering`, `page` and `page_size` arguments for that model | view or change |
| `get_<app>_<model>` | `per_model` | Change form fields (fieldsets, readonly fields), inline rows, `view_on_site` URL | view or change on the object |
| `run_<app>_<model>_action` | `per_model` | The model's admin actions, same flow as `run_action` | view or change (the change list), then per action |
| `describe_model` | `generic`; `per_model` with `OUTPUT_SCHEMA="none"` | Change list and change form layout: add/change JSON Schemas (with inlines), readonly fields, columns, `list_editable`, search fields, filters with their choices, `date_hierarchy`, sortable columns, actions, `autocomplete_fields`, `raw_id_fields`, `prepopulated_fields`, `save_as` | view or change |
| `list_objects` | `generic` | Change list (`ChangeList`): `search`, `filters` (any query parameter the admin accepts, including date hierarchy ones such as `published_at__year`), `ordering` (sortable columns), `page`, `page_size` | view or change |
| `get_object` | `generic` | Change form fields (fieldsets, readonly fields), inline rows, `view_on_site` URL | view or change on the object |
| `get_object_history` | both | History page | view or change on the object |
| `create_<app>_<model>` | both | Add form with inlines: `get_form`, `get_formsets_with_inlines`, validation, `save_model`, `save_related`, `log_addition`; prepopulated fields are filled like the admin JavaScript does | add (inline rows: inline permissions); `UserAdmin` also requires change, like its add view |
| `update_<app>_<model>` | both | Change form with inlines, partial update; rows with `pk` change or delete (`DELETE: true`), rows without `pk` are added; `save_as_new` mirrors the *Save as new* button | change on the object (or add, for `save_as_new`) |
| `bulk_edit_<app>_<model>` | both | Saving `list_editable` columns on the change list | change |
| `delete_object` | both | Delete view: cascades, and refuses protected objects or related objects you cannot delete | delete on the object |
| `run_action` | `generic` | Admin actions from `get_actions`. Intermediate pages (such as the `delete_selected` confirmation) come back as `status: page` with the page text and its form fields; call again with `confirm: true` and `form_data`. File responses come back base64-encoded | view or change (the change list), then per action |
| `autocomplete` | both | `autocomplete_fields` lookups through the admin autocomplete view. `raw_id_fields` list the related admin's `get_queryset`. Select fields list the form field queryset, like the rendered `<select>` | add or change; `raw_id_fields` and searching with the related admin's `search_fields` also need view or change on the related model (otherwise the term only matches the labels) |
| `change_password` | both | `UserAdmin` password change form (set or disable the password) | change on the user |

Input schemas are generated from the actual form fields: JSON types and formats (email, uri, uuid, date,
date-time, time, duration, ipv4/ipv6), decimals with `max_digits`/`decimal_places`, integer bounds from
validators, choices as `oneOf` with labels, relation fields as primary keys of the related model, JSON fields,
files, regex patterns, `maxLength`, defaults, `help_text`, nullability and `required`. Readonly fields are not
writable. Files are sent as `{"filename": ..., "content": "<base64>"}` and `null` clears a file.

Results come back as `structuredContent` (matching the tool's `outputSchema` when one is published) and as
JSON text. Validation
and permission failures are tool errors (`isError: true`) carrying the form and inline errors. Password hashes
are never returned: like the admin, `get_object` and `list_objects` show only the algorithm and a masked summary.

### Restricting what MCP exposes

Every registered model is exposed according to the user's permissions. To expose less:

- `EXCLUDE_MODELS` hides models (`"app_label.model"`) or whole apps (`"app_label"`) from every tool.
- `EXCLUDE_TOOLS` disables tools by name (`"run_action"`, `"change_password"`, `"create_auth_user"`) or by kind
  for the per-model ones (`"create"`, `"update"`, `"bulk_edit"`, `"list"`, `"get"`, `"action"`).
- A `ModelAdmin` can define `mcp_has_permission(request, tool, obj=None)`. It is consulted in addition to the
  regular permission hooks, with `tool` being one of `describe_model`, `list_objects`, `get_object`,
  `get_object_history`, `create`, `update`, `bulk_edit`, `delete_object`, `run_action`, `autocomplete` or
  `change_password` (the per-model `list_*`, `get_*` and `run_*_action` tools use `list_objects`,
  `get_object` and `run_action`). `obj` is given when the tool acts on one object. Return `False` to deny.

```python
class InvoiceAdmin(admin.ModelAdmin):
    def mcp_has_permission(self, request, tool, obj=None):
        return tool in {"describe_model", "list_objects", "get_object"}
```

The tools call the `ModelAdmin` hooks, not its views. **Access rules implemented by overriding admin views
(`add_view`, `change_view`, `changelist_view`, `delete_view`, `history_view`, `user_change_password`, ...) are
not applied.** The one built-in case, `UserAdmin` requiring the change permission to add users, is mirrored. If
you enforce rules in views, move them to the permission hooks (`has_*_permission`, `get_queryset`,
`get_readonly_fields`, `get_form`) or repeat them in `mcp_has_permission`.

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
    "django_mcp_admin.backends.AccessTokenBackend",
]
```

With the backend enabled, `mcp_urls()` implements the
[MCP authorization spec](https://modelcontextprotocol.io/specification/latest/basic/authorization) with plain
Django:

- `401` responses carry `WWW-Authenticate: Bearer resource_metadata="..."` (RFC 9728 protected resource metadata).
- Authorization server metadata (RFC 8414) at `/.well-known/oauth-authorization-server/admin/mcp` (and the
  OpenID-style and path-appended variants).
- Dynamic client registration (RFC 7591) for public clients with HTTPS, loopback HTTP or reverse-DNS private-use
  (`com.example.app:/callback`) redirect URIs. URIs with credentials, fragments, backslashes or whitespace are
  rejected, and so are other schemes unless listed in `OAUTH_ALLOWED_REDIRECT_SCHEMES` (for example
  `["cursor"]` for a client that registers `cursor://...`).
- Authorization code grant with mandatory PKCE `S256`, `state`, `iss` (RFC 9207) and `resource` (RFC 8707)
  checks. The authorize step sends the user to the **admin login page** (so every configured authentication
  backend, password validation and login hardening applies), then shows a CSRF-protected consent page. Nothing
  is redirected to the client before a staff user is logged in. Clients that registered themselves are shown
  as **unverified** on the consent page, together with the host the user will be redirected to.
- Hashed access tokens (1 hour by default) and rotating refresh tokens (30 days), plus revocation (RFC 7009).
  Presenting a refresh token or an authorization code a second time revokes every token of that authorization,
  and an authorization ends after `OAUTH_GRANT_TTL` (90 days) however often it is refreshed.
- Tokens are bound to the MCP endpoint they were issued for: a token obtained for `/partner-admin/mcp` is
  rejected at `/admin/mcp`.

MCP clients such as Claude Code discover all of this from the first `401`: add the server URL and log in with
your admin username and password in the browser window they open.

You can also create a long-lived token for a staff user (shown once; only its SHA-256 hash is stored):

```bash
python manage.py create_mcp_token alice --name laptop --expires-in-days 30
```

It expires in 90 days unless `--expires-in-days` or `--no-expiry` is given, and it only works on the default
endpoint (`admin/mcp`) unless you pass `--resource partner-admin/mcp` (the prefix given to `mcp_urls()`) or
`--any-resource`. Tokens created before 0.1.2 are not bound to an endpoint and keep working on all of them.

### Revoking access

Tokens and OAuth clients are listed in the admin under **MCP Admin**:

- Deleting an access token also deletes the refresh token issued with it, so the client cannot come back.
- The *Revoke every MCP token...* actions on tokens and on OAuth clients remove all access tokens, refresh
  tokens and pending codes of the selected tokens' users or of the selected clients.
- A token stops working as soon as the user is deactivated or loses staff status.
- Changing or disabling a user's password (admin, `changepassword`, password reset, the `change_password` tool)
  revokes all of that user's tokens, like it ends their other sessions. A hash upgrade at login does not. Set
  `REVOKE_TOKENS_ON_PASSWORD_CHANGE` to `False` to keep tokens.
- The expiry of OAuth-issued tokens is read-only in the admin.

Editing tokens and OAuth clients is as sensitive as editing users: grant the `django_mcp_admin` permissions
only to administrators.

Expired codes and tokens, and self-registered clients that never obtained a token, are removed by a management
command. Run it periodically (cron, Celery beat):

```bash
python manage.py cleanup_mcp_tokens --unused-client-days 7
```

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
        "Authorization": "Bearer ${DJANGO_MCP_ADMIN_TOKEN}"
      }
    }
  }
}
```

## Settings reference

All settings live in an optional `DJANGO_MCP_ADMIN` dict:

```python
DJANGO_MCP_ADMIN = {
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
    "OAUTH_GRANT_TTL": 90 * 24 * 3600,
    "OAUTH_ALLOWED_REDIRECT_SCHEMES": [],
    "BASE_URL": "https://example.com",
    "EXCLUDE_MODELS": ["sessions", "auth.permission"],
    "EXCLUDE_TOOLS": ["run_action"],
    "REVOKE_TOKENS_ON_PASSWORD_CHANGE": True,
}
```

| Key | Default | Description |
|---|---|---|
| `ALLOWED_ORIGINS` | `[]` | Extra origins allowed in the `Origin` header. Same-origin is always allowed; requests without `Origin` (non-browser clients) are allowed |
| `SERVER_NAME` | `"django-mcp-admin"` | Name reported in `serverInfo` |
| `INSTRUCTIONS` | `None` | Instructions returned to clients on `initialize` / `server/discover` |
| `DEFAULT_PAGE_SIZE` | `20` | Page size of the list tools when none is given |
| `MAX_PAGE_SIZE` | `100` | Upper bound for `page_size` |
| `MAX_RESPONSE_BYTES` | `10 MiB` | Largest action response (file or page) returned to clients |
| `OAUTH_ACCESS_TOKEN_TTL` | `3600` | Lifetime of OAuth access tokens, in seconds |
| `OAUTH_REFRESH_TOKEN_TTL` | `2592000` | Lifetime of OAuth refresh tokens, in seconds |
| `OAUTH_CODE_TTL` | `600` | Lifetime of authorization codes, in seconds |
| `OAUTH_DYNAMIC_REGISTRATION` | `True` | Allow dynamic client registration; when `False`, create OAuth clients in the admin |
| `OAUTH_GRANT_TTL` | `7776000` | Absolute lifetime of one authorization, in seconds: refreshing never extends tokens past it |
| `OAUTH_ALLOWED_REDIRECT_SCHEMES` | `[]` | Extra private-use redirect URI schemes accepted at dynamic registration, besides reverse-DNS ones |
| `BASE_URL` | `None` | Public origin (and script prefix) of the site, e.g. `https://example.com`. When set, the OAuth issuer, resource and metadata URLs use it instead of the request `Host` header |
| `EXCLUDE_MODELS` | `[]` | Models (`app_label.model`) or apps (`app_label`) never exposed through MCP |
| `EXCLUDE_TOOLS` | `[]` | Tools never exposed, by name or by kind (`create`, `update`, `bulk_edit`, `list`, `get`, `action`) |
| `TOOL_MODE` | `"auto"` | `per_model`, `generic` or `auto` (see [Tool modes](#tool-modes)) |
| `MAX_TOOLS_LIST_BYTES` | `300000` | In `auto` mode, largest `tools/list` payload before falling back to `generic` |
| `OUTPUT_SCHEMA` | `"none"` | `none`, `compact` or `full` (see [Size of `tools/list`](#size-of-toolslist)) |
| `TOOLS_LIST_PAGE_SIZE` | `None` | Tools per `tools/list` page; `None` returns them all in one response |
| `REVOKE_TOKENS_ON_PASSWORD_CHANGE` | `True` | Revoke a user's tokens when their password is changed or disabled |

## Protocol support

- Streamable HTTP transport, single endpoint, `POST` only. Responses are plain JSON (no SSE); `GET` and `DELETE`
  return `405`. No `Mcp-Session-Id` is issued: the server is stateless.
- Protocol revisions `2025-03-26`, `2025-06-18`, `2025-11-25` (with `initialize`, `notifications/initialized`,
  `ping`) and `2026-07-28` (`server/discover`, per-request `_meta`, `resultType`).
- `tools/list` and `tools/call`. JSON-RPC batches are rejected.
- The `MCP-Protocol-Version` header is validated (`400` for unsupported versions), the `Origin` header is
  validated (`403`), and the request must be `application/json`.

## Security notes

- Everything goes through the admin permission hooks (`has_*_permission` including per-object checks,
  `get_queryset`, `get_actions`, `lookup_allowed`, readonly fields and per-request form field querysets), with
  the aim that an MCP client can do no more than the user could in the admin UI. Rules that only exist in
  overridden admin views are not applied: see [Restricting what MCP exposes](#restricting-what-mcp-exposes).
- The list tools only accept filters the admin itself accepts (`lookup_allowed`) and ordering by sortable columns.
- Run it over HTTPS. Treat tokens like passwords, give them an expiry, and prefer a dedicated staff user with only
  the permissions the agent needs.
- Writes are recorded in the admin `LogEntry` history under the authenticated user.
- Dynamic client registration is open by default, like in most MCP deployments, because that is what lets an
  MCP client connect with no setup. The trade-off: anyone who can reach the endpoint can register a client
  under any name and store rows in your database. A registered client still needs a staff user to log in and
  approve it on a consent page that marks it as unverified and shows where the user will be sent. If you do not
  need it, set `OAUTH_DYNAMIC_REGISTRATION` to `False` and register clients in the admin; otherwise rate-limit
  the OAuth endpoints at your proxy and schedule `cleanup_mcp_tokens`.
- Set `BASE_URL` when the site is reachable under several host names or `ALLOWED_HOSTS` is permissive, so the
  OAuth metadata never reflects a client-supplied `Host` header.
- Unexpected exceptions are logged server-side and reported to the client without details, and passwords, file
  contents and tokens are kept out of Django error reports (`sensitive_variables`). Responses are sent with
  `Cache-Control: no-store`.

## Development

```bash
uv sync
uv run pre-commit install
uv run pytest tests/
uv run mypy src/django_mcp_admin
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
