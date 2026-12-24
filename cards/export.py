"""Render the public site to static files that can be served from S3 and CloudFront."""

from __future__ import annotations

from pathlib import Path

from django.contrib.staticfiles import finders
from django.template.loader import render_to_string
from django.templatetags.static import static
from django.urls import reverse

from . import games
from .models import Card
from .views import card_detail_context, last_sync, playables_context

ASSETS = ("cards/site.css", "cards/playables.js")


class ExportError(RuntimeError):
    pass


class _Writer:
    def __init__(self, root: Path):
        self.root = root
        self.stats = {"written": 0, "unchanged": 0, "removed": 0}

    def write(self, relative: str, content: bytes) -> None:
        """Write a file, leaving it untouched when the content is the same."""
        path = self.root / relative
        if path.is_file() and path.read_bytes() == content:
            self.stats["unchanged"] += 1
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        self.stats["written"] += 1


def _url_path(url: str) -> str:
    path = url.lstrip("/")
    return f"{path}index.html" if not path or path.endswith("/") else path


def export_site(output: Path) -> dict[str, int]:
    """Write a list page per game, a page per listed card, a 404 page and the assets.

    Card pages leave out the sync date, so a page only changes when its card
    does and a deploy only has to upload the difference.
    """
    # page_size=None puts every row on the page; playables.js does the paging.
    contexts = [playables_context(game, {}, page_size=None) for game in games.GAMES]
    rows = [row for context in contexts for row in context["page"].object_list]
    if not rows:
        raise ExportError("Nothing to list; run sync_prices first. The existing export was left alone.")

    writer = _Writer(output)
    for asset in ASSETS:
        writer.write(_url_path(static(asset)), Path(finders.find(asset)).read_bytes())

    slugs = sorted({row.printing.card.slug for row in rows})
    card_pages = set()
    for slug in slugs:
        relative = _url_path(reverse("cards:card_detail", args=[slug]))
        html = render_to_string("cards/card_detail.html", card_detail_context(Card.objects.get(slug=slug)))
        writer.write(relative, html.encode())
        card_pages.add(output / relative)

    for page in output.glob("card/*/index.html"):
        if page not in card_pages:
            page.unlink()
            page.parent.rmdir()
            writer.stats["removed"] += 1

    writer.write("404.html", render_to_string("cards/404.html", {"games": games.GAMES}).encode())
    for context in contexts:
        html = render_to_string(
            "cards/playables.html", {**context, "static_site": True, "last_sync": last_sync()}
        )
        writer.write(_url_path(reverse(context["game"].url_name)), html.encode())
    return {"rows": len(rows), "cards": len(slugs), **writer.stats}
