# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.3.0] - 2026-12-18

Smaller and stricter `tools/list`: on the demo app, 185 KB to 78 KB in `per_model` mode, with the model and
admin documentation kept and schemas that strict validators (Ajv, MCP Inspector) compile without warnings.
Read the *Changed* section: output schemas are no longer published by default.

### Added

- `OUTPUT_SCHEMA` setting (`none`, `compact`, `full`, default `none`). `none` publishes no `outputSchema`:
  the `list_*` and `get_*` descriptions summarise the returned fields instead and `describe_model` stays
  available in `per_model` mode. `compact` publishes output schemas with their structure and everything
  documented in the models and the admin, describing the envelope the library adds once per schema instead of
  once per property. `full` describes every envelope property.
- `TOOLS_LIST_PAGE_SIZE` setting: paginates `tools/list` with `nextCursor`. Off by default, because some
  clients only read the first page.

- `mcp_static_choices` attribute on list filter classes, to say whether their choices are fixed.
- `static` flag on each filter returned by `describe_model`.

### Changed

- `outputSchema` is no longer published by default, because most clients do not show it to the model. Tool
  results are unchanged. Set `OUTPUT_SCHEMA` to `compact` or `full` to publish output schemas; `full` is the
  closest to 0.2.0.
- Published schemas have no `type` lists: nullable and multi-type values are an `anyOf` of single types, each
  with the keywords that apply to it.
- Published schemas have no `x-*` keywords (`x-related-model`, `x-unique`, `x-primary-key`, `x-max-digits`,
  `x-decimal-places`, `x-readonly-reason`, `x-generic-relation`), which strict validators refuse. The
  information is in the `description` of the field. The schemas returned as data by `describe_model` keep them.
- `create_*` input schemas no longer list `null` for optional fields: they have their plain type and are left
  out when empty (a `null` sent anyway is still accepted). `update_*` and `bulk_edit_*` keep `null`, which
  clears an optional field, and say so in their descriptions.
- Choices state their `type` (`string` or `integer`) next to the `oneOf` of labelled constants, so form
  renderers show a select. An optional text choice with a blank option no longer also accepts `null` in its
  schema. The `action` of `run_*_action` also carries an `enum`.
- Tool definitions no longer contain values read from the data. Relation filters
  (`RelatedFieldListFilter`, `RelatedOnlyFieldListFilter`) take a primary key and name the related model
  instead of listing the current objects; `AllValuesFieldListFilter` takes any value of the field type;
  content type filters list the models the user can access instead of the content types in use. Filters are
  published even when the admin hides them for having a single value. Every named filter has a single
  type.
- Date filters (`__gte`, `__lt`) take ISO `date` / `date-time` values instead of constants computed when the
  tools were listed ("Today", "Past 7 days", ...), which were wrong the next day. `__isnull` parameters are
  an enum of `"True"` and `"False"`.
- JSON-RPC responses and the text content of tool results are serialized without insignificant whitespace and
  without ASCII escapes (UTF-8).
- `ordering` of the `list_*` tools is an `enum` of the sortable columns, each with its `-` variant, instead of
  a `oneOf` of labelled constants; header labels that differ from the column name are in its description.
- The named filters of the `list_*` tools no longer repeat their title and parameter name in a description.
- Per-model tool descriptions: the model label is part of the first sentence, the default ordering is only on
  `list_*`, docstrings are whitespace-normalised, and a multi-paragraph docstring is published in full on one
  tool per model while the others carry its first paragraph and name that tool.
- Input schemas omit an empty `required`.
- The `description` returned by `describe_model` has the docstring indentation removed.

## [0.2.0] - 2026-12-18

Schema completeness: everything documented in the models, the `ModelAdmin` and the actions reaches the agent,
preferably through the tool schemas. Read the *Changed* section: relation values have a new shape.

### Added

