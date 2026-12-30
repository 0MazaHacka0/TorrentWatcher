"""Tracker registry (code) and the runtime view merged with operator configuration (DB rows)."""

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from ..identity import DomainError
from .base import TopicRef, TorrentPierTracker, TrackerDefinition
from .pornolab import PORNOLAB
from .rutracker import RUTRACKER

__all__ = [
    "REGISTRY",
    "URL_IN_TEXT",
    "TopicRef",
    "TorrentPierTracker",
    "TrackerDefinition",
    "TrackerSettings",
    "Trackers",
    "builtin_refs",
]

REGISTRY: dict[str, TrackerDefinition] = {item.key: item for item in (RUTRACKER, PORNOLAB)}
URL_IN_TEXT = re.compile(r"https?://[^\s<>\x22\x27)\]]+", re.IGNORECASE)
COMMENT_LIMIT = 65_536


def merged(builtin: Iterable[str], extra: Iterable[str]) -> tuple[str, ...]:
    return tuple(sorted(set(builtin).union(extra)))


@dataclass(frozen=True)
class TrackerSettings:
    """One tracker definition merged with its configuration row."""

    definition: TrackerDefinition
    indexer_id: int = 0
    fallback_enabled: bool = False
    fallback_host: str = ""
    cookie_cipher: bytes = b""
    topic_hosts: tuple[str, ...] = ()
    announce_domains: tuple[str, ...] = ()
    auxiliary_domains: tuple[str, ...] = ()

    @classmethod
    def build(
        cls,
        definition: TrackerDefinition,
        *,
        indexer_id: int = 0,
        fallback_enabled: bool = False,
        fallback_host: str = "",
        cookie_cipher: bytes = b"",
        topic_hosts: Iterable[str] = (),
        announce_hosts: Iterable[str] = (),
        auxiliary_hosts: Iterable[str] = (),
    ) -> "TrackerSettings":
        return cls(
            definition=definition,
            indexer_id=indexer_id,
            fallback_enabled=fallback_enabled,
            fallback_host=fallback_host,
            cookie_cipher=bytes(cookie_cipher or b""),
            topic_hosts=merged(definition.topic_hosts, topic_hosts),
            announce_domains=merged(definition.announce_domains, announce_hosts),
            auxiliary_domains=merged(definition.auxiliary_domains, auxiliary_hosts),
        )

    @property
    def key(self) -> str:
        return self.definition.key

    @property
    def name(self) -> str:
        return self.definition.name

    def parse(self, url: object) -> str | None:
        return self.definition.parse_topic(url, self.topic_hosts)

    def ref(self, external_id: str) -> TopicRef:
        return TopicRef(self.key, external_id)


def comment_urls(comment: object) -> list[str]:
    if not isinstance(comment, str):
        return []
    return [match.group(0).rstrip(".,;!?") for match in URL_IN_TEXT.finditer(comment[:COMMENT_LIMIT])]


class Trackers:
    """All configured trackers, loaded once per request or job."""

    def __init__(self, items: Iterable[TrackerSettings]):
        self.items = {item.key: item for item in items}

    def get(self, key: str) -> TrackerSettings:
        try:
            return self.items[key]
        except KeyError:
            raise DomainError("TRACKER_NOT_CONFIGURED", f"Add the tracker {key} in Trackers first.") from None

    def parse_url(self, url: object) -> TopicRef | None:
        # Topic hosts of configured trackers are disjoint (validated on save), so the first match wins.
        for item in self.items.values():
            if external_id := item.parse(url):
                return TopicRef(item.key, external_id)
        return None

    def refs(self, comment: object) -> set[TopicRef]:
        return {ref for url in comment_urls(comment) if (ref := self.parse_url(url))}

    def __iter__(self) -> Iterator[TrackerSettings]:
        return iter(self.items.values())

    def __bool__(self) -> bool:
        return bool(self.items)

    def __len__(self) -> int:
        return len(self.items)


def builtin_refs(comment: object) -> set[TopicRef]:
    """Registry defaults only; diagnostics, never identity decisions."""
    return Trackers(TrackerSettings.build(item) for item in REGISTRY.values()).refs(comment)
