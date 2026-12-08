import os

os.environ.setdefault("DJANGO_DEBUG", "1")
os.environ.setdefault("TCGCSV_REQUEST_DELAY", "0")

from .settings import *  # noqa: E402, F403  # pylint: disable=wildcard-import,unused-wildcard-import,wrong-import-position
