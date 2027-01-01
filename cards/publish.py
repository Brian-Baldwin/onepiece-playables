"""Run the site from S3: the SQLite database lives in one bucket, the exported pages in another."""

from __future__ import annotations

import hashlib
import logging
import tempfile
import uuid
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from django.conf import settings
from django.core.management import call_command
from django.db import connections
from django.utils import timezone

from .export import export_site
from .models import SyncRun
from .sync import covers_all_games, latest_attempt, run_sync

log = logging.getLogger(__name__)

DB_KEY = "db.sqlite3"
LOCK_KEY = ".publish.lock"
# Outlive the publisher's 600-second hard timeout in deploy/aws/template.yaml.
LOCK_LIFETIME = timedelta(minutes=11)

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
}
# Asset names contain a hash of their content. Pages are kept by CloudFront,
# which is cleared after each publish, and rechecked by browsers.
CACHE_ASSET = "public, max-age=31536000, immutable"
CACHE_PAGE = "public, max-age=0, s-maxage=86400, must-revalidate"


class PublishError(RuntimeError):
    pass


class DatabaseChangedError(PublishError):
    """The database in S3 is not the one that was downloaded."""


class PublishBusyError(PublishError):
    """A different Lambda invocation is already publishing."""


@contextmanager
def _publish_lock(s3, bucket: str):
    """Claim a unique ETag before reading the database, including on rebuilds."""
    key = {"Bucket": bucket, "Key": LOCK_KEY}
    try:
        lock = s3.head_object(**key)
    except ClientError as exc:
        if exc.response["Error"]["Code"] not in {"404", "NoSuchKey", "NotFound"}:
            raise
        condition = {"IfNoneMatch": "*"}
    else:
        if timezone.now() - lock["LastModified"] < LOCK_LIFETIME:
            raise PublishBusyError("Another publish is in progress")
        # A timed-out Lambda cannot clean up. Replace only the expired lock we saw.
        condition = {"IfMatch": lock["ETag"]}

    try:
        acquired = s3.put_object(**key, Body=uuid.uuid4().bytes, CacheControl="no-store", **condition)
    except ClientError as exc:
        if exc.response["Error"]["Code"] in {"PreconditionFailed", "ConditionalRequestConflict", "NoSuchKey"}:
            raise PublishBusyError("Another publisher changed the lock") from exc
        raise
    try:
        yield
    finally:
        s3.delete_object(**key, IfMatch=acquired["ETag"])


def aws_client(service: str):
    if service == "lambda":
        # A rebuild may have to retry a failed sync. Allow for the full Lambda timeout.
        return boto3.client(service, region_name=settings.AWS_REGION, config=Config(read_timeout=660))
    return boto3.client(service, region_name=settings.AWS_REGION)


def database_path() -> Path:
    config = settings.DATABASES["default"]
    if config["ENGINE"] != "django.db.backends.sqlite3":
        raise PublishError("The AWS database is SQLite; unset DATABASE_URL or point it at a SQLite file.")
    return Path(config["NAME"])


def etag_path(path: Path) -> Path:
    """Where pull_db notes which version it fetched, for push_db."""
    return path.with_name(path.name + ".etag")


def data_bucket() -> str:
    """The database bucket's name, for commands run outside Lambda (see deploy/aws/template.yaml)."""
    return f"op-playables-data-{aws_client('sts').get_caller_identity()['Account']}"


def download_database(s3, bucket: str, path: Path) -> str | None:
    """Fetch the database and return its ETag, or None (and no change) when there isn't one yet."""
    connections.close_all()
    try:
        response = s3.get_object(Bucket=bucket, Key=DB_KEY)
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "NoSuchKey":
            return None
        raise
    # Write to the side first so an interrupted download can't leave half a database.
    partial = path.with_name(path.name + ".part")
    with partial.open("wb") as file:
        for chunk in response["Body"].iter_chunks(1024 * 1024):
            file.write(chunk)
    partial.replace(path)
    return response["ETag"]


