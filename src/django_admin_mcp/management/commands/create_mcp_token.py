from datetime import timedelta
from typing import Any

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.utils import timezone

from django_admin_mcp.models import AccessToken


class Command(BaseCommand):
    """Create an MCP access token for a staff user and print it once."""

    help = "Create an MCP access token for a staff user. The token is printed only once."

    def add_arguments(self, parser: CommandParser) -> None:
        """Register command arguments."""
        parser.add_argument("username")
        parser.add_argument("--name", default="mcp-client")
        parser.add_argument("--expires-in-days", type=int, default=None)

    def handle(self, *args: Any, **options: Any) -> None:
        """Create the token."""
        user_model = get_user_model()
        username_field = getattr(user_model, "USERNAME_FIELD", "username")
        try:
            user = user_model._default_manager.get(**{username_field: options["username"]})
        except user_model.DoesNotExist as exc:
            msg = f"User {options['username']!r} does not exist."
            raise CommandError(msg) from exc

        if not (getattr(user, "is_active", False) and getattr(user, "is_staff", False)):
            msg = "Tokens can only be created for active staff users."
            raise CommandError(msg)

        expires_at = None
        if options["expires_in_days"] is not None:
            expires_at = timezone.now() + timedelta(days=options["expires_in_days"])

        _token, raw = AccessToken.objects.create_token(user, options["name"], expires_at)
        self.stdout.write(raw)
