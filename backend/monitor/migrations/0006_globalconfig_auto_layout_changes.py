from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("monitor", "0005_tracker_topic_data"),
    ]

    operations = [
        migrations.AddField(
            model_name="globalconfig",
            name="auto_layout_changes",
            field=models.BooleanField(default=False),
        ),
    ]
