import re
from datetime import timedelta

import httpx
from celery import shared_task
from django.core.cache import cache
from django.utils import timezone

from .engine import MUTATIONS, process
from .identity import DomainError
from .models import Binding, Delivery, Event, Job, Telegram
from .security import decrypt
from .services import OPEN, config, enqueue, event, exclusive


def send_telegram(channel, message):
    token = decrypt(channel.token_cipher).decode()
    if not re.fullmatch(r"[0-9]{5,20}:[A-Za-z0-9_-]{20,100}", token):
        raise DomainError("TELEGRAM_CONFIG", "Enter a valid Telegram bot token.")
    body = {"chat_id": channel.chat_id, "text": message[:3500], "link_preview_options": {"is_disabled": True}}
    if channel.thread_id:
        body["message_thread_id"] = channel.thread_id
    try:
        with httpx.Client(timeout=12, trust_env=False) as client:
            response = client.post(f"https://api.telegram.org/bot{token}/sendMessage", json=body)
        if response.status_code == 429:
            seconds = response.json().get("parameters", {}).get("retry_after", 60)
            return max(1, min(int(seconds), 86400))
        if response.status_code != 200 or response.json().get("ok") is not True:
            raise DomainError(
                "TELEGRAM_HTTP", "Telegram rejected the request. Verify the bot and chat settings."
            )
    except (httpx.HTTPError, ValueError) as error:
        raise DomainError("TELEGRAM_NETWORK", "Could not send the Telegram notification.") from error
    return None


def notify(channel, now):
    for item in Delivery.objects.filter(state="queued", next_attempt__lte=now).order_by("next_attempt")[:10]:
        if not channel or not channel.enabled:
            item.state = "disabled"
        else:
            try:
                wait = send_telegram(channel, item.text)
                if wait is None:
                    item.state = "sent"
                    event("success", "telegram", "Telegram notification delivered.")
                else:
                    item.next_attempt = now + timedelta(seconds=wait)
            except DomainError as error:
                item.attempt += 1
                item.next_attempt = now + timedelta(minutes=2**item.attempt)
                if item.attempt >= 5:
                    item.state = "failed"
                event("warning", "telegram", str(error), code=error.code)
        item.save(update_fields=["state", "attempt", "next_attempt"])


@shared_task(name="monitor.dispatch")
def dispatch():
    cache.set("worker-pulse", timezone.now().isoformat(), 240)
    try:
        with exclusive():
            now = timezone.now()
            settings = config()
            for job in Job.objects.filter(state="running", lease_expires__lt=now):
                job.owner, job.lease_expires = None, None
                if job.detail.get("committed"):
                    job.state, job.error = "cleanup_pending", "CLEANUP_PENDING"
                elif job.stage in MUTATIONS:
                    job.state, job.error = "uncertain", "UNCERTAIN"
                else:
                    job.state, job.error = "queued", ""
                job.save()
                event(
                    "warning", "worker", f"The expired worker lease was reconciled as {job.state}.", job=job
                )
            Job.objects.filter(state="awaiting_approval", updated_at__lt=now - timedelta(minutes=30)).update(
                state="cancelled",
                error="PLAN_EXPIRED",
            )
            if settings.checks_enabled:
                due = Binding.objects.filter(
                    enabled=True, client__enabled=True, topic__enabled=True, next_check__lte=now
                )
                due = due.exclude(jobs__state__in=OPEN).order_by("next_check")[:50]
                for binding in due:
                    enqueue(binding, "check")
            job_id = (
                Job.objects.filter(state="queued").order_by("created_at").values_list("id", flat=True).first()
            )
            if not cache.get("last-event-cleanup"):
                Event.objects.filter(
                    actor="", created_at__lt=now - timedelta(days=settings.log_retention_days)
                ).delete()
                cache.set("last-event-cleanup", True, 3600)
    except DomainError as error:
        if error.code != "BUSY":
            raise
        return
    if job_id:
        try:
            process(job_id)
        except DomainError as error:
            if error.code != "BUSY":
                raise
    try:
        with exclusive():
            notify(Telegram.objects.filter(pk=1).first(), timezone.now())
    except DomainError as error:
        if error.code != "BUSY":
            raise


@shared_task(name="monitor.sync_states")
def sync_states():
    """Refresh torrent states from clients on their own schedule; read-only for the clients."""
    from .sync import sync_client_states, sync_due

    if config().checks_enabled and sync_due():
        sync_client_states()


@shared_task(name="monitor.sync_tracker")
def sync_tracker():
    """Refresh public tracker data for topics; read-only towards clients and the tracker."""
    from .sync import sync_tracker_topics, tracker_due

    settings = config()
    if settings.checks_enabled and settings.tracker_info_enabled and tracker_due():
        sync_tracker_topics()


@shared_task(name="monitor.sync_icons", soft_time_limit=600, time_limit=660)
def sync_icons():
    """Download tracker favicons that are missing or older than a day."""
    from .icons import refresh_icons

    refresh_icons()


@shared_task(name="monitor.sync_topics")
def sync_topics(topic_ids):
    """On-demand public tracker data refresh for selected topics; read-only."""
    from .sync import sync_topics_now

    sync_topics_now(topic_ids)
