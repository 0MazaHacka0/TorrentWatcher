from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("monitor", "0003_client_state_sync"),
    ]

    operations = [
        migrations.AddField(
            model_name="globalconfig",
            name="ignore_stopped_topic_overlap",
            field=models.BooleanField(default=False),
        ),
    ]
