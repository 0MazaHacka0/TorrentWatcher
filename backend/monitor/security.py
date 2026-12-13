import re
from urllib.parse import urlsplit

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings

from .identity import DomainError


def encrypt(value):
    return Fernet(settings.ENCRYPTION_KEY).encrypt(value.encode() if isinstance(value, str) else value)


def decrypt(cipher):
    if not cipher:
        return b""
    try:
        return Fernet(settings.ENCRYPTION_KEY).decrypt(bytes(cipher))
    except (InvalidToken, ValueError) as error:
        raise DomainError("KEY_ERROR", "The stored secret could not be decrypted.") from error


def endpoint(url):
    try:
        parsed = urlsplit(url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or not re.fullmatch(r"(?:/[A-Za-z0-9._~-]+)*/?", parsed.path)
            or any(part in {".", ".."} for part in parsed.path.split("/"))
        ):
            raise ValueError
        parsed.port
    except ValueError as error:
        raise DomainError(
            "INVALID_URL", "Use an HTTP(S) base URL with no credentials, query or fragment."
        ) from error
    return url.rstrip("/")


def origin(url):
    parsed = urlsplit(url)
    return (parsed.scheme, parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80))


def redacted(message):
    value = re.sub(r"(?i)https?://[^\s<>]+", "[URL]", str(message))
    value = re.sub(
        r"(?i)\b(api[-_]?key|token|passkey|password|authorization|cookie)\s*[=:]\s*\S+",
        r"\1=[redacted]",
        value,
    )
    return "".join(character for character in value if character.isprintable())[:1500]
