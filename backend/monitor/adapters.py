import json
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import parse_qs, urljoin, urlsplit

import httpx

from .diagnostics import debug_enabled, debug_event, safe_text
from .identity import DomainError, comment_topics, parse_topic
from .metadata import MAX_TORRENT, TorrentMetadata, parse_torrent, verify_announces
from .security import decrypt, endpoint, origin

# qBittorrent operations whose reply is a short status text or a small JSON summary without secrets.
TEXT_OPERATIONS = {
    "auth/login",
    "app/version",
    "app/webapiVersion",
    "torrents/add",
    "torrents/stop",
    "torrents/pause",
    "torrents/start",
    "torrents/resume",
    "torrents/recheck",
    "torrents/delete",
}
LIST_OPERATIONS = {"torrents/info", "torrents/trackers", "torrents/files"}


def network_reason(error: httpx.HTTPError) -> str:
    """Short, secret-free cause of a transport failure."""
    text = str(error).lower()
    if isinstance(error, httpx.TimeoutException):
        return "the request timed out"
    if "certificate" in text or "ssl" in text or "tls" in text:
        return "TLS verification failed"
    if "name or service not known" in text or "nodename nor servname" in text or "getaddrinfo" in text:
        return "the host name could not be resolved"
    if "refused" in text:
        return "the connection was refused"
    if "unreachable" in text:
        return "the network is unreachable"
    if isinstance(error, httpx.RemoteProtocolError):
        return "the connection was closed unexpectedly"
    if isinstance(error, httpx.ConnectError):
        return "the connection failed"
    return "a transport error occurred"


def read_response(client, method, url, limit=4 * 1024 * 1024, service="the configured service", **kwargs):
    try:
        with client.stream(method, url, **kwargs) as response:
            if response.is_redirect:
                raise DomainError("REDIRECT", "The service returned an unexpected redirect.")
            if response.status_code in {401, 403}:
                raise DomainError(
                    "AUTH_ERROR", "The service denied access. Check credentials and permissions."
                )
            if response.status_code == 429:
                raise DomainError("RATE_LIMIT", "The service is rate limiting requests. Retry later.")
            if response.is_error:
                operation = response.request.extensions.get("qb_operation")
                if operation and debug_enabled():
                    body = next(response.iter_bytes(512), b"")
                    debug_event(
                        "qbittorrent.error_body",
                        operation=operation,
                        http_status=response.status_code,
                        body=safe_text(body),
                    )
                raise DomainError("HTTP_ERROR", f"The service returned HTTP {response.status_code}.")
            output = bytearray()
            for chunk in response.iter_bytes(64 * 1024):
                output.extend(chunk)
                if len(output) > limit:
                    raise DomainError("RESPONSE_TOO_LARGE", "The service response exceeds the size limit.")
            return bytes(output)
    except httpx.HTTPError as error:
        reason = network_reason(error)
        debug_event(
            "http.network_error",
            service=service,
            host=urlsplit(url).hostname or "",
            error=type(error).__name__,
            reason=reason,
        )
        raise DomainError("NETWORK_ERROR", f"Could not communicate with {service}: {reason}.") from error


def decode_json(raw, expected):
    import json

    try:
        result = json.loads(raw)
        if not isinstance(result, expected):
            raise ValueError
        return result
    except (ValueError, UnicodeError) as error:
        raise DomainError("BAD_RESPONSE", "The service returned an unexpected response.") from error


def version_tuple(value):
    if re.fullmatch(r"v?[0-9]+(?:\.[0-9]+){1,3}(?:[-+][\w.-]+)?", value):
        return tuple(int(part) for part in re.match(r"v?([0-9.]+)", value)[1].split("."))
    raise DomainError("BAD_VERSION", "qBittorrent did not report a supported version.")


