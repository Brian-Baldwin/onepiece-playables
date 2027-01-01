# The fake takes boto3's own argument names.
# pylint: disable=invalid-name
import hashlib
import io
from datetime import timedelta

import pytest
from botocore.exceptions import ClientError
from django.core.management import CommandError, call_command
from django.utils import timezone

from cards import publish as publish_module
from cards.models import SyncRun
from cards.publish import DB_KEY, LOCK_KEY, DatabaseChangedError, PublishBusyError, PublishError, publish
from cards.sync import run_sync

from .test_sync import UPDATED, make_client, price

pytestmark = pytest.mark.django_db

DATA, SITE = "data", "site"


def client_error(code):
    return ClientError({"Error": {"Code": code}}, "Operation")


class FakeBody(io.BytesIO):
    def iter_chunks(self, _size):
        yield self.read()


class FakeAWS:
    """The parts of the S3, CloudFront, STS and Lambda clients that publishing uses."""

    def __init__(self):
        self.buckets = {DATA: {}, SITE: {}}
        self.puts = []
        self.invalidations = 0
        self.invoked = []
        self.path = None
        self.sync_with = None
        self.lock_time = None

    # S3
    def etag(self, bucket, key):
        return f'"{hashlib.md5(self.buckets[bucket][key]).hexdigest()}"'

    def get_object(self, Bucket, Key):
        if Key not in self.buckets[Bucket]:
            raise client_error("NoSuchKey")
        return {"Body": FakeBody(self.buckets[Bucket][Key]), "ETag": self.etag(Bucket, Key)}

    def head_object(self, Bucket, Key):
        if Key not in self.buckets[Bucket]:
            raise client_error("404")
        return {"LastModified": self.lock_time, "ETag": self.etag(Bucket, Key)}

    def put_object(self, Bucket, Key, Body, IfMatch=None, IfNoneMatch=None, **headers):
        exists = Key in self.buckets[Bucket]
        if (IfNoneMatch and exists) or (IfMatch and (not exists or self.etag(Bucket, Key) != IfMatch)):
            raise client_error("PreconditionFailed")
        self.buckets[Bucket][Key] = Body if isinstance(Body, bytes) else Body.read()
        if Key == LOCK_KEY:
            self.lock_time = timezone.now()
        else:
            self.puts.append((Bucket, Key, headers))
        return {"ETag": self.etag(Bucket, Key)}

    def delete_object(self, Bucket, Key, IfMatch=None):
        if IfMatch and IfMatch != self.etag(Bucket, Key):
            raise client_error("PreconditionFailed")
        del self.buckets[Bucket][Key]

    def get_paginator(self, _name):
        return self

    def paginate(self, Bucket):
        return [{"Contents": [{"Key": k, "ETag": self.etag(Bucket, k)} for k in self.buckets[Bucket]]}]

    # CloudFront
    def create_invalidation(self, **_kwargs):
        self.invalidations += 1

    # STS and Lambda
    def get_caller_identity(self):
        return {"Account": "123"}

    def invoke(self, **kwargs):
        self.invoked.append(kwargs)
        return {"Payload": io.BytesIO(b"{}")}

    def site_puts(self):
        return [key for bucket, key, _ in self.puts if bucket == SITE]


@pytest.fixture
def aws(monkeypatch, tmp_path):
    """Fake AWS, with a stand-in database file: the ORM keeps using the test database."""
    fake = FakeAWS()
    path = tmp_path / "db.sqlite3"
    monkeypatch.setattr(publish_module, "aws_client", lambda _service: fake)
    monkeypatch.setattr(publish_module, "database_path", lambda: path)
    monkeypatch.setattr(publish_module, "call_command", lambda *_a, **_k: path.touch())
    fake.path = path
    fake.sync_with = lambda client: monkeypatch.setattr(publish_module, "run_sync", lambda: run_sync(client))
    fake.sync_with(make_client())
    return fake


def run(**kwargs):
    return publish(data_bucket=DATA, site_bucket=SITE, distribution_id="D", **kwargs)


def test_first_run_publishes_everything(aws):
    result = run(sync=False)  # there's no database yet, so it syncs anyway
    assert result["sync"] == "success"
    assert result["listed"] == 2
    assert DB_KEY in aws.buckets[DATA]
    assert set(aws.buckets[SITE]) == {
        "index.html",
        "pokemon/index.html",
        "404.html",
        "card/OP05-105/index.html",
        "static/cards/site.css",
        "static/cards/playables.js",
    }
    assert aws.site_puts()[-1] == "index.html"
    assert aws.invalidations == 1
    headers = {key: h for _, key, h in aws.puts}
    assert headers["index.html"]["ContentType"] == "text/html; charset=utf-8"
    assert "immutable" in headers["static/cards/site.css"]["CacheControl"]
    assert "immutable" not in headers["index.html"]["CacheControl"]


def test_repeat_run_uploads_nothing(aws):
    run()
    aws.puts.clear()
    assert run()["sync"] == "skipped"
    assert not aws.puts


def test_publish_blocks_overlap_through_cache_invalidation(aws, monkeypatch):
    invalidate = aws.create_invalidation

    def overlapping(**kwargs):
        with pytest.raises(PublishBusyError):
            run(sync=False)
        assert LOCK_KEY in aws.buckets[SITE]
        invalidate(**kwargs)

    monkeypatch.setattr(aws, "create_invalidation", overlapping)
    run()
    assert LOCK_KEY not in aws.buckets[SITE]
    assert aws.invalidations == 1


