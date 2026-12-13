"""Read-only refresh of torrent states from download clients, independent of tracker checks."""

from itertools import groupby

from django.core.cache import cache
from django.utils import timezone

from .adapters import QBittorrent
from .diagnostics import debug_event
from .identity import QB_STATES, DomainError
from .models import Binding
from .services import OPEN, client_offline, client_online, config, event, safe_snapshot

SYNC_KEY = "client-state-sync"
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
