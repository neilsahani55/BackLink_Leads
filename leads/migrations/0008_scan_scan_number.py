from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("leads", "0007_scan_user"),
    ]

    operations = [
        migrations.AddField(
            model_name="scan",
            name="scan_number",
            field=models.PositiveIntegerField(default=0),
        ),
    ]
