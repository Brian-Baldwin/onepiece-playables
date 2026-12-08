"""Minimal client for TCGCSV (https://tcgcsv.com), a daily mirror of TCGplayer data."""

from __future__ import annotations

import logging
import time
from datetime import datetime

import requests
from django.conf import settings
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

log = logging.getLogger(__name__)


class TCGCSVError(RuntimeError):
    pass


class TCGCSVClient:
    def __init__(
        self,
        base_url: str | None = None,
        category_id: int | None = None,
        delay: float | None = None,
        session: requests.Session | None = None,
    ):
        self.base_url = (base_url or settings.TCGCSV_BASE_URL).rstrip("/")
        self.category_id = category_id or settings.TCGCSV_CATEGORY_ID
        self.delay = settings.TCGCSV_REQUEST_DELAY if delay is None else delay
        self.session = session or self._build_session()
        self._last_request = 0.0

    @staticmethod
    def _build_session() -> requests.Session:
        session = requests.Session()
        session.headers["User-Agent"] = settings.TCGCSV_USER_AGENT
        retry = Retry(
            total=4,
            backoff_factor=2,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=("GET",),
        )
        session.mount("https://", HTTPAdapter(max_retries=retry))
        session.mount("http://", HTTPAdapter(max_retries=retry))
        return session

    def _get(self, path: str) -> requests.Response:
        wait = self.delay - (time.monotonic() - self._last_request)
        if wait > 0:
            time.sleep(wait)
        url = f"{self.base_url}/{path.lstrip('/')}"
        try:
            response = self.session.get(url, timeout=30)
            response.raise_for_status()
        except requests.RequestException as exc:
            raise TCGCSVError(f"GET {url} failed: {exc}") from exc
        finally:
            self._last_request = time.monotonic()
        return response

    def _results(self, path: str) -> list[dict]:
        payload = self._get(path).json()
        if not payload.get("success", False):
            raise TCGCSVError(f"{path}: {payload.get('errors')}")
        return payload.get("results", [])

    def last_updated(self) -> datetime:
        text = self._get("last-updated.txt").text.strip()
        return datetime.fromisoformat(text)

    def groups(self) -> list[dict]:
        return self._results(f"tcgplayer/{self.category_id}/groups")

    def products(self, group_id: int) -> list[dict]:
        return self._results(f"tcgplayer/{self.category_id}/{group_id}/products")

    def prices(self, group_id: int) -> list[dict]:
        return self._results(f"tcgplayer/{self.category_id}/{group_id}/prices")