class QBittorrent:
    def __init__(self, config):
        self.base = endpoint(config.base_url)
        self.config = config
        self.http = httpx.Client(
            timeout=config.timeout,
            verify=config.tls_verify,
            trust_env=False,
            headers={"Referer": self.base + "/"},
            event_hooks={"response": [self.log_response]},
        )

    def log_response(self, response: httpx.Response) -> None:
        debug_event(
            "qbittorrent.http",
            client_id=str(self.config.pk),
            operation=response.request.extensions["qb_operation"],
            method=response.request.method,
            http_status=response.status_code,
            reason=safe_text(response.reason_phrase, 60),
            content_type=safe_text(response.headers.get("content-type", ""), 60),
        )

    def __enter__(self):
        try:
            if self.config.username or self.config.password_cipher:
                result = self.call(
                    "auth/login",
                    method="POST",
                    data={
                        "username": self.config.username,
                        "password": decrypt(self.config.password_cipher).decode(),
                    },
                )
                # qBittorrent < 5.1 answers 200 "Ok."; newer releases answer 204 with an empty body.
                # A wrong password is "Fails." (or 401/403, raised by read_response). An empty reply
                # without a session is caught by the authenticated app/version call below.
                if result.strip() not in {b"Ok.", b""}:
                    raise DomainError("AUTH_ERROR", "qBittorrent rejected the username or password.")
            self.version = self.call("app/version").decode("ascii", "replace").strip()
            self.api_version = self.call("app/webapiVersion").decode("ascii", "replace").strip()
            self.api = version_tuple(self.api_version)
            self.major = version_tuple(self.version)[0]
            if self.major not in {4, 5} or self.api < (2, 0):
                raise DomainError("UNSUPPORTED_CLIENT", "Configure a qBittorrent 4.x or 5.x Web UI.")
        except Exception:
            self.http.close()
            raise
        return self

    def __exit__(self, *args):
        self.http.close()

    def call(self, path, method="GET", **kwargs):
        result = read_response(
            self.http,
            method,
            self.base + "/api/v2/" + path,
            service=f"qBittorrent {self.config.name}" if getattr(self.config, "name", "") else "qBittorrent",
            extensions={"qb_operation": path},
            **kwargs,
        )
        if debug_enabled():
            self.log_body(path, result)
        return result

    def log_body(self, path: str, result: bytes) -> None:
        fields: dict[str, object] = {
            "client_id": str(self.config.pk),
            "operation": path,
            "bytes": len(result),
        }
        if path in TEXT_OPERATIONS:
            # Short status replies such as "Ok.", "Fails." or a version: safe to show verbatim.
            fields["body"] = safe_text(result)
        elif path in LIST_OPERATIONS:
            try:
                fields["items"] = len(json.loads(result))
            except (ValueError, TypeError):
                fields["items"] = None
        debug_event("qbittorrent.response", **fields)

    def info(self, hash_=""):
        params = {"hashes": hash_} if hash_ else {}
        return decode_json(self.call("torrents/info", params=params, limit=32 * 1024 * 1024), list)

    def torrent(self, hash_):
        return next((item for item in self.info(hash_) if item.get("hash") == hash_), None)

    def properties(self, hash_):
        return decode_json(self.call("torrents/properties", params={"hash": hash_}), dict)

    def trackers(self, hash_):
        return decode_json(self.call("torrents/trackers", params={"hash": hash_}), list)

    def files(self, hash_):
        return decode_json(self.call("torrents/files", params={"hash": hash_}, limit=16 * 1024 * 1024), list)

    def prefs(self):
        return decode_json(self.call("app/preferences"), dict)

    def export(self, hash_):
        if self.api < (2, 8, 11):
            return b""
        return self.call("torrents/export", params={"hash": hash_}, limit=MAX_TORRENT)

    def mutate(self, action, hash_):
        from .identity import HASH

        if not HASH.fullmatch(hash_):
            raise DomainError("INVALID_HASH", "An invalid torrent hash was rejected.")
        data = {"hashes": hash_}
        if action == "stop":
            action = "stop" if self.major >= 5 else "pause"
        elif action == "start":
            action = "start" if self.major >= 5 else "resume"
        elif action == "delete":
            data["deleteFiles"] = "false"
        elif action != "recheck":
            raise ValueError(action)
        self.call("torrents/" + action, method="POST", data=data)

    def add_stopped(self, payload, snapshot):
        if self.api < (2, 7):
            raise DomainError("UNSUPPORTED_CLIENT", "This Web API lacks explicit content layout support.")
        auto_tmm = bool(snapshot.get("auto_tmm"))
        data = {
            "category": snapshot["category"],
            "tags": ",".join(snapshot["tags"]),
            # With AutoTMM the category decides the path; qBittorrent ignores savepath anyway.
            "autoTMM": "true" if auto_tmm else "false",
            "contentLayout": "Original",
            "stopped" if self.major >= 5 else "paused": "true",
            "seedMode" if self.api >= (2, 16) else "skip_checking": "false",
        }
        if not auto_tmm:
            data["savepath"] = snapshot["save_path"]
        for source, target in (
            ("up_limit", "upLimit"),
            ("dl_limit", "dlLimit"),
            ("ratio_limit", "ratioLimit"),
            ("seeding_time_limit", "seedingTimeLimit"),
            ("inactive_seeding_time_limit", "inactiveSeedingTimeLimit"),
        ):
            if source in snapshot:
                data[target] = str(snapshot[source])
        if self.api >= (2, 8, 4):
            data["useDownloadPath"] = "false"
        if self.api >= (2, 8, 15):
            data["stopCondition"] = "None"
        if self.api >= (2, 10, 4):
            data["shareLimitAction"] = "Stop"
        result = self.call(
            "torrents/add",
            method="POST",
            data=data,
            files={"torrents": ("replacement.torrent", payload, "application/x-bittorrent")},
        )
        if result.strip() not in {b"", b"Ok."} and not (self.api >= (2, 13) and result.startswith(b"{")):
            raise DomainError("ADD_REJECTED", "qBittorrent reported that it could not add the torrent.")


