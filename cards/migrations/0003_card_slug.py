from django.db import migrations, models
from django.db.models import F


def number_to_slug(apps, _schema_editor):
    """Every card so far is One Piece, where the number identifies the card."""
    apps.get_model("cards", "Card").objects.update(slug=F("number"))


class Migration(migrations.Migration):

    dependencies = [("cards", "0002_syncrun_is_partial")]

    operations = [
        migrations.AddField("card", "slug", models.CharField(max_length=128, null=True)),
        migrations.RunPython(number_to_slug, migrations.RunPython.noop),
    ]
