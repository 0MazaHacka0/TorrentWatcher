"""Tracker site favicons: downloaded from the tracker's own built-in host and refreshed daily.

Informational only. Requests carry no cookies or credentials, follow redirects only within the
tracker's built-in hosts, and accept raster images recognized by their magic bytes (no SVG).
"""

import hashlib
import re
import time
from datetime import timedelta
from html import unescape
from urllib.parse import urljoin, urlsplit

import httpx
from celery.exceptions import SoftTimeLimitExceeded
from django.utils import timezone

from .diagnostics import debug_event
from .identity import DomainError
from .models import Tracker, TrackerIcon
from .trackers import REGISTRY, TrackerDefinition

ICON_LIMIT = 256 * 1024
PAGE_LIMIT = 512 * 1024
MAX_REDIRECTS = 3
DEADLINE = 30.0  # seconds per fetch, redirects included
REFRESH = timedelta(days=1)
RETRY = timedelta(hours=1)  # a tracker without an icon yet is retried sooner
LINK = re.compile(r"<link\b[^>]*>", re.I)
ATTRIBUTE = re.compile(r"""([a-z-]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", re.I)


def sniff(data: bytes) -> str:
    """Content type by magic bytes; empty when the payload is not an accepted raster image."""
    if data.startswith(b"\x00\x00\x01\x00"):
        return "image/x-icon"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return ""


def allowed(definition: TrackerDefinition, url: str) -> bool:
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").casefold()
        port = parts.port
    except ValueError:
        return False
    root = definition.canonical_host.casefold()
    return (
        parts.scheme == "https"
        and port in (None, 443)
        and parts.username is None
        and parts.password is None
        and (host in definition.topic_hosts or host == root or host.endswith("." + root))
    )


def fetch(
    http: httpx.Client, definition: TrackerDefinition, url: str, limit: int, accept: str = "image/*"
) -> bytes:
    deadline = time.monotonic() + DEADLINE
    headers = {"Accept": accept, "Accept-Encoding": "identity"}
    for _ in range(MAX_REDIRECTS + 1):
        if not allowed(definition, url):
            raise DomainError("ICON_HOST", "The icon URL is outside the tracker's built-in hosts.")
        try:
            with http.stream("GET", url, headers=headers) as response:
                if response.is_redirect:
                    try:
                        url = urljoin(url, response.headers.get("location", ""))
                    except ValueError:
                        url = ""  # rejected by allowed() on the next iteration
                    continue
                if response.status_code != 200:
                    raise DomainError("HTTP_ERROR", f"The tracker returned HTTP {response.status_code}.")
                length = response.headers.get("content-length", "")
                if length.isdigit() and int(length) > limit:
                    raise DomainError("RESPONSE_TOO_LARGE", "The icon exceeds the size limit.")
                output = bytearray()
                for chunk in response.iter_bytes(64 * 1024):
                    output.extend(chunk)
                    if len(output) > limit:
                        raise DomainError("RESPONSE_TOO_LARGE", "The icon exceeds the size limit.")
                    if time.monotonic() > deadline:
                        raise DomainError("NETWORK_ERROR", "The tracker icon download took too long.")
                return bytes(output)
        except (httpx.HTTPError, httpx.InvalidURL) as error:
            raise DomainError("NETWORK_ERROR", "Could not download the tracker icon.") from error
    raise DomainError("REDIRECT", "The tracker redirected too many times.")


def page_icon(page: bytes, base: str) -> str:
    """First <link rel="icon"> of the home page, resolved against the page URL."""
    for tag in LINK.findall(page.decode("utf-8", "replace")):
        values = {name.casefold(): unescape(a or b or c) for name, a, b, c in ATTRIBUTE.findall(tag)}
        if "icon" in values.get("rel", "").casefold().split() and values.get("href"):
            try:
                return urljoin(base, values["href"].strip())
            except ValueError:
                continue
    return ""


def download(
    definition: TrackerDefinition, transport: httpx.BaseTransport | None = None
) -> tuple[bytes, str]:
    home = f"https://{definition.canonical_host}/"
    headers = {"User-Agent": "TorrentWatcher"}
    with httpx.Client(
        timeout=15, trust_env=False, follow_redirects=False, headers=headers, transport=transport
    ) as http:
        try:
            data = fetch(http, definition, urljoin(home, "/favicon.ico"), ICON_LIMIT)
            if kind := sniff(data):
                return data, kind
        except DomainError as error:
            if error.code == "NETWORK_ERROR":
                raise
        link = page_icon(fetch(http, definition, home, PAGE_LIMIT, accept="text/html"), home)
        if not link:
            raise DomainError("ICON_MISSING", "The tracker site declares no icon.")
        data = fetch(http, definition, link, ICON_LIMIT)
        if not (kind := sniff(data)):
            raise DomainError("ICON_FORMAT", "The tracker icon is not a supported image.")
        return data, kind


def refresh_icon(tracker: Tracker) -> bool:
    """Download one tracker's icon; keeps the previous icon on failure. Returns True if it changed."""
    now = timezone.now()
    current = TrackerIcon.objects.filter(pk=tracker.pk).first()
    try:
        # Network call outside any transaction or global lock.
        data, kind = download(REGISTRY[tracker.key])
    except DomainError as error:
        debug_event("tracker.icon_failed", tracker=tracker.key, code=error.code)
        TrackerIcon.objects.update_or_create(pk=tracker.pk, defaults={"checked_at": now})
        return False
    digest = hashlib.sha256(data).hexdigest()
    if current and current.sha256 == digest:
        TrackerIcon.objects.filter(pk=tracker.pk).update(checked_at=now)
        return False
    TrackerIcon.objects.update_or_create(
        pk=tracker.pk,
        defaults={"data": data, "content_type": kind, "sha256": digest, "checked_at": now, "changed_at": now},
    )
    debug_event("tracker.icon", tracker=tracker.key, content_type=kind, size=len(data))
    return True


def refresh_icons() -> int:
    """Refresh icons older than a day; trackers still without an icon are retried hourly."""
    now = timezone.now()
    icons = {icon.pk: icon for icon in TrackerIcon.objects.defer("data")}
    changed = 0
    for tracker in Tracker.objects.filter(key__in=REGISTRY):
        icon = icons.get(tracker.pk)
        if icon and icon.checked_at > now - (REFRESH if icon.sha256 else RETRY):
            continue
        try:
            changed += refresh_icon(tracker)
        except SoftTimeLimitExceeded:
            raise
        except Exception as error:  # one tracker (e.g. deleted mid-download) must not abort the pass
            debug_event("tracker.icon_failed", tracker=tracker.key, code=type(error).__name__)
    return changed
