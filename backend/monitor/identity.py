import re
from collections.abc import Iterable
from urllib.parse import urlsplit

DOMAIN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", re.ASCII | re.I)
HASH = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
# qBittorrent tracker status: 4 = not working; qBittorrent 5.x also reports 5 = tracker error
# (the tracker replied with a failure such as "Torrent not registered") and 6 = unreachable.
FAILED_STATUSES = {4, 5, 6}
NOT_REGISTERED = {"torrent not registered", "unregistered torrent", "not registered"}
STOPPED = {"pausedUP", "pausedDL", "stoppedUP", "stoppedDL"}
CHECKING = {"checkingDL", "checkingUP", "checkingResumeData"}
WRITING = {"downloading", "forcedDL", "stalledDL", "queuedDL", "metaDL", "moving"} | CHECKING
QB_STATES = (
    STOPPED
    | WRITING
    | {
        "error",
        "missingFiles",
        "uploading",
        "queuedUP",
        "stalledUP",
        "forcedUP",
        "allocating",
        "forcedMetaDL",
        "unknown",
    }
)


class DomainError(Exception):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def announce_host(url: object) -> str | None:
    if not isinstance(url, str) or not url or "\\" in url or any(c in url for c in "\r\n\t"):
        return None
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https", "udp"} or parsed.username is not None:
            return None
        parsed.port  # Reject malformed and out-of-range ports.
        host = (parsed.hostname or "").removesuffix(".")
        return host if len(host) <= 253 and DOMAIN.fullmatch(host) else None
    except ValueError:
        return None


def approved_announce_host(host: str | None, domains: Iterable[str]) -> bool:
    return host is not None and any(host == domain or host.endswith("." + domain) for domain in domains)


def tracker_role(host: str | None, domains: Iterable[str], auxiliary: Iterable[str]) -> str:
    """Return tracker, auxiliary, rejected or invalid for an announce host."""
    if host is None:
        return "invalid"
    if approved_announce_host(host, domains):
        return "tracker"
    return "auxiliary" if approved_announce_host(host, auxiliary) else "rejected"


def unregistered_message(message: object, phrases: Iterable[str] = NOT_REGISTERED) -> bool:
    return isinstance(message, str) and message.strip().casefold().rstrip(" .!?") in phrases


def classify_trackers(trackers, domains: Iterable[str], phrases: Iterable[str] = NOT_REGISTERED):
    """Classify qBittorrent tracker rows; only the given (merged) announce domains are relevant."""
    domains = tuple(domains)
    relevant = [
        tracker
        for tracker in trackers
        if isinstance(tracker, dict) and approved_announce_host(announce_host(tracker.get("url")), domains)
    ]
    working = any(item.get("status") == 2 for item in relevant)
    failed = any(
        item.get("status") in FAILED_STATUSES and unregistered_message(item.get("msg"), phrases)
        for item in relevant
    )
    if working:
        return "mixed" if failed else "working"
    if failed:
        return "not_registered"
    return "unreachable" if any(item.get("status") in FAILED_STATUSES for item in relevant) else "unknown"
