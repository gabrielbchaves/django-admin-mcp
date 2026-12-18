from typing import Any

from django.conf import settings

DEFAULTS: dict[str, Any] = {
    "ALLOWED_ORIGINS": [],
    "SERVER_NAME": "django-mcp-admin",
    "INSTRUCTIONS": None,
    "MAX_PAGE_SIZE": 100,
    "DEFAULT_PAGE_SIZE": 20,
    "MAX_RESPONSE_BYTES": 10 * 1024 * 1024,
    "OAUTH_ACCESS_TOKEN_TTL": 3600,
    "OAUTH_REFRESH_TOKEN_TTL": 30 * 24 * 3600,
    "OAUTH_CODE_TTL": 600,
    "OAUTH_DYNAMIC_REGISTRATION": True,
    "OAUTH_GRANT_TTL": 90 * 24 * 3600,
    "OAUTH_ALLOWED_REDIRECT_SCHEMES": [],
    "BASE_URL": None,
    "EXCLUDE_MODELS": [],
    "EXCLUDE_TOOLS": [],
    "TOOL_MODE": "auto",
    "MAX_TOOLS_LIST_BYTES": 300_000,
    "OUTPUT_SCHEMA": "compact",
    "TOOLS_LIST_PAGE_SIZE": None,
    "REVOKE_TOKENS_ON_PASSWORD_CHANGE": True,
}


def get_setting(name: str) -> Any:
    """Return a ``DJANGO_MCP_ADMIN`` setting, falling back to its default."""
    return getattr(settings, "DJANGO_MCP_ADMIN", {}).get(name, DEFAULTS[name])
