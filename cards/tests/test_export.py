# The `synced` fixture is requested for its side effect only.
# pylint: disable=unused-argument
import pytest
from django.core.management import CommandError, call_command

from cards.models import Card
from cards.sync import run_sync

from .test_sync import make_client

pytestmark = pytest.mark.django_db


@pytest.fixture
def synced():
    run_sync(make_client())


def export(path):
    call_command("export_site", output=path, verbosity=0)


def test_export_writes_site(tmp_path, synced):
    export(tmp_path)
    index = (tmp_path / "index.html").read_text(encoding="utf-8")
    assert index.count('<li class="tile"') == 2
    assert 'data-number="OP05-105"' in index
    assert "/static/cards/playables.js" in index
    assert "Prices as of" in index
    assert (tmp_path / "static/cards/playables.js").is_file()
    assert (tmp_path / "static/cards/site.css").is_file()
    assert (tmp_path / "404.html").is_file()
    assert [p.name for p in (tmp_path / "card").iterdir()] == ["OP05-105"]
    # The date would change every card page every day.
    assert "Prices as of" not in (tmp_path / "card/OP05-105/index.html").read_text(encoding="utf-8")


def test_export_is_incremental_and_removes_delisted_cards(tmp_path, synced):
    Card.objects.filter(number="OP05-001").update(playable_override=True)
    export(tmp_path)
    kept = tmp_path / "card/OP05-105/index.html"
    before = kept.stat().st_mtime_ns
    assert (tmp_path / "card/OP05-001").is_dir()

    Card.objects.filter(number="OP05-001").update(playable_override=False)
    export(tmp_path)
    assert not (tmp_path / "card/OP05-001").exists()
    assert kept.stat().st_mtime_ns == before


def test_export_refuses_empty_database(tmp_path):
    (tmp_path / "index.html").write_text("live", encoding="utf-8")
    with pytest.raises(CommandError, match="Nothing to list"):
        export(tmp_path)
    assert (tmp_path / "index.html").read_text(encoding="utf-8") == "live"
