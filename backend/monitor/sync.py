"""Read-only refresh of torrent states from download clients, independent of tracker checks."""

from itertools import groupby

from django.core.cache import cache
from django.utils import timezone

from .adapters import QBittorrent
from .diagnostics import debug_event
from .identity import QB_STATES, DomainError
from .models import Binding, Topic
from .services import OPEN, client_offline, client_online, config, event, safe_snapshot, trackers

SYNC_KEY = "client-state-sync"
TRACKER_KEY = "tracker-topic-sync"
HASHES_PER_REQUEST = 100


def sync_due() -> bool:
    """Use the cache only as a scheduling hint; PostgreSQL keeps the observed state and time."""
    return cache.add(SYNC_KEY, timezone.now().isoformat(), max(config().sync_minutes * 60 - 5, 30))


def sync_client_states() -> int:
    """Read torrents/info for bound hashes and store each state. Never mutates a client."""
    bindings = (
        Binding.objects.filter(enabled=True, client__enabled=True, topic__enabled=True)
        .exclude(active_hash="")
        .exclude(jobs__state__in=OPEN)
        .select_related("client")
        .order_by("client_id")
        .distinct()
    )
    updated = 0
    for _, group in groupby(bindings, key=lambda item: item.client_id):
        items = list(group)
        client = items[0].client
        try:
            # Network calls happen outside any database transaction or global lock.
            with QBittorrent(client) as api:
                if client_online(client, api):
                    message = "The qBittorrent instance is reachable again."
                    event("info", "client", message, code="CLIENT_RESTORED")
                rows = {}
                hashes = [item.active_hash for item in items]
                for start in range(0, len(hashes), HASHES_PER_REQUEST):
                    chunk = hashes[start : start + HASHES_PER_REQUEST]
                    for row in api.info("|".join(chunk)):
                        if isinstance(row, dict) and row.get("hash") in chunk:
                            rows[row["hash"]] = row
        except DomainError as error:
            debug_event("client.sync_failed", client_id=str(client.pk), code=error.code)
            if error.code in {"NETWORK_ERROR", "AUTH_ERROR"} and client_offline(client, error):
                event("warning", "client", str(error), code="CLIENT_OFFLINE")
            continue
        now = timezone.now()
        for item in items:
            row = rows.get(item.active_hash)
            snapshot = safe_snapshot(row) if row else item.snapshot
            if row is None:
                state = "missing"
            else:
                state = snapshot["state"] if snapshot["state"] in QB_STATES else "unknown"
            # Skip the row if a job opened or the hash changed after the read.
            updated += (
                Binding.objects.filter(pk=item.pk, active_hash=item.active_hash)
                .exclude(jobs__state__in=OPEN)
                .update(state=state, snapshot=snapshot, state_at=now)
            )
        debug_event(
            "client.sync",
            client_id=str(client.pk),
            requested=len(items),
            found=len(rows),
            states={
                item.active_hash: (rows.get(item.active_hash) or {}).get("state", "missing") for item in items
            },
        )
    return updated


TRACKER_TOPICS_PER_CYCLE = 50


def tracker_due() -> bool:
    """Search the indexer at most once per tracker check interval."""
    return cache.add(TRACKER_KEY, timezone.now().isoformat(), max(config().check_minutes * 60 - 5, 60))


STOP_SYNC = {"NETWORK_ERROR", "AUTH_ERROR", "RATE_LIMIT"}


def tracker_source():
    """Prowlarr client for tracker data, or None when it is disabled or misconfigured."""
    from .adapters import ProwlarrAPI
    from .models import Prowlarr

    prowlarr = Prowlarr.objects.filter(pk=1, enabled=True).first()
    if not prowlarr:
        return None
    try:
        return ProwlarrAPI(prowlarr)
    except DomainError as error:
        debug_event("tracker.sync_failed", code=error.code)
        return None


def refresh_topic(source, configured, topic) -> int:
    """Store public tracker data for one topic; raises DomainError for source failures."""
    from django.utils.dateparse import parse_datetime

    binding = topic.bindings.exclude(snapshot={}).first()
    query = topic.title or (binding.snapshot.get("name", "") if binding else "")
    if not query:
        return 0
    try:
        tracker = configured.get(topic.tracker_id)
    except DomainError as error:
        debug_event(
            "tracker.sync_skipped", topic=topic.external_id, tracker=topic.tracker_id, reason=error.code
        )
        return 0
    if tracker.indexer_id < 1:
        debug_event(
            "tracker.sync_skipped",
            topic=topic.external_id,
            tracker=tracker.key,
            reason="indexer_not_selected",
        )
        return 0
    try:
        # Network call outside any transaction or global lock.
        item = source.topic_info(topic, query, tracker)
    except DomainError as error:
        debug_event("tracker.sync_failed", topic=topic.external_id, tracker=tracker.key, code=error.code)
        raise
    registered = parse_datetime(item.registered) if item.registered else None
    debug_event("tracker.topic", topic=topic.external_id, exists=item.exists, registered=item.registered)
    return Topic.objects.filter(pk=topic.pk).update(
        tracker_exists=item.exists,
        tracker_hash=item.info_hash,
        tracker_registered_at=registered,
        tracker_checked_at=timezone.now(),
    )


def refresh_topics(topics) -> int:
    source = tracker_source()
    if not source:
        return 0
    configured = trackers()
    updated = 0
    for topic in topics:
        try:
            updated += refresh_topic(source, configured, topic)
        except DomainError as error:
            if error.code in STOP_SYNC:
                break
    return updated


def sync_tracker_topics() -> int:
    """Store public tracker data for enabled topics. Informational; never starts a replacement."""
    from django.db.models import F

    topics = Topic.objects.filter(enabled=True).order_by(F("tracker_checked_at").asc(nulls_first=True))
    return refresh_topics(topics[:TRACKER_TOPICS_PER_CYCLE])


def sync_topics_now(topic_ids) -> int:
    """On-demand tracker data refresh for the given topics (import, manual check on tracker error)."""
    settings = config()
    if not (settings.checks_enabled and settings.tracker_info_enabled):
        return 0
    ids = [str(value) for value in topic_ids][:TRACKER_TOPICS_PER_CYCLE]
    return refresh_topics(Topic.objects.filter(pk__in=ids, enabled=True))
