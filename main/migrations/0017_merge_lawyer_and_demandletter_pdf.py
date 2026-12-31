from django.db import migrations


class Migration(migrations.Migration):
    # Both branches start at 0011_case_comments and change separate models.
    dependencies = [
        ("main", "0012_lawyer"),
        ("main", "0016_demandletter_pdf"),
    ]

    operations = []
