"""AWS Lambda entry point: the scheduled price sync, and republishing after a deploy."""

import os
import secrets

# Nothing here serves requests, so the key only has to exist.
os.environ.setdefault("DJANGO_SECRET_KEY", secrets.token_urlsafe(50))
os.environ.setdefault("DATABASE_URL", "sqlite:////tmp/db.sqlite3")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402  # pylint: disable=wrong-import-position

django.setup()

from cards.publish import publish  # noqa: E402  # pylint: disable=wrong-import-position


def handler(event, _context):
    """``{"mode": "republish"}`` rebuilds the pages without fetching prices."""
    mode = (event or {}).get("mode", "sync")
    if mode not in {"sync", "republish"}:
        raise ValueError(f"Unknown mode: {mode}")
    return publish(
        data_bucket=os.environ["DATA_BUCKET"],
        site_bucket=os.environ["SITE_BUCKET"],
        distribution_id=os.environ["DISTRIBUTION_ID"],
        sync=mode == "sync",
    )
