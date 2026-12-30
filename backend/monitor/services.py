import json
import re
import threading
from contextlib import contextmanager
from datetime import timedelta
from zoneinfo import ZoneInfo

from croniter import croniter
from django.db import connection, transaction
from django.utils import timezone

from .diagnostics import LOGGER, TRACKER_LOG_LIMIT, debug_enabled, debug_event, safe_text, tracker_url_details
from .identity import (
    HASH,
    QB_STATES,
    STOPPED,
    DomainError,
    announce_host,
    approved_announce_host,
    classify_trackers,
    unregistered_message,
)
from .models import Binding, Client, Delivery, Event, GlobalConfig, Job, Telegram, Topic, Tracker
from .security import redacted
from .trackers import REGISTRY, TopicRef, TrackerDefinition, Trackers, TrackerSettings

OPEN = ("queued", "running", "awaiting_approval", "uncertain", "cleanup_pending")
LOCAL_LOCK = threading.RLock()
LOCK_ID = 0x54_57_01
# A first Not Registered observation is re-checked after this delay rather than a full interval.
CONFIRMATION_DELAY = timedelta(seconds=75)

NOTIFICATION_CODES = {
    "NOT_REGISTERED",
    "APPROVAL",
    "UPDATED",
    "FAILED",
    "UNCERTAIN",
    "CLIENT_OFFLINE",
    "CLIENT_RESTORED",
    "SOURCE_ERROR",
    "CLEANUP_PENDING",
}


def config():
    return GlobalConfig.objects.get_or_create(pk=1)[0]


def definition_for(key: str) -> TrackerDefinition:
    """The code definition; a removed module yields an inert placeholder that matches nothing."""
    return REGISTRY.get(key) or TrackerDefinition(
        key=key, name=key, canonical_host="", topic_hosts=(), announce_domains=(), auxiliary_domains=()
    )


def tracker_settings(row: Tracker) -> TrackerSettings:
    return TrackerSettings.build(
        definition_for(row.key),
        indexer_id=row.indexer_id,
        fallback_enabled=row.fallback_enabled,
        fallback_host=row.fallback_host,
        cookie_cipher=bytes(row.cookie_cipher or b""),
        topic_hosts=row.topic_hosts,
        announce_hosts=row.announce_hosts,
        auxiliary_hosts=row.auxiliary_hosts,
    )


def trackers() -> Trackers:
    """Configured trackers merged with their code definitions; a plain DB read."""
    items = []
    for row in Tracker.objects.all():
        if row.key not in REGISTRY:
            debug_event("tracker.unknown_kind", key=row.key)
            continue
        items.append(tracker_settings(row))
    return Trackers(items)


def topic_ref(topic) -> TopicRef:
    return TopicRef(topic.tracker_id, topic.external_id)


@contextmanager
def exclusive():
    """Serialize write workflows across processes without keeping a DB transaction open over HTTP."""
    if connection.vendor == "postgresql":
        connection.ensure_connection()
        db_connection = connection.connection
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_lock(%s)", [LOCK_ID])
            acquired = cursor.fetchone()[0]
        if not acquired:
            raise DomainError("BUSY", "TorrentWatcher is processing another operation. Try shortly.")
        try:
            yield
        finally:
            if connection.connection is db_connection and not db_connection.closed:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_advisory_unlock(%s)", [LOCK_ID])
    else:
        if not LOCAL_LOCK.acquire(blocking=False):
            raise DomainError("BUSY", "TorrentWatcher is processing another operation.")
        try:
            yield
        finally:
            LOCAL_LOCK.release()


def event(level, source, message, *, code="", job=None, binding=None, actor="", dedup=None):
    target = binding or (job.binding if job and job.binding_id else None)
    entry = Event.objects.create(
        level=level,
        source=source,
        code=code,
        message=redacted(message),
        job=job,
        topic=redacted(target.topic.title or "#" + target.topic.external_id) if target else "",
        client=redacted(target.client.name) if target else "",
        actor=actor,
    )
    LOGGER.info(
        json.dumps(
            {
                "time": entry.created_at.isoformat(),
                "level": level,
                "source": source,
                "code": code,
                "message": entry.message,
                "job_id": str(job.pk) if job else None,
            },
            ensure_ascii=False,
        )
    )
    if code in NOTIFICATION_CODES:
        channel = Telegram.objects.filter(pk=1, enabled=True).first()
        if channel and code in channel.events:
            context = []
            if target:
                context.extend([entry.topic, f"#{target.topic.external_id}", entry.client, target.topic.url])
            if job:
                context.append(str(job.pk))
            Delivery.objects.get_or_create(
                key=dedup or f"{code}:{job.pk if job else entry.pk}",
                defaults={"text": "\n".join([entry.message, *context])[:3000]},
            )
    return entry


def policy(binding, settings):
    return binding.policy or binding.topic.policy or settings.policy


def advance(binding, settings, now):
    for item in (binding, binding.topic):
        if item.cron:
            return croniter(item.cron, now.astimezone(ZoneInfo(settings.timezone))).get_next(type(now))
        if item.interval is not None:
            return now + timedelta(minutes=item.interval)
    return now + timedelta(minutes=settings.check_minutes)


