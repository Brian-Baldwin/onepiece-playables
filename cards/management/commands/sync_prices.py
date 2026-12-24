import logging

import requests
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from cards.models import SyncRun
from cards.sync import run_sync

log = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Sync One Piece and Pokémon sets, printings and prices from TCGCSV."

    def add_arguments(self, parser):
        parser.add_argument(
            "--force",
            action="store_true",
            help="Sync even if TCGCSV has no new data since the last successful run.",
        )
        parser.add_argument(
            "--set",
            dest="sets",
            action="append",
            metavar="CODE",
            help="Only sync this set (TCGplayer abbreviation, e.g. OP09). Repeatable.",
        )

    def handle(self, *args, force=False, sets=None, **options):
        run = run_sync(force=force, only_sets=sets)
        stats = ", ".join(f"{k}={v}" for k, v in sorted(run.stats.items())) or "no changes"
        self.stdout.write(f"Sync {run.status}: {stats}")
        if run.message:
            self.stdout.write(run.message)
        self._ping_healthcheck(run)
        if run.status == SyncRun.Status.FAILED:
            raise CommandError("Sync failed")

    @staticmethod
    def _ping_healthcheck(run: SyncRun) -> None:
        if not settings.HEALTHCHECK_URL:
            return
        url = settings.HEALTHCHECK_URL.rstrip("/")
        if run.status == SyncRun.Status.FAILED:
            url += "/fail"
        try:
            requests.post(url, data=run.message[:10000].encode(), timeout=10)
        except requests.RequestException:
            log.warning("Healthcheck ping failed", exc_info=True)
