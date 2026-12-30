import uuid

from django.db import models
from django.utils import timezone


class Policy(models.TextChoices):
    NOTIFY = "notify_only", "Notify only"
    MANUAL = "manual", "Require approval"
    AUTO = "auto", "Automatic"
    DISABLED = "disabled", "Disabled"


class UUIDModel(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    class Meta:
        abstract = True


class GlobalConfig(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    policy = models.CharField(choices=Policy, max_length=16, default=Policy.NOTIFY)
    remove_old = models.BooleanField(default=False)
    # Skip PATH_IN_USE for stopped torrents whose comment names the same tracker topic.
    ignore_stopped_topic_overlap = models.BooleanField(default=False)
    # Explicit permission to start a verified replacement whose predecessor was stopped.
    start_after_verify = models.BooleanField(default=False)
    # Automatic policy only: apply removed, renamed and resized files without approval.
    auto_layout_changes = models.BooleanField(default=False)
    # Look up topic existence and registration time through the Prowlarr indexer search.
    tracker_info_enabled = models.BooleanField(default=True)
    checks_enabled = models.BooleanField(default=True)
    check_minutes = models.PositiveIntegerField(default=10)
    sync_minutes = models.PositiveIntegerField(default=5)
    confirmation_checks = models.PositiveSmallIntegerField(default=2)
    timezone = models.CharField(max_length=80, default="UTC")
    log_retention_days = models.PositiveIntegerField(default=30)


class Client(UUIDModel):
    name = models.CharField(max_length=100, unique=True)
    base_url = models.URLField(max_length=500)
    username = models.CharField(max_length=200, blank=True)
    password_cipher = models.BinaryField(default=bytes, blank=True)
    tls_verify = models.BooleanField(default=True)
    timeout = models.PositiveSmallIntegerField(default=15)
    enabled = models.BooleanField(default=True)
    storage_group = models.CharField(max_length=100, blank=True)
    version = models.CharField(max_length=50, blank=True)
    api_version = models.CharField(max_length=50, blank=True)
    health = models.CharField(max_length=24, default="unknown")
    last_seen = models.DateTimeField(null=True, blank=True)


class Prowlarr(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    base_url = models.URLField(max_length=500, blank=True)
    secret_cipher = models.BinaryField(default=bytes, blank=True)
    timeout = models.PositiveSmallIntegerField(default=30)
    tls_verify = models.BooleanField(default=True)
    enabled = models.BooleanField(default=False)


class Tracker(models.Model):
    """Operator configuration of one code-defined tracker module (monitor.trackers.REGISTRY)."""

    key = models.CharField(primary_key=True, max_length=32)
    indexer_id = models.PositiveIntegerField(default=0)  # Prowlarr indexer; 0 = not selected
    fallback_enabled = models.BooleanField(default=False)
    fallback_host = models.CharField(max_length=253, blank=True)  # "" = definition.canonical_host
    cookie_cipher = models.BinaryField(default=bytes, blank=True)
    # Additional domains on top of the built-in definition lists, at most 10 each.
    topic_hosts = models.JSONField(default=list, blank=True)
    announce_hosts = models.JSONField(default=list, blank=True)
    auxiliary_hosts = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class TrackerIcon(models.Model):
    """Favicon of a tracker's site, kept apart from Tracker so its bytes load only when served."""

    tracker = models.OneToOneField(
        Tracker, on_delete=models.CASCADE, primary_key=True, related_name="icon", db_column="tracker_key"
    )
    data = models.BinaryField(default=bytes, blank=True)  # empty until the first successful download
    content_type = models.CharField(max_length=32, blank=True)
    sha256 = models.CharField(max_length=64, blank=True)
    checked_at = models.DateTimeField()  # last download attempt, successful or not
    changed_at = models.DateTimeField(null=True, blank=True)


class Topic(UUIDModel):
    # Stable identity is (tracker, external_id).
    tracker = models.ForeignKey(
        Tracker, on_delete=models.PROTECT, related_name="topics", db_column="tracker_key"
    )
    external_id = models.CharField(max_length=32)
    url = models.URLField(max_length=300)
    title = models.CharField(max_length=300, blank=True)
    enabled = models.BooleanField(default=True)
    policy = models.CharField(choices=Policy, max_length=16, blank=True)
    interval = models.PositiveIntegerField(null=True, blank=True)
    cron = models.CharField(max_length=100, blank=True)
    # Public tracker data; informational only, never a replacement trigger.
    tracker_exists = models.BooleanField(null=True, blank=True)
    tracker_hash = models.CharField(max_length=64, blank=True)
    tracker_registered_at = models.DateTimeField(null=True, blank=True)
    tracker_checked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["tracker", "external_id"], name="unique_tracker_topic")
        ]


class Binding(UUIDModel):
    topic = models.ForeignKey(Topic, related_name="bindings", on_delete=models.CASCADE)
    client = models.ForeignKey(Client, related_name="bindings", on_delete=models.PROTECT)
    active_hash = models.CharField(max_length=64, blank=True)
    enabled = models.BooleanField(default=True)
    policy = models.CharField(choices=Policy, max_length=16, blank=True)
    interval = models.PositiveIntegerField(null=True, blank=True)
    cron = models.CharField(max_length=100, blank=True)
    announce = models.CharField(max_length=24, default="unknown")
    state = models.CharField(max_length=32, default="unknown")
    consecutive = models.PositiveSmallIntegerField(default=0)
    next_check = models.DateTimeField(default=timezone.now, db_index=True)
    observed_at = models.DateTimeField(null=True, blank=True)
    state_at = models.DateTimeField(null=True, blank=True)
    snapshot = models.JSONField(default=dict, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["topic", "client"], name="unique_topic_client"),
            models.UniqueConstraint(
                fields=["client", "active_hash"],
                condition=~models.Q(active_hash=""),
                name="one_binding_per_active_hash",
            ),
        ]


