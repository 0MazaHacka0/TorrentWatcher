from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("monitor", "0004_globalconfig_ignore_stopped_topic_overlap"),
    ]

    operations = [
        migrations.AddField(
            model_name="globalconfig",
            name="start_after_verify",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="globalconfig",
            name="tracker_info_enabled",
            field=models.BooleanField(default=True),
        ),
        migrations.AddField(
            model_name="topic",
            name="tracker_exists",
            field=models.BooleanField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="topic",
            name="tracker_hash",
            field=models.CharField(blank=True, max_length=64),
        ),
        migrations.AddField(
            model_name="topic",
            name="tracker_registered_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="topic",
            name="tracker_checked_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
