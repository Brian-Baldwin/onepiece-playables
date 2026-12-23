from botocore.exceptions import BotoCoreError, ClientError
from django.core.management.base import BaseCommand, CommandError

from cards.publish import PublishError, aws_client, data_bucket, database_path, download_database, etag_path


class Command(BaseCommand):
    help = "Download the live database from AWS to edit it locally."

    def handle(self, *args, **options):
        try:
            path = database_path()
            if path.is_file() and path.stat().st_size:
                backup = path.with_name(path.name + ".bak")
                backup.write_bytes(path.read_bytes())
                self.stdout.write(f"Kept your previous database as {backup}")
            etag = download_database(aws_client("s3"), data_bucket(), path)
        except (PublishError, BotoCoreError, ClientError) as exc:
            raise CommandError(str(exc)) from exc
        if etag is None:
            raise CommandError("There is no database in AWS yet. Deploy first.")
        etag_path(path).write_text(etag, encoding="utf-8")
        self.stdout.write(f"Downloaded to {path}. Edit it, then run push_db.")
