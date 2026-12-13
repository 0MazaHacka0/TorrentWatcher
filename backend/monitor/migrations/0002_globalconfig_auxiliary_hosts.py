from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("monitor", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="globalconfig",
            name="auxiliary_hosts",
            field=models.JSONField(blank=True, default=list),
        ),
    ]
