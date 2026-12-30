"""Code-defined tracker modules; pure Python without Django model imports."""

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import NamedTuple
from urllib.parse import parse_qs, urljoin, urlsplit

from ..identity import NOT_REGISTERED
from ..security import origin


class TopicRef(NamedTuple):
    tracker: str
    external_id: str


class TorrentLink(HTMLParser):
    """Collects same-origin download links for exactly one topic ID."""

    def __init__(self, url: str, topic_id: str, path: str):
        super().__init__()
        self.url = url
        self.topic_id = topic_id
        self.path = path
        self.links: set[str] = set()

    def handle_starttag(self, tag, attrs):
        link = dict(attrs).get("href") if tag == "a" else None
        if link:
            parsed = urlsplit(urljoin(self.url, link))
            if (
                origin(parsed.geturl()) == origin(self.url)
                and parsed.path == self.path
                and not parsed.username
                and parse_qs(parsed.query).get("t") == [self.topic_id]
            ):
                self.links.add(parsed.geturl())


@dataclass(frozen=True)
class TrackerDefinition:
    key: str  # [a-z0-9_]{2,32}; never changes, part of the topic identity
    name: str  # display only, never identity
    canonical_host: str  # canonical topic URL and default fallback host
    topic_hosts: tuple[str, ...]  # built-in exact topic hosts
    announce_domains: tuple[str, ...]  # built-in authoritative announce domains (suffix match)
    auxiliary_domains: tuple[str, ...]  # built-in auxiliary trackers, never decide status
    prowlarr_definitions: tuple[str, ...] = ()  # Prowlarr definitionName hints, UI suggestion only
    unregistered_messages: frozenset[str] = field(default=frozenset(NOT_REGISTERED))
    url_example: str = ""

    def __post_init__(self):
        if not re.fullmatch(r"[a-z0-9_]{2,32}", self.key):
            raise ValueError(f"Invalid tracker key {self.key!r}.")

    def parse_topic(self, url: object, hosts: Iterable[str]) -> str | None:
        raise NotImplementedError

    def topic_url(self, external_id: str, host: str | None = None) -> str:
        raise NotImplementedError

    def download_links(self, page: bytes, page_url: str, external_id: str) -> set[str]:
        raise NotImplementedError


@dataclass(frozen=True)
class TorrentPierTracker(TrackerDefinition):
    """`/forum/viewtopic.php?t=<id>`, `/forum/dl.php?t=<id>`, cp1251 pages."""

    topic_path: str = "/forum/viewtopic.php"
    download_path: str = "/forum/dl.php"
    encoding: str = "cp1251"

    def parse_topic(self, url: object, hosts: Iterable[str]) -> str | None:
        if not isinstance(url, str):
            return None
        try:
            parsed = urlsplit(url)
            if (
                parsed.scheme not in {"http", "https"}
                or parsed.hostname not in set(hosts)
                or parsed.port is not None
                or parsed.username is not None
                or parsed.password is not None
                or parsed.path != self.topic_path
            ):
                return None
            topic_ids = parse_qs(parsed.query, keep_blank_values=True, max_num_fields=40).get("t", [])
            if len(topic_ids) == 1 and re.fullmatch(r"[0-9]{1,32}", topic_ids[0]):
                return topic_ids[0].lstrip("0") or None
        except ValueError:
            return None
        return None

    def topic_url(self, external_id: str, host: str | None = None) -> str:
        return f"https://{host or self.canonical_host}{self.topic_path}?t={external_id}"

    def download_links(self, page: bytes, page_url: str, external_id: str) -> set[str]:
        parser = TorrentLink(page_url, external_id, self.download_path)
        parser.feed(page.decode(self.encoding, "replace"))
        return parser.links