- `TOOL_MODE` setting (`per_model`, `generic`, `auto`, default `auto`) and `MAX_TOOLS_LIST_BYTES`.
- Per-model read tools `list_<app>_<model>`, `get_<app>_<model>` and `run_<app>_<model>_action`. Their schemas
  carry the search fields, named filters with labelled choices, date hierarchy, sortable columns with labels,
  the full read schema of the change form and inlines, and the actions with their labels.
- Per-model tool descriptions with `verbose_name` / `verbose_name_plural`, docstring, ordering, unique
  constraints and readonly fields with the reason.
- Read schemas for every displayed field, also for view-only users: type/format, `verbose_name`, `help_text`,
  labelled choices, nullability, `x-related-model`, `readOnly` with `x-readonly-reason`.
- Generic foreign keys are detected and returned as `{model, pk, str}`, with `x-generic-relation` in the schema.
- `list_display` columns with header label (`@admin.display(description=...)`), source field, boolean and
  sortable flags.
- `describe_model` adds `read_schema`, `columns`, `description`, `verbose_name_plural`, `app_label`, `ordering`,
  `unique_together`, `constraints`, `search` (field, lookup, label), `search_help_text`, filter `parameters`,
  `date_hierarchy_parameters`, `list_per_page`, `empty_value_display` and `tools_unavailable` (with reasons).
- Descriptions on every output schema property; `get_object` / `list_objects` output schemas are specific to
  each model.

### Changed

- Relations are returned as `{"pk", "str", "model"}` everywhere. `get_object` used to return a bare primary key
  for foreign keys and a list of primary keys for many-to-many fields; `list_objects` returned `{pk, str}`.
- `list_objects` `columns` is now a list of objects (`name`, `label`, `field`, `boolean`, `sortable`) instead of
  a list of names.
- Required choice fields no longer offer the blank `""` choice in input schemas.
- Action descriptions are interpolated with the model names (`%(verbose_name_plural)s`), like the admin menu.
- Content type filters only offer the content types present in the data and label them with the model label.
- The `autocomplete` description explains why view-only models are not listed.

## [0.1.2] - 2026-12-18

Security release following an audit. Run `python manage.py migrate` after upgrading and read the *Changed* section.

### Security

- Mask password hashes in `get_object` and `list_objects` like the admin does, instead of returning the full hash to any user who can view users.
- `autocomplete` on `raw_id_fields` now requires view or change permission on the related model and only lists the related admin's `get_queryset`. Without that permission, searching a select field only matches the labels, not the related admin's `search_fields`.
- `run_action` requires view or change permission on the model, like the admin change list, before running any action.
- Creating users requires the change permission in addition to add, like `UserAdmin`'s add view.
- Deleting or revoking an access token also revokes the refresh token issued with it, and revoking either token ends the whole authorization.
- Bind OAuth codes, access tokens and refresh tokens to the MCP endpoint they were issued for, so a token for one admin site is rejected by another.
- Never redirect to a client `redirect_uri` before a staff user is logged in, so the authorization endpoint cannot be used as an open redirector by self-registered clients.
- Reject redirect URIs with credentials, backslashes or whitespace, and private-use schemes that are not in reverse-DNS form or carry an authority.
- Presenting a rotated refresh token or a used authorization code again revokes every token of that authorization.
- Protect the consent form with `csrf_protect` even when `CsrfViewMiddleware` is not installed.
- Validate `redirect_uris` of OAuth clients edited in the admin, and never match a redirect URI against anything but a list.
- Keep passwords, uploaded files and tokens out of Django error reports with `sensitive_variables` and `sensitive_post_parameters`.
- Show only the host of the redirect URI on the consent page, and flag clients that registered themselves as unverified.
- Pin GitHub Actions to commit SHAs, restrict workflow permissions and split the release workflow so that only the publish job can obtain a PyPI token.

### Added

