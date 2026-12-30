from django.db import migrations, models


def copy_short_names(apps, schema_editor):
    db = schema_editor.connection.alias
    companies = apps.get_model("main", "InsuranceCompany").objects.using(db)
    names = apps.get_model("main", "InsuranceCompanyName").objects.using(db)
    # Keep every official row intact, including the old display name.
    label = names.filter(company_id=models.OuterRef("pk")).order_by("-is_primary", "pk")
    companies.update(short_name=models.Subquery(label.values("name")[:1]))
    if companies.filter(models.Q(short_name__isnull=True) | models.Q(short_name="")).exists():
        raise RuntimeError("Each insurer needs a name before migrating its display label.")


def restore_display_flags(apps, schema_editor):
    db = schema_editor.connection.alias
    companies = apps.get_model("main", "InsuranceCompany").objects.using(db)
    names = apps.get_model("main", "InsuranceCompanyName").objects.using(db)
    for pk, short_name in companies.values_list("pk", "short_name"):
        rows = names.filter(company_id=pk).order_by("pk")
        selected = rows.filter(name=short_name).first() or rows.first()
        if selected:
            names.filter(pk=selected.pk).update(is_primary=True)


class Migration(migrations.Migration):
    dependencies = [("main", "0008_demand_templates_and_letters")]

    operations = [
        migrations.AddField(
            model_name="insurancecompany", name="short_name",
            field=models.CharField(max_length=200, null=True),
        ),
        migrations.RunPython(copy_short_names, restore_display_flags),
        migrations.AlterField(
            model_name="insurancecompany", name="short_name", field=models.CharField(max_length=200),
        ),
        migrations.AddConstraint(
            model_name="insurancecompany",
            constraint=models.CheckConstraint(condition=~models.Q(short_name=""), name="insurer_has_short_name"),
        ),
        migrations.RemoveConstraint(model_name="insurancecompanyname", name="one_primary_name_per_insurer"),
        migrations.RemoveField(model_name="insurancecompanyname", name="is_primary"),
        migrations.AlterField(
            model_name="insurancecompanyname", name="name", field=models.CharField("Official name", max_length=200),
        ),
        migrations.AlterModelOptions(
            name="insurancecompanyname", options={"ordering": ["pk"], "verbose_name": "official company name"},
        ),
    ]
