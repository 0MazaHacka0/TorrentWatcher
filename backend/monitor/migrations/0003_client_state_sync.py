from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("monitor", "0002_globalconfig_auxiliary_hosts"),
    ]

    operations = [
        migrations.AddField(
            model_name="globalconfig",
            name="sync_minutes",
            field=models.PositiveIntegerField(default=5),
        ),
        migrations.AddField(
            model_name="binding",
            name="state_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
