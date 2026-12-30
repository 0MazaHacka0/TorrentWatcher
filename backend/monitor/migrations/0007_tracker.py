import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("monitor", "0006_globalconfig_auto_layout_changes"),
    ]

    operations = [
        migrations.CreateModel(
            name="Tracker",
            fields=[
                ("key", models.CharField(max_length=32, primary_key=True, serialize=False)),
                ("indexer_id", models.PositiveIntegerField(default=0)),
                ("fallback_enabled", models.BooleanField(default=False)),
                ("fallback_host", models.CharField(blank=True, max_length=253)),
                ("cookie_cipher", models.BinaryField(blank=True, default=bytes)),
                ("topic_hosts", models.JSONField(blank=True, default=list)),
                ("announce_hosts", models.JSONField(blank=True, default=list)),
                ("auxiliary_hosts", models.JSONField(blank=True, default=list)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
        ),
        migrations.AddField(
            model_name="topic",
            name="tracker",
            field=models.ForeignKey(
                db_column="tracker_key",
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="topics",
                to="monitor.tracker",
            ),
        ),
    ]
