"""Move the former global RuTracker configuration into a Tracker row (upgraded installs only)."""

from django.db import migrations

KEY = "rutracker"
# Frozen copy of the RuTracker built-ins at the time of this migration.
BUILTIN_TOPICS = {"rutracker.org", "www.rutracker.org", "rutracker.net", "rutracker.nl"}
BUILTIN_ANNOUNCES = {"t-ru.org"}
BUILTIN_AUXILIARY = {"retracker.local"}


def extra(values, builtin):
    return sorted({value for value in values or [] if value not in builtin})


def forward(apps, schema_editor):
    Topic = apps.get_model("monitor", "Topic")
    GlobalConfig = apps.get_model("monitor", "GlobalConfig")
    Prowlarr = apps.get_model("monitor", "Prowlarr")
    Fallback = apps.get_model("monitor", "Fallback")
    Tracker = apps.get_model("monitor", "Tracker")
    settings = GlobalConfig.objects.filter(pk=1).first()
    prowlarr = Prowlarr.objects.filter(pk=1).first()
    fallback = Fallback.objects.filter(pk=1).first()
    if not (Topic.objects.exists() or settings or prowlarr or fallback):
        return  # Fresh install: the operator adds trackers explicitly.
    host = fallback.host if fallback else ""
    Tracker.objects.get_or_create(
        key=KEY,
        defaults={
            "indexer_id": prowlarr.indexer_id if prowlarr else 0,
            "fallback_enabled": bool(fallback and fallback.enabled),
            "fallback_host": "" if host in {"", "rutracker.org"} else host,
            # Ciphertext copied byte for byte; the Fernet key is unchanged.
            "cookie_cipher": bytes(fallback.cookie_cipher) if fallback else b"",
            "topic_hosts": extra(settings.topic_hosts if settings else [], BUILTIN_TOPICS),
            "announce_hosts": extra(settings.announce_hosts if settings else [], BUILTIN_ANNOUNCES),
            "auxiliary_hosts": extra(settings.auxiliary_hosts if settings else [], BUILTIN_AUXILIARY),
        },
    )
    Topic.objects.filter(tracker__isnull=True).update(tracker_id=KEY)


def reverse(apps, schema_editor):
    Topic = apps.get_model("monitor", "Topic")
    GlobalConfig = apps.get_model("monitor", "GlobalConfig")
    Prowlarr = apps.get_model("monitor", "Prowlarr")
    Fallback = apps.get_model("monitor", "Fallback")
    Tracker = apps.get_model("monitor", "Tracker")
    if Topic.objects.exclude(tracker_id=KEY).exists():
        raise RuntimeError("Remove non-RuTracker topics before downgrading.")
    row = Tracker.objects.filter(key=KEY).first()
    if not row:
        return
    Prowlarr.objects.filter(pk=1).update(indexer_id=row.indexer_id)
    Fallback.objects.update_or_create(
        pk=1,
        defaults={
            "host": row.fallback_host or "rutracker.org",
            "cookie_cipher": bytes(row.cookie_cipher),
            "enabled": row.fallback_enabled,
        },
    )
    GlobalConfig.objects.filter(pk=1).update(
        topic_hosts=row.topic_hosts, announce_hosts=row.announce_hosts, auxiliary_hosts=row.auxiliary_hosts
    )


class Migration(migrations.Migration):
    dependencies = [
        ("monitor", "0007_tracker"),
    ]

    operations = [migrations.RunPython(forward, reverse)]
