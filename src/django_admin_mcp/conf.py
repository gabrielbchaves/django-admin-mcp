from typing import Any

from django.conf import settings

DEFAULTS: dict[str, Any] = {
    "ALLOWED_ORIGINS": [],
    "SERVER_NAME": "django-admin-mcp",
    "INSTRUCTIONS": None,
    "MAX_PAGE_SIZE": 100,
    "DEFAULT_PAGE_SIZE": 20,
}


def get_setting(name: str) -> Any:
    """Return a ``DJANGO_ADMIN_MCP`` setting, falling back to its default."""
    return getattr(settings, "DJANGO_ADMIN_MCP", {}).get(name, DEFAULTS[name])