- `mcp_has_permission(request, tool, obj=None)` hook on `ModelAdmin` and the `EXCLUDE_MODELS` and `EXCLUDE_TOOLS` settings to restrict what MCP exposes.
- `cleanup_mcp_tokens` management command that deletes expired codes and tokens and self-registered clients that never obtained a token.
- Admin actions to revoke every MCP token of a user or of an OAuth client.
- `BASE_URL` setting to pin the OAuth issuer, resource and metadata URLs instead of deriving them from the `Host` header.
- `OAUTH_GRANT_TTL` setting: an authorization now ends after 90 days however often it is refreshed.
- `OAUTH_ALLOWED_REDIRECT_SCHEMES` setting to accept extra private-use redirect URI schemes at dynamic registration.
- `create_mcp_token --resource`, `--any-resource` and `--no-expiry`.

### Changed

- A user's MCP tokens are revoked when their password is changed or disabled. Set `REVOKE_TOKENS_ON_PASSWORD_CHANGE` to `False` to keep them.
- `create_mcp_token` tokens now expire in 90 days and only work on the `admin/mcp` endpoint by default. Tokens created before this release keep working on every endpoint.
- Refresh tokens issued before this release keep working and are bound to the endpoint that refreshes them. Authorization codes pending during the upgrade are discarded.
- Existing OAuth clients are marked as dynamically registered, and therefore shown as unverified and eligible for cleanup when unused. Uncheck the flag in the admin for clients you created by hand.
- Dynamic registration no longer accepts redirect URIs such as `myapp://callback`; use a reverse-DNS scheme, list the scheme in `OAUTH_ALLOWED_REDIRECT_SCHEMES` or register the client in the admin.
- The expiry of OAuth-issued access tokens is read-only in the admin.
- Unexpected lookup, value and type errors in tools are reported with generic messages instead of the exception text.
- Document that access rules implemented in overridden admin views are not applied by the tools.

### Fixed

- Answer `400` instead of `500` to deeply nested JSON bodies, malformed `client_id` values and oversized or malformed `code_challenge` values.
- Send `Cache-Control: no-store` on every MCP response.
- `change_password` with a bearer token no longer creates an empty session.

## [0.1.1] - 2026-12-18

### Fixed

- Exempt the MCP and OAuth views from `LoginRequiredMiddleware`, which redirected MCP clients to the login page instead of answering 401 with the OAuth metadata. The views keep authenticating every request themselves.

## [0.1.0] - 2026-12-18

### Added

- Support Python 3.12 to 3.15 and Django 5.2 to 6.1.
- Serve the Django admin as an MCP server over the Streamable HTTP transport, implemented with plain Django.
- Support MCP protocol revisions `2025-03-26`, `2025-06-18`, `2025-11-25` and the stateless `2026-07-28`.
- Expose admin tools to list models, describe a ModelAdmin, list, search, filter, sort and paginate objects,
  get an object and its history, create, update and delete objects, and run admin actions.
- Authenticate with the admin session (CSRF-protected) or with opt-in hashed bearer tokens through a Django
  authentication backend.
- Support custom `AdminSite` instances.
- Generate per-model create, update and bulk edit tools whose input schemas come from the admin form fields,
  including inlines, and declare an output schema for every tool.
- Support inline formsets, file and image uploads, `save_as`, `prepopulated_fields`, `list_editable`,
  `date_hierarchy` filters, autocomplete and raw id lookups, and the user password change form.
- Return intermediate action pages for a confirmation step and file responses as base64 content.
- Implement the MCP authorization spec: protected resource and authorization server metadata, dynamic client
  registration, authorization code with PKCE through the admin login, rotating refresh tokens and revocation.
- Add `mcp_urls()` to mount the endpoint, OAuth endpoints and `.well-known` documents.

[Unreleased]: https://github.com/gabrielbchaves/django-mcp-admin/compare/v0.3.0...HEAD
[0.3.0]: https://github.com/gabrielbchaves/django-mcp-admin/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/gabrielbchaves/django-mcp-admin/compare/v0.1.2...v0.2.0
[0.1.2]: https://github.com/gabrielbchaves/django-mcp-admin/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/gabrielbchaves/django-mcp-admin/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/gabrielbchaves/django-mcp-admin/releases/tag/v0.1.0