def upload_database(s3, bucket: str, path: Path, etag: str | None) -> str:
    """Store the database if S3 still holds the version we started from."""
    connections.close_all()
    condition = {"IfMatch": etag} if etag else {"IfNoneMatch": "*"}
    try:
        with path.open("rb") as file:
            return s3.put_object(Bucket=bucket, Key=DB_KEY, Body=file, **condition)["ETag"]
    except ClientError as exc:
        if exc.response["Error"]["Code"] in {"PreconditionFailed", "ConditionalRequestConflict"}:
            raise DatabaseChangedError("The database in S3 changed since it was downloaded.") from exc
        raise


def upload_site(s3, bucket: str, root: Path) -> dict[str, int]:
    """Make the bucket match the export, sending only what differs."""
    remote = {
        item["Key"]: item["ETag"].strip('"')
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket)
        for item in page.get("Contents", [])
    }
    local = {path.relative_to(root).as_posix(): path for path in root.rglob("*") if path.is_file()}
    stats = {"uploaded": 0, "deleted": 0}

    # Assets before the pages that use them, and the list after the cards it links to.
    for key in sorted(local, key=lambda k: (not k.startswith("static/"), k == "index.html", k)):
        content = local[key].read_bytes()
        if remote.get(key) == hashlib.md5(content, usedforsecurity=False).hexdigest():
            continue
        s3.put_object(
            Bucket=bucket,
            Key=key,
            Body=content,
            ContentType=CONTENT_TYPES[local[key].suffix],
            CacheControl=CACHE_ASSET if key.startswith("static/") else CACHE_PAGE,
        )
        stats["uploaded"] += 1

    # Old assets stay: a page someone already has open may still need them.
    for key in sorted(remote.keys() - local.keys()):
        if key.startswith("card/"):
            s3.delete_object(Bucket=bucket, Key=key)
            stats["deleted"] += 1
    return stats


def publish(*, data_bucket: str, site_bucket: str, distribution_id: str, sync: bool = True) -> dict:
    """Update prices (unless ``sync`` is off) and bring the live site up to date.

    A rebuild also syncs if the latest full run failed or did not cover all games.

    When the sync fails, the database keeps what did sync, the live site is
    left alone and the error is raised. The next run tries again.
    """
    s3 = aws_client("s3")
    with _publish_lock(s3, site_bucket):
        return _publish(s3, data_bucket, site_bucket, distribution_id, sync)


def _publish(s3, data_bucket: str, site_bucket: str, distribution_id: str, sync: bool) -> dict:
    path = database_path()
    connections.close_all()
    path.unlink(missing_ok=True)  # left over from an earlier run in the same Lambda
    etag = download_database(s3, data_bucket, path)
    call_command("migrate", interactive=False, verbosity=0)

    result: dict = {"sync": "off"}
    if sync or etag is None or not covers_all_games(latest_attempt()):
        run = run_sync()
        result["sync"] = run.status
        # Upload first: if another writer got in between, nothing goes live.
        if run.status != SyncRun.Status.SKIPPED:
            upload_database(s3, data_bucket, path, etag)
        if run.status == SyncRun.Status.FAILED:
            raise PublishError(f"Sync failed, the live site was left alone.\n{run.message}")

    with tempfile.TemporaryDirectory() as output:
        result["listed"] = export_site(Path(output))["rows"]
        result.update(upload_site(s3, site_bucket, Path(output)))

    # Always clear the cache, in case an earlier run uploaded pages and then failed here.
    aws_client("cloudfront").create_invalidation(
        DistributionId=distribution_id,
        InvalidationBatch={
            "Paths": {"Quantity": 1, "Items": ["/*"]},
            "CallerReference": uuid.uuid4().hex,
        },
    )
    log.info("Published: %s", result)
    return result
