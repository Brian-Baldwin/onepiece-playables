import json

from botocore.exceptions import BotoCoreError, ClientError
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from cards.publish import (
    DatabaseChangedError,
    PublishError,
    aws_client,
    data_bucket,
    database_path,
    etag_path,
    upload_database,
)


class Command(BaseCommand):
    help = "Upload the database fetched by pull_db and rebuild the live site from it."

    def handle(self, *args, **options):
        try:
            path = database_path()
            saved = etag_path(path)
            if not saved.is_file():
                raise CommandError("Run pull_db first.")
            etag = upload_database(aws_client("s3"), data_bucket(), path, saved.read_text(encoding="utf-8"))
            saved.write_text(etag, encoding="utf-8")
            self.stdout.write("Uploaded. Rebuilding the site...")
        except DatabaseChangedError as exc:
            raise CommandError(
                "The live database changed since pull_db, probably from a price sync. "
                "Nothing was uploaded. Run pull_db again and redo your edits."
            ) from exc
        except (PublishError, BotoCoreError, ClientError) as exc:
            raise CommandError(str(exc)) from exc

        try:
            response = aws_client("lambda").invoke(
                FunctionName=settings.AWS_PUBLISH_FUNCTION, Payload=json.dumps({"mode": "republish"})
            )
            result = response["Payload"].read().decode()
        except (BotoCoreError, ClientError) as exc:
            raise CommandError(f"Uploaded, but the rebuild could not be confirmed: {exc}") from exc
        if "FunctionError" in response:
            if json.loads(result).get("errorType") == "PublishBusyError":
                raise CommandError(
                    "Database uploaded, but the publisher is busy. Retry the rebuild with "
                    f"aws lambda invoke --function-name {settings.AWS_PUBLISH_FUNCTION} "
                    "--cli-read-timeout 660 --cli-binary-format raw-in-base64-out "
                    """--payload '{"mode":"republish"}' out.json"""
                )
            raise CommandError(f"Uploaded, but the rebuild failed: {result}")
        self.stdout.write(f"Done: {result}")
