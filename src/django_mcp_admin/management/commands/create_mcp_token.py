from datetime import timedelta
from typing import Any

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.utils import timezone

from django_mcp_admin.models import DEFAULT_RESOURCE, AccessToken

DEFAULT_EXPIRY_DAYS = 90


class Command(BaseCommand):
    """Create an MCP access token for a staff user and print it once."""

    help = (
        "Create an MCP access token for a staff user. The token is printed only once. By default it "
        f"expires in {DEFAULT_EXPIRY_DAYS} days and only works on the MCP endpoint at {DEFAULT_RESOURCE!r}."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        """Register command arguments."""
        parser.add_argument("username")
        parser.add_argument("--name", default="mcp-client")
        expiry = parser.add_mutually_exclusive_group()
        expiry.add_argument(
            "--expires-in-days",
            type=int,
            default=DEFAULT_EXPIRY_DAYS,
            help=f"Days until the token expires (default: {DEFAULT_EXPIRY_DAYS}).",
        )
        expiry.add_argument("--no-expiry", action="store_true", help="Create a token that never expires.")
        resource = parser.add_mutually_exclusive_group()
        resource.add_argument(
            "--resource",
            default=DEFAULT_RESOURCE,
            help="Path of the MCP endpoint the token is valid for, as passed to mcp_urls() "
            f"(default: {DEFAULT_RESOURCE!r}).",
        )
        resource.add_argument(
            "--any-resource", action="store_true", help="Create a token valid on every MCP endpoint."
        )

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

        if options["expires_in_days"] <= 0:
            msg = "--expires-in-days must be positive."
            raise CommandError(msg)

        expires_at = None
        if not options["no_expiry"]:
            expires_at = timezone.now() + timedelta(days=options["expires_in_days"])

        resource = "" if options["any_resource"] else str(options["resource"]).strip("/")
        _token, raw = AccessToken.objects.create_token(user, options["name"], expires_at, resource=resource)
        self.stdout.write(raw)
