from django.db import migrations, models

from main.letter_filenames import demand_letter_filename


def name_existing_letters(apps, schema_editor):
    db = schema_editor.connection.alias
    letters = apps.get_model("main", "DemandLetter").objects.using(db)
    # Earlier letters have no snapshot of these fields. Use the linked case
    # without opening, renaming or rewriting any archived Word files.
    for letter in letters.select_related("case__provider").iterator():
        letter.filename = demand_letter_filename(letter.case)
        letter.save(using=db, update_fields=["filename"])


class Migration(migrations.Migration):
    dependencies = [("main", "0014_provider_contacts")]

    operations = [
        migrations.AddField(
            model_name="demandletter",
            name="filename",
            field=models.CharField(default="", editable=False, max_length=255),
            preserve_default=False,
        ),
        migrations.RunPython(name_existing_letters, migrations.RunPython.noop),
    ]