@dataclass(frozen=True)
class Candidate:
    payload: bytes
    metadata: TorrentMetadata
    source: str


@dataclass(frozen=True)
class TrackerTopic:
    exists: bool
    info_hash: str = ""
    registered: str = ""


class ProwlarrAPI:
    def __init__(self, config):
        if not config.base_url or not config.secret_cipher:
            raise DomainError("SOURCE_NOT_CONFIGURED", "Configure Prowlarr and an API key first.")
        self.base = endpoint(config.base_url)
        self.indexer = config.indexer_id
        self.timeout = config.timeout
        self.verify = config.tls_verify
        self.key = decrypt(config.secret_cipher).decode()

    def client(self):
        return httpx.Client(
            timeout=self.timeout, verify=self.verify, trust_env=False, headers={"X-Api-Key": self.key}
        )

    def indexers(self):
        with self.client() as http:
            result = decode_json(
                read_response(http, "GET", self.base + "/api/v1/indexer", service="Prowlarr"), list
            )
        return [
            {
                "id": row["id"],
                "name": str(row["name"])[:150],
                "enabled": bool(row.get("enable")),
                "protocol": row.get("protocol"),
                "redirect": bool(row.get("redirect")),
            }
            for row in result
        ]

    def download_url(self, value):
        if not isinstance(value, str) or not value:
            raise DomainError("MISSING_DOWNLOAD", "The indexer did not return a proxied torrent file.")
        try:
            parsed = urlsplit(urljoin(self.base + "/", value))
            allowed = {
                urlsplit(self.base).path + f"/{self.indexer}/download",
                urlsplit(self.base).path + f"/api/v1/indexer/{self.indexer}/download",
            }
            if (
                origin(parsed.geturl()) != origin(self.base)
                or parsed.path not in allowed
                or parsed.username is not None
                or parsed.fragment
            ):
                raise ValueError
        except ValueError as error:
            raise DomainError(
                "UNTRUSTED_DOWNLOAD", "Enable proxied downloads in Prowlarr and verify its base URL."
            ) from error
        return parsed.geturl()

    def resolve(self, topic, query, current, settings):
        if self.indexer < 1:
            raise DomainError("INDEXER_REQUIRED", "Select the RuTracker indexer in Prowlarr settings.")
        params = {"indexerIds": self.indexer, "type": "search", "query": query[:180], "limit": 100}
        with self.client() as http:
            rows = decode_json(
                read_response(http, "GET", self.base + "/api/v1/search", params=params, service="Prowlarr"),
                list,
            )
            matches = [
                row
                for row in rows
                if row.get("indexerId") == self.indexer
                and parse_topic(row.get("infoUrl") or row.get("commentUrl"), settings.topic_hosts)
                == topic.external_id
            ]
            if len(matches) > 6:
                raise DomainError(
                    "AMBIGUOUS", "Too many results match this topic. Use a more specific search."
                )
            candidates = {}
            for row in matches:
                target = self.download_url(row.get("downloadUrl"))
                payload = read_response(http, "GET", target, limit=MAX_TORRENT, service="Prowlarr")
                parsed = parse_torrent(payload)
                comments = comment_topics(parsed.comment, settings.topic_hosts)
                if comments and comments != {topic.external_id}:
                    raise DomainError(
                        "TOPIC_MISMATCH", "The torrent comment disagrees with the indexer topic URL."
                    )
                verify_announces(parsed, settings.announce_hosts, settings.auxiliary_hosts)
                candidates[parsed.hash] = Candidate(payload, parsed, "Prowlarr")
        if len(candidates) > 1:
            raise DomainError("AMBIGUOUS", "Prowlarr returned multiple distinct hashes for the same topic.")
        if not candidates:
            raise DomainError("SOURCE_UNRESOLVED", "Prowlarr did not return an exact topic match.")
        if current in candidates:
            raise DomainError("NO_NEW_VERSION", "The source returned the active info hash.")
        return next(iter(candidates.values()))

    def topic_info(self, topic, query, settings) -> TrackerTopic:
        """Search the indexer for the exact topic ID; no torrent file is downloaded.

        A topic absent from the results was not found by this search, which is reported as such.
        """
        if self.indexer < 1:
            raise DomainError("INDEXER_REQUIRED", "Select the RuTracker indexer in Prowlarr settings.")
        params = {"indexerIds": self.indexer, "type": "search", "query": query[:180], "limit": 100}
        with self.client() as http:
            rows = decode_json(
                read_response(http, "GET", self.base + "/api/v1/search", params=params, service="Prowlarr"),
                list,
            )
        matches = [
            row
            for row in rows
            if isinstance(row, dict)
            and row.get("indexerId") == self.indexer
            and parse_topic(row.get("infoUrl") or row.get("commentUrl"), settings.topic_hosts)
            == topic.external_id
        ]
        if not matches:
            return TrackerTopic(exists=False)
        dates = sorted(value for row in matches if isinstance(value := row.get("publishDate"), str) and value)
        hashes = {
            value.lower()
            for row in matches
            if isinstance(value := row.get("infoHash"), str) and re.fullmatch(r"[0-9A-Fa-f]{40}", value)
        }
        return TrackerTopic(
            exists=True,
            info_hash=next(iter(hashes)) if len(hashes) == 1 else "",
            registered=dates[-1] if dates else "",
        )