def client_online(client, api):
    old = client.health
    client.health, client.version, client.api_version = "online", api.version, api.api_version
    client.last_seen = timezone.now()
    client.save(update_fields=["health", "version", "api_version", "last_seen"])
    return old in {"offline", "auth_error"}


def client_offline(client, error):
    old = client.health
    client.health = "auth_error" if error.code == "AUTH_ERROR" else "offline"
    client.save(update_fields=["health"])
    return old != client.health


def safe_snapshot(row):
    tags = row.get("tags", "")
    result = {
        "hash": row.get("hash", ""),
        "name": redacted(row.get("name", ""))[:300],
        "state": row.get("state", "unknown"),
        "category": row.get("category", ""),
        "tags": sorted({tag.strip() for tag in tags.split(",") if tag.strip()})
        if isinstance(tags, str)
        else [],
        "save_path": row.get("save_path", ""),
        "content_path": row.get("content_path", ""),
        "progress": row.get("progress"),
        "size": row.get("total_size", row.get("size")),
        "dlspeed": row.get("dlspeed"),
        "upspeed": row.get("upspeed"),
        "seeds": row.get("num_seeds"),
        "peers": row.get("num_leechs"),
        "ratio": row.get("ratio"),
        "auto_tmm": row.get("auto_tmm"),
        "download_path": row.get("download_path") or "",
    }
    for field in ("up_limit", "dl_limit", "ratio_limit", "seeding_time_limit", "inactive_seeding_time_limit"):
        if type(row.get(field)) in {int, float}:
            result[field] = row[field]
    return result


def inventory(api, configured: Trackers, rows=None, limit=1000):
    torrents = api.info() if rows is None else rows
    if len(torrents) > limit:
        raise DomainError(
            "INVENTORY_LIMIT", f"Discovery is limited to {limit} entries. Use an explicit info hash."
        )
    for row in torrents:
        hash_ = row.get("hash", "")
        if HASH.fullmatch(hash_):
            yield row, configured.refs(api.properties(hash_).get("comment", ""))


def locate(binding, api, configured: Trackers, retired=None):
    retired = retired if retired is not None else set()
    wanted = {topic_ref(binding.topic)}
    if binding.active_hash:
        row = api.torrent(binding.active_hash)
        if not row:
            debug_event(
                "qbittorrent.locate",
                client_id=str(binding.client_id),
                topic_id=binding.topic.external_id,
                info_hash=binding.active_hash,
                result="hash_not_found",
            )
            return None
        ids = configured.refs(api.properties(binding.active_hash).get("comment", ""))
        debug_event(
            "qbittorrent.locate",
            client_id=str(binding.client_id),
            topic_id=binding.topic.external_id,
            info_hash=binding.active_hash,
            result="found",
            tracker=binding.topic.tracker_id,
            comment_topics=sorted(f"{ref.tracker}:{ref.external_id}" for ref in ids),
        )
        if ids != wanted:
            # A verified Prowlarr-only candidate may have no tracker topic URL in its comment.
            proved = binding.jobs.filter(
                target_hash=binding.active_hash,
                state__in=["succeeded", "cleanup_pending"],
                detail__source="Prowlarr",
            ).exists()
            if ids or not proved:
                raise DomainError(
                    "TOPIC_MISMATCH", "The bound torrent comment no longer identifies this topic."
                )
        return row

    rows = api.info()
    matches = []
    for row, ids in inventory(api, configured, rows):
        if ids == wanted and row["hash"] not in retired:
            matches.append(row)
    debug_event(
        "qbittorrent.locate",
        client_id=str(binding.client_id),
        topic_id=binding.topic.external_id,
        result="matched" if len(matches) == 1 else "ambiguous" if matches else "not_found",
        scanned=len(rows),
        matches=[row["hash"] for row in matches[:TRACKER_LOG_LIMIT]],
        retired_skipped=len(retired),
    )
    if len(matches) > 1:
        raise DomainError(
            "AMBIGUOUS_BINDING",
            "Multiple torrents match. Select an explicit info hash in the client assignment.",
        )
    return matches[0] if matches else None