def test_expired_lock_recovery_and_concurrent_takeover(aws, monkeypatch):
    aws.put_object(Bucket=SITE, Key=LOCK_KEY, Body=b"expired")
    aws.lock_time -= timedelta(minutes=12)
    head = aws.head_object

    def competitor(**kwargs):
        expired = head(**kwargs)
        aws.put_object(**kwargs, Body=b"new owner")
        return expired

    monkeypatch.setattr(aws, "head_object", competitor)
    with pytest.raises(PublishBusyError):
        run()
    assert aws.buckets[SITE] == {LOCK_KEY: b"new owner"}
    monkeypatch.setattr(aws, "head_object", head)
    aws.lock_time -= timedelta(minutes=12)
    assert run()["sync"] == "success"
    assert LOCK_KEY not in aws.buckets[SITE]


def test_removes_delisted_cards_but_keeps_old_assets(aws):
    aws.buckets[SITE] = {"card/OP01-001/index.html": b"old", "static/cards/site.old.css": b"old"}
    assert run()["deleted"] == 1
    assert "card/OP01-001/index.html" not in aws.buckets[SITE]
    assert "static/cards/site.old.css" in aws.buckets[SITE]


def test_failed_sync_leaves_site_alone(aws):
    aws.buckets[SITE]["index.html"] = b"live"
    aws.sync_with(make_client(groups=[{"groupId": 99, "abbreviation": "BAD", "name": "Bad"}]))
    with pytest.raises(PublishError, match="Sync failed"):
        run()
    assert aws.buckets[SITE] == {"index.html": b"live"}
    assert DB_KEY in aws.buckets[DATA]
    assert aws.invalidations == 0


def test_republish_retries_failed_snapshot_before_export(aws):
    run()
    live = aws.buckets[SITE].copy()
    later = UPDATED + timedelta(days=1)
    broken = make_client(updated=later)
    broken._groups[68].append({"groupId": 99, "abbreviation": "BAD"})  # pylint: disable=protected-access
    broken._prices[1][0] = price(10, 99, "Foil")  # pylint: disable=protected-access
    aws.sync_with(broken)
    for sync in (True, False):
        with pytest.raises(PublishError, match="Sync failed"):
            run(sync=sync)
        assert aws.buckets[SITE] == live
        assert aws.invalidations == 1

    aws.sync_with(make_client(updated=later))
    assert run(sync=False)["sync"] == "success"
    assert b"$99.00" not in aws.buckets[SITE]["index.html"]
    assert run(sync=False)["sync"] == "off"


def test_republish_refreshes_after_a_targeted_sync(aws):
    run()
    feed = make_client()
    feed._prices[1][0] = price(10, 89, "Foil")  # pylint: disable=protected-access
    assert run_sync(feed, only_sets=["OP05"]).status == SyncRun.Status.SUCCESS
    assert run(sync=False)["sync"] == "success"
    assert b"$89.00" not in aws.buckets[SITE]["index.html"]


def test_never_overwrites_a_newer_database(aws, monkeypatch):
    aws.buckets[DATA][DB_KEY] = b"original"

    def sync_while_someone_pushes():
        aws.buckets[DATA][DB_KEY] = b"newer"
        return run_sync(make_client())

    monkeypatch.setattr(publish_module, "run_sync", sync_while_someone_pushes)
    with pytest.raises(DatabaseChangedError):
        run()
    assert aws.buckets[DATA][DB_KEY] == b"newer"
    assert not aws.buckets[SITE]


@pytest.fixture
def commands(aws, monkeypatch):
    for name in ("pull_db", "push_db"):
        module = f"cards.management.commands.{name}"
        monkeypatch.setattr(f"{module}.aws_client", lambda _service: aws)
        monkeypatch.setattr(f"{module}.database_path", lambda: aws.path)
        monkeypatch.setattr(f"{module}.data_bucket", lambda: DATA)
    return aws


def test_pull_edit_push(commands):
    commands.buckets[DATA][DB_KEY] = b"live"
    commands.path.write_bytes(b"mine")
    call_command("pull_db")
    assert commands.path.read_bytes() == b"live"
    assert commands.path.with_name("db.sqlite3.bak").read_bytes() == b"mine"

    for edit in (b"edited", b"edited again"):  # a second push doesn't need another pull
        commands.path.write_bytes(edit)
        call_command("push_db")
        assert commands.buckets[DATA][DB_KEY] == edit
    assert len(commands.invoked) == 2


def test_push_refuses_when_live_database_changed(commands):
    commands.buckets[DATA][DB_KEY] = b"live"
    call_command("pull_db")
    commands.buckets[DATA][DB_KEY] = b"synced since"
    with pytest.raises(CommandError, match="Run pull_db again"):
        call_command("push_db")
    assert commands.buckets[DATA][DB_KEY] == b"synced since"
    assert not commands.invoked


def test_push_reports_upload_when_rebuild_is_busy(commands, monkeypatch):
    commands.buckets[DATA][DB_KEY] = b"live"
    call_command("pull_db")
    commands.path.write_bytes(b"edited")

    def busy(**_kwargs):
        return {"FunctionError": "Unhandled", "Payload": io.BytesIO(b'{"errorType":"PublishBusyError"}')}

    monkeypatch.setattr(commands, "invoke", busy)
    with pytest.raises(CommandError, match="Database uploaded, but the publisher is busy"):
        call_command("push_db")
    assert commands.buckets[DATA][DB_KEY] == b"edited"


def test_pull_without_a_live_database_keeps_the_local_one(commands):
    commands.path.write_bytes(b"mine")
    with pytest.raises(CommandError, match="Deploy first"):
        call_command("pull_db")
    assert commands.path.read_bytes() == b"mine"


@pytest.mark.usefixtures("aws")
def test_republish_syncs_when_a_game_was_added():
    run()
    SyncRun.objects.update(games="onepiece")  # as recorded before Pokémon was added
    assert run(sync=False)["sync"] == "success"
    assert run(sync=False)["sync"] == "off"
