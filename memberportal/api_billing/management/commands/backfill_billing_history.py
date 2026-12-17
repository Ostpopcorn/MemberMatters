"""Record each member's payments and subscription dates from Stripe.

Run it once after upgrading to the version that records payments, so the
history from before then is filled in. Safe to run again at any time.
"""

import stripe
from constance import config
from django.core.management.base import BaseCommand, CommandError

from api_billing.backfill import Backfill
from integrity.stripe_reader import StripeReader
from profile.models import Profile

DEFAULT_MAX_REQUESTS = 10_000


class Command(BaseCommand):
    help = (
        "Record each member's payments, and their subscriptions' dates, from "
        "Stripe. Only reads Stripe. Safe to run again: a second run changes nothing."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--member",
            type=int,
            metavar="USER_ID",
            help="Backfill only this member, by user ID.",
        )
        parser.add_argument(
            "--history",
            action="store_true",
            help=(
                "Also add each member's ended Stripe subscriptions that "
                "MemberMatters has no record of, with their payments. Costs a "
                "Stripe request per member."
            ),
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Count what would change, and change nothing.",
        )
        parser.add_argument(
            "--max-requests",
            type=int,
            default=DEFAULT_MAX_REQUESTS,
            help=f"Stop after this many Stripe requests. Defaults to {DEFAULT_MAX_REQUESTS}.",
        )

    def handle(self, *args, **options):
        if not (config.ENABLE_STRIPE and config.STRIPE_SECRET_KEY):
            raise CommandError(
                "Stripe isn't set up: it needs ENABLE_STRIPE and STRIPE_SECRET_KEY."
            )

        profile_ids = None
        if options["member"] is not None:
            profile = Profile.objects.filter(user_id=options["member"]).first()
            if profile is None:
                raise CommandError(f"No member with user ID {options['member']}.")
            profile_ids = [profile.pk]

        stripe.api_key = config.STRIPE_SECRET_KEY
        reader = StripeReader(
            rate=config.BILLING_AUDIT_MAX_RPS, max_requests=options["max_requests"]
        )
        dry_run = options["dry_run"]
        result = Backfill(reader, history=options["history"], dry_run=dry_run).run(
            profile_ids
        )

        self.stdout.write(
            f"Read {result.subscriptions} Stripe subscriptions and "
            f"{result.invoices} invoices in {reader.requests} requests."
        )
        if dry_run:
            self.stdout.write(
                f"Would record {result.payments} payments and set dates on "
                f"{result.dated} subscriptions. Nothing was changed."
            )
        else:
            self.stdout.write(
                f"Recorded {result.payments} payments and set dates on "
                f"{result.dated} subscriptions."
            )
        if options["history"]:
            verb = "Would add" if dry_run else "Added"
            self.stdout.write(f"{verb} {result.added} ended subscriptions as history.")
        for profile_id, subscription_id in result.missing:
            self.stdout.write(
                f"Stripe no longer has {subscription_id} (profile {profile_id}); "
                "left as it is."
            )
        for error in result.errors:
            self.stdout.write(error)
        if result.stopped:
            self.stdout.write(
                f"Stopped early: {result.stopped}. Run it again with a higher "
                "--max-requests."
            )
