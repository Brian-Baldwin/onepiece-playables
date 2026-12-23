from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from cards.export import ExportError, export_site


class Command(BaseCommand):
    help = "Export the public site as static files."

    def add_arguments(self, parser):
        parser.add_argument(
            "--output",
            type=Path,
            default=settings.BASE_DIR / "dist",
            help="Directory to write to (default: dist/).",
        )

    def handle(self, *args, output=None, **options):
        try:
            stats = export_site(output)
        except ExportError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(f"Exported to {output}: " + ", ".join(f"{k}={v}" for k, v in stats.items()))
