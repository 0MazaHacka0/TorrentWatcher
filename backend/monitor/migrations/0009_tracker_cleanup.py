import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("monitor", "0008_tracker_data"),
    ]

    operations = [
        migrations.AlterField(
            model_name="topic",
            name="tracker",
            field=models.ForeignKey(
                db_column="tracker_key",
                on_delete=django.db.models.deletion.PROTECT,
                related_name="topics",
                to="monitor.tracker",
            ),
        ),
        migrations.AlterField(
            model_name="topic",
            name="external_id",
            field=models.CharField(max_length=32),
        ),
        migrations.AddConstraint(
            model_name="topic",
            constraint=models.UniqueConstraint(fields=("tracker", "external_id"), name="unique_tracker_topic"),
        ),
        migrations.RemoveField(model_name="prowlarr", name="indexer_id"),
        migrations.DeleteModel(name="Fallback"),
        migrations.RemoveField(model_name="globalconfig", name="topic_hosts"),
        migrations.RemoveField(model_name="globalconfig", name="announce_hosts"),
        migrations.RemoveField(model_name="globalconfig", name="auxiliary_hosts"),
    ]
