from datetime import timedelta
from typing import Any

from django.core.management.base import BaseCommand, CommandParser
from django.utils import timezone

from django_mcp_admin.models import AccessToken, AuthorizationCode, OAuthClient, RefreshToken

DEFAULT_UNUSED_CLIENT_DAYS = 7


class Command(BaseCommand):
    """Delete expired OAuth codes and tokens and dynamically registered clients nobody used."""

    help = (
        "Delete expired authorization codes, refresh tokens and access tokens, and dynamically "
        "registered OAuth clients that hold no tokens. Run it periodically."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        """Register command arguments."""
        parser.add_argument(
            "--unused-client-days",
            type=int,
            default=DEFAULT_UNUSED_CLIENT_DAYS,
            help="Delete dynamically registered clients without tokens that are older than this many "
            f"days (default: {DEFAULT_UNUSED_CLIENT_DAYS}).",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        """Delete what can no longer be used."""
        now = timezone.now()
        codes = AuthorizationCode.objects.filter(expires_at__lte=now).delete()[0]
        refresh_tokens = RefreshToken.objects.filter(expires_at__lte=now).delete()[0]
        access_tokens = (
            AccessToken.objects.filter(expires_at__lte=now)
            .exclude(refresh_tokens__expires_at__gt=now)
            .delete()[1]
            .get(AccessToken._meta.label, 0)
        )
        clients = (
            OAuthClient.objects.filter(
                dynamically_registered=True,
                created_at__lte=now - timedelta(days=options["unused_client_days"]),
                access_tokens__isnull=True,
                refresh_tokens__isnull=True,
                codes__isnull=True,
            )
            .delete()[1]
            .get(OAuthClient._meta.label, 0)
        )
        self.stdout.write(
            f"Deleted {codes} authorization codes, {refresh_tokens} refresh tokens, "
            f"{access_tokens} access tokens and {clients} unused clients."
        )
