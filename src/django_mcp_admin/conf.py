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
}


def get_setting(name: str) -> Any:
    """Return a ``DJANGO_MCP_ADMIN`` setting, falling back to its default."""
    return getattr(settings, "DJANGO_MCP_ADMIN", {}).get(name, DEFAULTS[name])
