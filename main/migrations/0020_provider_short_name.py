from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError
from django.db.models.functions import Length, Lower, Trim
from django.db.models.lookups import GreaterThan


def copy_official_names(apps, schema_editor):
    providers = apps.get_model("main", "MedicalServiceProvider").objects.using(schema_editor.connection.alias)
    providers.update(short_name=models.F("name"))


def guard_reversal(apps, schema_editor):
    providers = apps.get_model("main", "MedicalServiceProvider").objects.using(schema_editor.connection.alias)
    if providers.exclude(short_name=models.F("name")).exists():
        raise IrreversibleError("Preserve custom provider short names before reverting this migration.")


class Migration(migrations.Migration):
    dependencies = [("main", "0019_certified_mail")]

    operations = [
        migrations.AddField(
            model_name="medicalserviceprovider", name="short_name",
            field=models.CharField(max_length=200, default=""), preserve_default=False,
        ),
        migrations.RunPython(copy_official_names, guard_reversal),
        migrations.AddConstraint(
            model_name="medicalserviceprovider",
            constraint=models.CheckConstraint(
                condition=GreaterThan(Length(Trim("short_name")), 0), name="provider_has_short_name",
            ),
        ),
        migrations.AlterField(
            model_name="medicalserviceprovider", name="name",
            field=models.CharField("Official name", max_length=200),
        ),
        migrations.AlterModelOptions(
            name="medicalserviceprovider", options={"ordering": [Lower("short_name"), "pk"]},
        ),
    ]
