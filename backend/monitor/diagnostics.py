import json
import logging
import re
from datetime import UTC, datetime
from urllib.parse import urlsplit

LOGGER = logging.getLogger("torrentwatcher")
TRACKER_LOG_LIMIT = 32
MESSAGE_LOG_LIMIT = 200
URL_IN_TEXT = re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^\s<>]+")
SECRET_IN_TEXT = re.compile(
    r"(?i)\b(api[-_]?key|apikey|token|passkey|pk|uk|password|authorization|cookie|sid)\s*[=:]\s*\S+"
)


def debug_enabled() -> bool:
    return LOGGER.isEnabledFor(logging.DEBUG)


def debug_event(event: str, **fields: object) -> None:
    """Write structured diagnostics using only caller-selected, sanitized fields."""
    if debug_enabled():
        LOGGER.debug(
            json.dumps(
                {"time": datetime.now(UTC).isoformat(), "level": "debug", "event": event, **fields},
                ensure_ascii=False,
                default=str,
            )
        )


def safe_text(value: object, limit: int = MESSAGE_LOG_LIMIT) -> str | None:
    """Return printable upstream text with URLs and credential-looking pairs removed."""
    if not isinstance(value, str | bytes):
        return None
    text = value.decode("utf-8", "replace") if isinstance(value, bytes) else value
    text = URL_IN_TEXT.sub("[URL]", text)
    text = SECRET_IN_TEXT.sub(r"\1=[redacted]", text)
    text = "".join(character if character.isprintable() else " " for character in text).strip()
    return text[:limit] + ("…" if len(text) > limit else "")


def tracker_url_details(url: object) -> dict[str, object]:
    """Describe an announce URL by scheme, host and port only: paths and queries may carry passkeys."""
    if not isinstance(url, str):
        return {"scheme": None, "host": None, "port": None}
    if url.startswith("** [") and url.endswith("] **"):
        # qBittorrent pseudo-trackers: ** [DHT] **, ** [PeX] **, ** [LSD] **.
        return {"scheme": None, "host": None, "port": None, "special": url.strip("* []")[:8]}
    try:
        parsed = urlsplit(url)
        port = parsed.port
        host = parsed.hostname
    except ValueError:
        return {"scheme": None, "host": None, "port": None}
    scheme = parsed.scheme.lower()
    return {
        "scheme": scheme if re.fullmatch(r"[a-z][a-z0-9+.-]{0,15}", scheme) else None,
        "host": safe_text(host, 253) if host else None,
        "port": port,
    }