class TorrentLink(HTMLParser):
    def __init__(self, url, topic_id):
        super().__init__()
        self.url = url
        self.topic_id = topic_id
        self.links = set()

    def handle_starttag(self, tag, attrs):
        link = dict(attrs).get("href") if tag == "a" else None
        if link:
            parsed = urlsplit(urljoin(self.url, link))
            if (
                origin(parsed.geturl()) == origin(self.url)
                and parsed.path == "/forum/dl.php"
                and not parsed.username
                and parse_qs(parsed.query).get("t") == [self.topic_id]
            ):
                self.links.add(parsed.geturl())


def resolve_fallback(config, topic, current, settings):
    try:
        base = endpoint("https://" + config.host)
        url = base + "/forum/viewtopic.php?t=" + topic.external_id
        if not config.cookie_cipher or not parse_topic(url, settings.topic_hosts):
            raise DomainError(
                "FALLBACK_CONFIG", "Configure an authorized RuTracker cookie and approved host."
            )
        with httpx.Client(
            timeout=20, trust_env=False, headers={"Cookie": decrypt(config.cookie_cipher).decode()}
        ) as http:
            page = read_response(http, "GET", url, service="RuTracker")
            parser = TorrentLink(url, topic.external_id)
            parser.feed(page.decode("cp1251", "replace"))
            if len(parser.links) != 1:
                raise DomainError(
                    "FALLBACK_UNAVAILABLE", "No authorized download link appeared on the RuTracker topic."
                )
            payload = read_response(
                http,
                "GET",
                next(iter(parser.links)),
                limit=MAX_TORRENT,
                service="RuTracker",
                headers={"Referer": url},
            )
        metadata = parse_torrent(payload)
        if comment_topics(metadata.comment, settings.topic_hosts) != {topic.external_id}:
            raise DomainError("TOPIC_MISMATCH", "The direct download does not confirm the exact topic.")
        verify_announces(metadata, settings.announce_hosts, settings.auxiliary_hosts)
        if metadata.hash == current:
            raise DomainError("NO_NEW_VERSION", "The direct download returned the active info hash.")
        return Candidate(payload, metadata, "RuTracker")
    except ValueError as error:
        raise DomainError("FALLBACK_UNAVAILABLE", "RuTracker returned invalid topic metadata.") from error
