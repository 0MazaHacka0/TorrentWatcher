import re
from collections.abc import Iterable
from urllib.parse import parse_qs, urlsplit

DEFAULT_TOPICS = ("rutracker.org", "www.rutracker.org", "rutracker.net", "rutracker.nl")
# Authoritative RuTracker announce domains (bt.t-ru.org, bt2.t-ru.org, ...): they decide registration status.
DEFAULT_ANNOUNCES = ("t-ru.org",)
# Trackers RuTracker embeds in every .torrent next to bt*.t-ru.org. They are permitted in a replacement
# file but never decide registration status.
DEFAULT_AUXILIARY = ("retracker.local",)
DOMAIN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", re.ASCII | re.I)
URL_IN_TEXT = re.compile(r"https?://[^\s<>\x22\x27)\]]+", re.IGNORECASE)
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


def parse_topic(url, extra_hosts=()):
    if not isinstance(url, str):
        return None
    try:
        parsed = urlsplit(url)
        if (
            parsed.scheme not in {"http", "https"}
            or parsed.hostname not in set(DEFAULT_TOPICS) | set(extra_hosts)
            or parsed.port is not None
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path != "/forum/viewtopic.php"
        ):
            return None
        topic_ids = parse_qs(parsed.query, keep_blank_values=True, max_num_fields=40).get("t", [])
        if len(topic_ids) == 1 and re.fullmatch(r"[0-9]{1,32}", topic_ids[0]):
            return topic_ids[0].lstrip("0") or None
    except ValueError:
        return None
    return None


def comment_topics(comment, extra_hosts=()):
    if not isinstance(comment, str):
        return set()
    return {
        value
        for match in URL_IN_TEXT.finditer(comment[:65_536])
        if (value := parse_topic(match.group(0).rstrip(".,;!?"), extra_hosts))
    }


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


def allowed_announce_domains(extra_hosts: Iterable[str]) -> list[str]:
    return sorted(set(DEFAULT_ANNOUNCES).union(extra_hosts))


def allowed_auxiliary_domains(extra_hosts: Iterable[str]) -> list[str]:
    return sorted(set(DEFAULT_AUXILIARY).union(extra_hosts))


def approved_announce_host(host: str | None, domains: Iterable[str]) -> bool:
    return host is not None and any(host == domain or host.endswith("." + domain) for domain in domains)


def tracker_role(host: str | None, domains: Iterable[str], auxiliary: Iterable[str]) -> str:
    """Return tracker, auxiliary, rejected or invalid for an announce host."""
    if host is None:
        return "invalid"
    if approved_announce_host(host, domains):
        return "tracker"
    return "auxiliary" if approved_announce_host(host, auxiliary) else "rejected"


def unregistered_message(message: object) -> bool:
    return isinstance(message, str) and message.strip().casefold().rstrip(" .!?") in NOT_REGISTERED


def classify_trackers(trackers, extra_hosts=()):
    domains = allowed_announce_domains(extra_hosts)
    relevant = [
        tracker
        for tracker in trackers
        if isinstance(tracker, dict) and approved_announce_host(announce_host(tracker.get("url")), domains)
    ]
    working = any(item.get("status") == 2 for item in relevant)
    failed = any(
        item.get("status") in FAILED_STATUSES and unregistered_message(item.get("msg")) for item in relevant
    )
    if working:
        return "mixed" if failed else "working"
    if failed:
        return "not_registered"
    return "unreachable" if any(item.get("status") in FAILED_STATUSES for item in relevant) else "unknown"