class Job(UUIDModel):
    binding = models.ForeignKey(Binding, related_name="jobs", on_delete=models.SET_NULL, null=True)
    kind = models.CharField(max_length=24)
    state = models.CharField(max_length=28, default="queued", db_index=True)
    stage = models.CharField(max_length=32, blank=True)
    error = models.CharField(max_length=80, blank=True)
    previous_hash = models.CharField(max_length=64, blank=True)
    target_hash = models.CharField(max_length=64, blank=True)
    old_blob = models.BinaryField(default=bytes, blank=True)
    target_blob = models.BinaryField(default=bytes, blank=True)
    detail = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    started_at = models.DateTimeField(null=True)
    owner = models.UUIDField(null=True, editable=False)
    lease_expires = models.DateTimeField(null=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["binding"],
                condition=models.Q(
                    state__in=[
                        "queued",
                        "running",
                        "awaiting_approval",
                        "uncertain",
                        "cleanup_pending",
                    ]
                ),
                name="one_open_job_per_binding",
            )
        ]


class Event(UUIDModel):
    job = models.ForeignKey(Job, related_name="events", null=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    level = models.CharField(max_length=12)
    source = models.CharField(max_length=40)
    code = models.CharField(max_length=80, blank=True)
    message = models.TextField()
    topic = models.CharField(max_length=300, blank=True)
    client = models.CharField(max_length=100, blank=True)
    actor = models.CharField(max_length=150, blank=True)

    class Meta:
        ordering = ["-created_at"]


class Telegram(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    token_cipher = models.BinaryField(default=bytes, blank=True)
    chat_id = models.CharField(max_length=40, blank=True)
    thread_id = models.PositiveIntegerField(null=True, blank=True)
    events = models.JSONField(default=list, blank=True)
    enabled = models.BooleanField(default=False)


class Delivery(UUIDModel):
    key = models.CharField(max_length=180, unique=True)
    text = models.TextField()
    state = models.CharField(max_length=20, default="queued")
    attempt = models.PositiveSmallIntegerField(default=0)
    next_attempt = models.DateTimeField(default=timezone.now, db_index=True)
