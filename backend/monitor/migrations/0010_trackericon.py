import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("monitor", "0009_tracker_cleanup"),
    ]

    operations = [
        migrations.CreateModel(
            name="TrackerIcon",
            fields=[
                (
                    "tracker",
                    models.OneToOneField(
                        db_column="tracker_key",
                        on_delete=django.db.models.deletion.CASCADE,
                        primary_key=True,
                        related_name="icon",
                        serialize=False,
                        to="monitor.tracker",
                    ),
                ),
                ("data", models.BinaryField(blank=True, default=bytes)),
                ("content_type", models.CharField(blank=True, max_length=32)),
                ("sha256", models.CharField(blank=True, max_length=64)),
                ("checked_at", models.DateTimeField()),
                ("changed_at", models.DateTimeField(blank=True, null=True)),
            ],
        ),
    ]
