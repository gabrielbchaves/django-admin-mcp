# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Serve the Django admin as an MCP server over the Streamable HTTP transport, implemented with plain Django.
- Support MCP protocol revisions `2025-03-26`, `2025-06-18`, `2025-11-25` and the stateless `2026-07-28`.
- Expose admin tools to list models, describe a ModelAdmin, list, search, filter, sort and paginate objects,
  get an object and its history, create, update and delete objects, and run admin actions.
- Authenticate with the admin session (CSRF-protected) or with opt-in hashed bearer tokens through a Django
  authentication backend.
- Support custom `AdminSite` instances.

[Unreleased]: https://github.com/gabrielbchaves/django-admin-mcp/commits/main