def observe(job, api, settings, configured: Trackers):
    binding = job.binding
    tracker = configured.get(binding.topic.tracker_id)
    now = timezone.now()
    retired = set(
        binding.jobs.filter(state__in=["succeeded", "cleanup_pending"])
        .exclude(previous_hash="")
        .values_list("previous_hash", flat=True)
    )
    previous_announce = binding.announce
    old_count = binding.consecutive
    existing = locate(binding, api, configured, retired)
    binding.observed_at = binding.state_at = now
    binding.next_check = advance(binding, settings, now)
    if not existing:
        binding.announce, binding.state, binding.consecutive = "unknown", "missing", 0
        binding.save(
            update_fields=["announce", "state", "consecutive", "observed_at", "state_at", "next_check"]
        )
        event("info", "monitor", "No active torrent matched this client assignment.", job=job, code="MISSING")
        return None
    state = safe_snapshot(existing)
    hash_ = state["hash"]
    binding.active_hash = hash_
    binding.snapshot = state
    binding.state = state["state"]
    trackers = api.trackers(hash_)
    binding.announce = classify_trackers(
        trackers, tracker.announce_domains, tracker.definition.unregistered_messages
    )
    if debug_enabled():
        domains = list(tracker.announce_domains)
        raw_state = existing.get("state")
        debug_event(
            "qbittorrent.observation",
            job_id=str(job.pk),
            client_id=str(binding.client_id),
            tracker=tracker.key,
            info_hash=hash_,
            state=binding.state if binding.state in QB_STATES else "unknown",
            qb_state=raw_state
            if isinstance(raw_state, str) and re.fullmatch(r"\w{1,32}", raw_state)
            else None,
            progress=existing.get("progress"),
            seeds=existing.get("num_seeds"),
            peers=existing.get("num_leechs"),
            current_tracker=announce_host(existing.get("tracker")),
            announce=binding.announce,
            previous_announce=previous_announce,
            allowed_domains=domains,
            tracker_count=len(trackers),
            trackers=[
                {
                    "host": announce_host(item.get("url")),
                    "status": item["status"] if type(item.get("status")) is int else None,
                    "unregistered_message": unregistered_message(
                        item.get("msg"), tracker.definition.unregistered_messages
                    ),
                    "relevant": approved_announce_host(announce_host(item.get("url")), domains),
                    "tier": item["tier"] if type(item.get("tier")) is int else None,
                    "scheme": tracker_url_details(item.get("url"))["scheme"],
                    "special": tracker_url_details(item.get("url")).get("special"),
                    "message": safe_text(item.get("msg")),
                    "seeds": item["num_seeds"] if type(item.get("num_seeds")) is int else None,
                    "peers": item["num_peers"] if type(item.get("num_peers")) is int else None,
                }
                for item in trackers[:TRACKER_LOG_LIMIT]
                if isinstance(item, dict)
            ],
        )
    if binding.announce != "not_registered" or binding.state in STOPPED:
        binding.consecutive = 0
    elif previous_announce != "not_registered":
        binding.consecutive = 1
    elif binding.observed_at and binding.consecutive < settings.confirmation_checks:
        # Repeated manual clicks cannot count as a second independent observation.
        last = (
            binding.jobs.exclude(pk=job.pk)
            .filter(detail__announce="not_registered", detail__counted=True)
            .first()
        )
        if not last or last.updated_at <= now - timedelta(seconds=60):
            binding.consecutive += 1
    if binding.announce == "not_registered" and 0 < binding.consecutive < settings.confirmation_checks:
        # Confirm soon instead of waiting a full interval; later than the 60 s independence window.
        binding.next_check = min(binding.next_check, now + CONFIRMATION_DELAY)
    binding.save()
    job.detail = {
        **job.detail,
        "announce": binding.announce,
        "counted": binding.consecutive > old_count,
        "observed_hash": hash_,
        "observation": now.isoformat(),
    }
    job.save(update_fields=["detail", "updated_at"])
    if previous_announce != binding.announce:
        event(
            "warning" if binding.announce in {"not_registered", "unreachable", "mixed"} else "info",
            "tracker",
            f"Tracker status changed to {binding.announce}.",
            job=job,
        )
    return existing


TRACKER_ERRORS = {"not_registered", "mixed", "unreachable"}


def send_after_commit(name, args=()):
    """Queue a Celery task once the current transaction commits; best effort, periodic runs cover it."""
    from config.celery import app

    def send():
        try:
            app.send_task(name, args=list(args))
        except Exception as error:  # noqa: BLE001 - a broker outage must not fail the committed request.
            debug_event("task.queue_failed", task=name, error=type(error).__name__)

    transaction.on_commit(send)


def request_tracker_info(topic_ids):
    """Queue an on-demand tracker data refresh once the current transaction commits."""
    ids = [str(value) for value in topic_ids]
    if ids:
        send_after_commit("monitor.sync_topics", [ids])


@transaction.atomic
def enqueue(binding, kind, detail=None):
    Binding.objects.select_for_update().get(pk=binding.pk)
    open_job = binding.jobs.filter(state__in=OPEN).first()
    if open_job:
        if kind == "check" and open_job.kind == "check" and open_job.state in ("queued", "running"):
            return open_job
        raise DomainError("ACTIVE_JOB", "This client assignment already has an open job.")
    return Job.objects.create(binding=binding, kind=kind, detail=detail or {})


def stats():
    return {
        "topics": Topic.objects.filter(enabled=True).count(),
        "assignments": Binding.objects.count(),
        "needs_attention": Binding.objects.filter(
            announce__in=["not_registered", "mixed", "unreachable"]
        ).count(),
        "updated": Job.objects.filter(
            state="succeeded", kind__in=["update", "check", "plan"], target_hash__gt=""
        ).count(),
        "online": Client.objects.filter(enabled=True, health="online").count(),
        "clients": Client.objects.count(),
        "approvals": Job.objects.filter(state="awaiting_approval").count(),
        "uncertain": Job.objects.filter(state__in=["uncertain", "cleanup_pending"]).count(),
    }
