# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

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

[Unreleased]: https://github.com/gabrielbchaves/django-mcp-admin/compare/v0.1.1...HEAD
[0.1.1]: https://github.com/gabrielbchaves/django-mcp-admin/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/gabrielbchaves/django-mcp-admin/releases/tag/v0.1.0
