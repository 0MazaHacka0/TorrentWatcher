import hashlib
import re
import unicodedata
from dataclasses import dataclass

from .diagnostics import TRACKER_LOG_LIMIT, debug_enabled, debug_event, safe_text, tracker_url_details
from .identity import DomainError, announce_host, tracker_role
from .trackers import TrackerSettings, builtin_refs

MAX_TORRENT = 20 * 1024 * 1024
MAX_FILES = 10_000
DEVICE = re.compile(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?$", re.IGNORECASE)


class Parser:
    def __init__(self, data: bytes):
        self.data = data
        self.offset = 0
        self.items = 0
        self.info_range = None

    def parse(self, depth=0):
        self.items += 1
        if depth > 40 or self.items > 200_000 or self.offset >= len(self.data):
            raise ValueError
        token = self.data[self.offset]
        if 48 <= token <= 57:
            end = self.data.index(b":", self.offset, min(self.offset + 12, len(self.data)))
            digits = self.data[self.offset : end]
            if not re.fullmatch(rb"(?:0|[1-9][0-9]*)", digits):
                raise ValueError
            stop = end + 1 + int(digits)
            if stop > len(self.data):
                raise ValueError
            self.offset = stop
            return self.data[end + 1 : stop]
        self.offset += 1
        if token == ord("i"):
            end = self.data.index(b"e", self.offset, min(self.offset + 24, len(self.data)))
            digits = self.data[self.offset : end]
            if not re.fullmatch(rb"(?:0|-?[1-9][0-9]*)", digits):
                raise ValueError
            self.offset = end + 1
            return int(digits)
        if token not in (ord("l"), ord("d")):
            raise ValueError
        result = {} if token == ord("d") else []
        while self.offset < len(self.data) and self.data[self.offset] != ord("e"):
            if isinstance(result, list):
                result.append(self.parse(depth + 1))
            else:
                key = self.parse(depth + 1)
                if not isinstance(key, bytes) or key in result:
                    raise ValueError
                start = self.offset
                result[key] = self.parse(depth + 1)
                if depth == 0 and key == b"info":
                    self.info_range = start, self.offset
        if self.offset >= len(self.data):
            raise ValueError
        self.offset += 1
        return result


@dataclass(frozen=True)
class TorrentMetadata:
    hash: str
    name: str
    comment: str
    files: dict[str, int]
    announces: tuple[str, ...]


def component(value):
    raw = value.decode("utf-8")
    if (
        not raw
        or raw in {".", ".."}
        or raw.endswith((".", " "))
        or len(value) > 255
        or any(char in '\\/:*?"<>|' or unicodedata.category(char).startswith("C") for char in raw)
        or DEVICE.fullmatch(raw)
    ):
        raise ValueError
    return raw


def normalized_path(path):
    return unicodedata.normalize("NFC", path).casefold()


def parse_torrent(payload):
    if not 0 < len(payload) <= MAX_TORRENT:
        raise DomainError("INVALID_METADATA", "The torrent exceeds the metadata size limit.")
    try:
        parser = Parser(payload)
        fields = parser.parse()
        if not isinstance(fields, dict) or parser.offset != len(payload) or not parser.info_range:
            raise ValueError
        info = fields[b"info"]
        if b"meta version" in info or b"file tree" in info:
            raise DomainError(
                "UNSUPPORTED_METADATA", "BitTorrent v2 and hybrid layouts require a separate workflow."
            )
        if not isinstance(info, dict):
            raise ValueError
        name = component(info.get(b"name.utf-8", info[b"name"]))
        if b"files" in info and b"length" in info:
            raise ValueError
        records = info[b"files"] if b"files" in info else [{b"length": info[b"length"], b"path": []}]
        if not isinstance(records, list) or not 0 < len(records) <= MAX_FILES:
            raise ValueError
        files = {}
        seen = set()
        directories = set()
        for record in records:
            length = record[b"length"]
            parts = record.get(b"path.utf-8", record[b"path"])
            if (
                type(length) is not int
                or not 0 <= length < (1 << 63)
                or not isinstance(parts, list)
                or (b"files" in info and not parts)
                or record.get(b"attr")
                or b"symlink path" in record
            ):
                raise ValueError
            components = [name] + [component(part) for part in parts]
            path = "/".join(components)
            folded = normalized_path(path)
            ancestors = {normalized_path("/".join(components[:count])) for count in range(1, len(components))}
            if len(path) > 1024 or folded in seen or folded in directories or ancestors & seen:
                raise ValueError
            directories.update(ancestors)
            seen.add(folded)
            files[path] = length
        piece_length = info[b"piece length"]
        pieces = info[b"pieces"]
        if (
            type(piece_length) is not int
            or not 0 < piece_length <= 64 * 1024 * 1024
            or not isinstance(pieces, bytes)
            or sum(files.values()) == 0
            or len(pieces) != ((sum(files.values()) + piece_length - 1) // piece_length) * 20
        ):
            raise ValueError
        comment = fields.get(b"comment.utf-8", fields.get(b"comment", b"")).decode("utf-8", "replace")
        tiers = [("announce", fields[b"announce"])] if b"announce" in fields else []
        tiers.extend(
            (f"tier{index}", item)
            for index, group in enumerate(fields.get(b"announce-list", []), start=1)
            for item in group
        )
        start, end = parser.info_range
        metadata = TorrentMetadata(
            hashlib.sha1(payload[start:end]).hexdigest(),
            name,
            comment,
            files,
            tuple(value.decode("utf-8") for _, value in tiers),
        )
        if debug_enabled():
            debug_event(
                "torrent.trackers",
                info_hash=metadata.hash,
                name=safe_text(name, 120),
                comment_topics=sorted(f"{ref.tracker}:{ref.external_id}" for ref in builtin_refs(comment)),
                hosts=list(dict.fromkeys(map(announce_host, metadata.announces)))[:TRACKER_LOG_LIMIT],
                tracker_count=len(metadata.announces),
                trackers=[
                    {"tier": tier, **tracker_url_details(url)}
                    for (tier, _), url in list(zip(tiers, metadata.announces))[:TRACKER_LOG_LIMIT]
                ],
            )
        return metadata
    except (ValueError, TypeError, AttributeError, KeyError, IndexError, OverflowError) as error:
        raise DomainError(
            "INVALID_METADATA", "Prowlarr did not return safe, valid BitTorrent metadata."
        ) from error


def verify_announces(metadata: TorrentMetadata, tracker: TrackerSettings) -> None:
    """Require one authoritative tracker of the topic's tracker; every other URL must be authoritative
    or a permitted auxiliary of that same tracker."""
    domains = list(tracker.announce_domains)
    extra = list(tracker.auxiliary_domains)
    roles = [(announce_host(url), url) for url in metadata.announces]
    roles = [(host, tracker_role(host, domains, extra), url) for host, url in roles]
    rejected = next((item for item in roles if item[1] in {"rejected", "invalid"}), None)
    accepted = rejected is None and any(role == "tracker" for _, role, _ in roles)
    debug_event(
        "torrent.tracker_validation",
        info_hash=metadata.hash,
        result="accepted" if accepted else "rejected",
        tracker=tracker.key,
        allowed_domains=domains,
        auxiliary_domains=extra,
        trackers=[
            {**tracker_url_details(url), "role": role} for host, role, url in roles[:TRACKER_LOG_LIMIT]
        ],
    )
    if not metadata.announces:
        raise DomainError("TRACKER_MISMATCH", "The replacement metadata contains no tracker URL.")
    if rejected:
        host, role, url = rejected
        debug_event(
            "torrent.tracker_rejected",
            info_hash=metadata.hash,
            host=host,
            reason=role,
            allowed_domains=domains,
        )
        if role == "invalid":
            raise DomainError("TRACKER_MISMATCH", "The replacement contains an invalid tracker URL.")
        raise DomainError(
            "TRACKER_MISMATCH",
            f"The replacement contains an unapproved tracker {host}. "
            f"Add its domain to the allowed {tracker.name} domains in Settings if you trust it.",
        )
    if not accepted:
        raise DomainError(
            "TRACKER_MISMATCH", f"The replacement has no tracker from the allowed {tracker.name} domains."
        )
