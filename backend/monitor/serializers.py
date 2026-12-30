import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from croniter import croniter
from rest_framework import serializers

from .identity import DOMAIN, HASH, DomainError, approved_announce_host
from .models import Binding, Client, Event, GlobalConfig, Job, Prowlarr, Telegram, Topic, Tracker
from .security import encrypt, endpoint
from .services import NOTIFICATION_CODES, definition_for, tracker_settings, trackers
from .trackers import REGISTRY, TrackerSettings


def hosts(value):
    if not isinstance(value, list) or len(value) > 10:
        raise serializers.ValidationError("Provide up to 10 bare domain names.")
    if any(not isinstance(host, str) or len(host) > 253 or not DOMAIN.fullmatch(host) for host in value):
        raise serializers.ValidationError("Provide bare domain names without wildcards, ports or schemes.")
    return sorted({host.lower() for host in value})


class ConfigSerializer(serializers.ModelSerializer):
    def validate_base_url(self, value):
        try:
            return endpoint(value) if value else ""
        except DomainError as error:
            raise serializers.ValidationError(str(error)) from error

    def save(self, **kwargs):
        for input_name, model_name in getattr(self, "encrypted_fields", {}).items():
            value = self.validated_data.pop(input_name, None)
            if value is not None and (value or self.validated_data.pop("clear_secret", False)):
                kwargs[model_name] = encrypt(value) if value else b""
        self.validated_data.pop("clear_secret", None)
        return super().save(**kwargs)


class ClientSerializer(ConfigSerializer):
    # CharField instead of URLField: Django's URLValidator rejects single-label hosts
    # such as Docker service names (http://qbittorrent:8080). endpoint() validates instead.
    base_url = serializers.CharField(max_length=500, trim_whitespace=True)
    password = serializers.CharField(
        required=False, allow_blank=True, write_only=True, trim_whitespace=False, max_length=1000
    )
    clear_secret = serializers.BooleanField(required=False, write_only=True)
    has_password = serializers.SerializerMethodField()
    timeout = serializers.IntegerField(min_value=2, max_value=60, required=False)
    encrypted_fields = {"password": "password_cipher"}

    def get_has_password(self, obj) -> bool:
        return bool(obj.password_cipher)

    def validate(self, attrs):
        if attrs.get("clear_secret"):
            attrs.setdefault("password", "")
        return attrs

    class Meta:
        model = Client
        fields = [
            "id",
            "name",
            "base_url",
            "username",
            "password",
            "clear_secret",
            "has_password",
            "enabled",
            "tls_verify",
            "timeout",
            "storage_group",
            "version",
            "api_version",
            "health",
            "last_seen",
        ]
        read_only_fields = ["id", "version", "api_version", "health", "last_seen"]


class ProwlarrSerializer(ConfigSerializer):
    base_url = serializers.CharField(max_length=500, allow_blank=True, required=False, trim_whitespace=True)
    api_key = serializers.CharField(required=False, allow_blank=True, write_only=True, max_length=500)
    has_key = serializers.SerializerMethodField()
    timeout = serializers.IntegerField(min_value=2, max_value=60, required=False)
    encrypted_fields = {"api_key": "secret_cipher"}

    def get_has_key(self, obj) -> bool:
        return bool(obj.secret_cipher)

    class Meta:
        model = Prowlarr
        fields = ["base_url", "api_key", "has_key", "enabled", "timeout", "tls_verify"]


def host_list(help_text):
    return serializers.ListField(
        child=serializers.CharField(max_length=253), max_length=10, required=False, help_text=help_text
    )


class TrackerSerializer(ConfigSerializer):
    key = serializers.ChoiceField(choices=sorted(REGISTRY))
    name = serializers.SerializerMethodField()
    indexer_id = serializers.IntegerField(min_value=0, required=False)
    fallback_host = serializers.CharField(max_length=253, required=False, allow_blank=True)
    cookie = serializers.CharField(
        required=False, allow_blank=True, write_only=True, trim_whitespace=False, max_length=5000
    )
    clear_cookie = serializers.BooleanField(required=False, write_only=True)
    has_cookie = serializers.SerializerMethodField()
    topic_hosts = host_list("Additional exact topic hosts (mirrors).")
    announce_hosts = host_list("Additional authoritative announce domains. Each includes its subdomains.")
    auxiliary_hosts = host_list(
        "Additional trackers permitted in a replacement file that never decide registration status. "
        "Each includes its subdomains."
    )
    builtin_topic_hosts = serializers.SerializerMethodField()
    builtin_announce_domains = serializers.SerializerMethodField()
    builtin_auxiliary_domains = serializers.SerializerMethodField()
    allowed_topic_hosts = serializers.SerializerMethodField()
    allowed_announce_domains = serializers.SerializerMethodField()
    allowed_auxiliary_domains = serializers.SerializerMethodField()
    topics = serializers.SerializerMethodField()
    url_example = serializers.SerializerMethodField()
    prowlarr_definitions = serializers.SerializerMethodField()
    encrypted_fields = {"cookie": "cookie_cipher"}

    validate_topic_hosts = staticmethod(hosts)
    validate_announce_hosts = staticmethod(hosts)
    validate_auxiliary_hosts = staticmethod(hosts)

    @staticmethod
    def runtime(obj: Tracker) -> TrackerSettings:
        return tracker_settings(obj)

    def get_name(self, obj: Tracker) -> str:
        return definition_for(obj.key).name

    def get_has_cookie(self, obj: Tracker) -> bool:
        return bool(obj.cookie_cipher)

    def get_builtin_topic_hosts(self, obj: Tracker) -> list[str]:
        return list(definition_for(obj.key).topic_hosts)

    def get_builtin_announce_domains(self, obj: Tracker) -> list[str]:
        return list(definition_for(obj.key).announce_domains)

    def get_builtin_auxiliary_domains(self, obj: Tracker) -> list[str]:
        return list(definition_for(obj.key).auxiliary_domains)

    def get_allowed_topic_hosts(self, obj: Tracker) -> list[str]:
        return list(self.runtime(obj).topic_hosts)

    def get_allowed_announce_domains(self, obj: Tracker) -> list[str]:
        return list(self.runtime(obj).announce_domains)

    def get_allowed_auxiliary_domains(self, obj: Tracker) -> list[str]:
        return list(self.runtime(obj).auxiliary_domains)

    def get_topics(self, obj: Tracker) -> int:
        return obj.topics.count()

    def get_url_example(self, obj: Tracker) -> str:
        return definition_for(obj.key).url_example

    def get_prowlarr_definitions(self, obj: Tracker) -> list[str]:
        return list(definition_for(obj.key).prowlarr_definitions)

    def validate_key(self, value):
        if self.instance and value != self.instance.key:
            raise serializers.ValidationError("The tracker type cannot be changed.")
        return value

    def validate_cookie(self, value):
        if not value.isascii() or any(character in value for character in "\r\n"):
            raise serializers.ValidationError("Enter the HTTP Cookie header value.")
        return value

    def validate(self, attrs):
        key = self.instance.key if self.instance else attrs.get("key")
        if key not in REGISTRY:
            raise serializers.ValidationError({"key": "Select a supported tracker."})
        definition = REGISTRY[key]
        current = self.instance
        candidate = TrackerSettings.build(
            definition,
            topic_hosts=attrs.get("topic_hosts", current.topic_hosts if current else []),
            announce_hosts=attrs.get("announce_hosts", current.announce_hosts if current else []),
            auxiliary_hosts=attrs.get("auxiliary_hosts", current.auxiliary_hosts if current else []),
        )
        host = attrs.get("fallback_host", current.fallback_host if current else "").casefold()
        if host and host not in candidate.topic_hosts:
            raise serializers.ValidationError(
                {"fallback_host": f"Select an approved {definition.name} host."}
            )
        if "fallback_host" in attrs:
            attrs["fallback_host"] = host
        for other in trackers():
            if other.key == key:
                continue
            for value in candidate.topic_hosts:
                if value in other.topic_hosts:
                    raise serializers.ValidationError(f"The domain {value} already belongs to {other.name}.")
            for value in candidate.announce_domains:
                if any(
                    approved_announce_host(value, [domain]) or approved_announce_host(domain, [value])
                    for domain in other.announce_domains
                ):
                    raise serializers.ValidationError(f"The domain {value} already belongs to {other.name}.")
        if attrs.pop("clear_cookie", False):
            attrs["cookie"] = ""
            attrs["clear_secret"] = True
        return attrs

    class Meta:
        model = Tracker
        fields = [
            "key",
            "name",
            "indexer_id",
            "fallback_enabled",
            "fallback_host",
            "cookie",
            "clear_cookie",
            "has_cookie",
            "topic_hosts",
            "announce_hosts",
            "auxiliary_hosts",
            "builtin_topic_hosts",
            "builtin_announce_domains",
            "builtin_auxiliary_domains",
            "allowed_topic_hosts",
            "allowed_announce_domains",
            "allowed_auxiliary_domains",
            "topics",
            "url_example",
            "prowlarr_definitions",
            "created_at",
        ]
        read_only_fields = ["created_at"]


class SettingsSerializer(serializers.ModelSerializer):
    check_minutes = serializers.IntegerField(min_value=1, max_value=10080, required=False)
    sync_minutes = serializers.IntegerField(
        min_value=1,
        max_value=1440,
        required=False,
        help_text="Interval of the read-only torrent state refresh from clients.",
    )
    confirmation_checks = serializers.IntegerField(min_value=1, max_value=5, required=False)
    log_retention_days = serializers.IntegerField(min_value=1, max_value=365, required=False)

    def validate_timezone(self, value):
        try:
            ZoneInfo(value)
        except (ValueError, ZoneInfoNotFoundError) as error:
            raise serializers.ValidationError("Use an IANA time zone, for example Europe/Moscow.") from error
        return value

    class Meta:
        model = GlobalConfig
        exclude = ["id"]


class ScheduleSerializer(serializers.ModelSerializer):
    interval = serializers.IntegerField(required=False, allow_null=True, min_value=1, max_value=10080)

    def validate_cron(self, value):
        if value and (len(value.split()) != 5 or not croniter.is_valid(value)):
            raise serializers.ValidationError("Enter a valid five-field cron expression.")
        return value


class BindingSerializer(ScheduleSerializer):
    client_name = serializers.CharField(source="client.name", read_only=True)
    client_health = serializers.CharField(source="client.health", read_only=True)
    active_hash = serializers.CharField(required=False, allow_blank=True, max_length=64)

    def validate_active_hash(self, value):
        if value and not HASH.fullmatch(value.lower()):
            raise serializers.ValidationError("Enter a 40- or 64-character hexadecimal info hash.")
        return value.lower()

    class Meta:
        model = Binding
        fields = [
            "id",
            "client",
            "client_name",
            "client_health",
            "active_hash",
            "enabled",
            "policy",
            "interval",
            "cron",
            "state",
            "state_at",
            "announce",
            "consecutive",
            "next_check",
            "observed_at",
            "snapshot",
        ]
        extra_kwargs = {"state_at": {"help_text": "When the torrent state was last read from the client."}}
        read_only_fields = [
            "id",
            "state",
            "announce",
            "consecutive",
            "next_check",
            "observed_at",
            "state_at",
            "snapshot",
        ]


class TopicSerializer(ScheduleSerializer):
    bindings = BindingSerializer(many=True, read_only=True)
    clients = serializers.ListField(
        child=serializers.UUIDField(), required=False, write_only=True, max_length=100
    )
    url = serializers.URLField(max_length=300)
    tracker = serializers.CharField(source="tracker_id", read_only=True)
    tracker_name = serializers.SerializerMethodField()

    def get_tracker_name(self, obj: Topic) -> str:
        return definition_for(obj.tracker_id).name

    def validate_url(self, value):
        ref = trackers().parse_url(value)
        if not ref:
            raise serializers.ValidationError("Enter a topic URL of an added tracker.")
        if self.instance and (self.instance.tracker_id, self.instance.external_id) != ref:
            raise serializers.ValidationError("An existing topic ID cannot be changed.")
        return REGISTRY[ref.tracker].topic_url(ref.external_id)

    class Meta:
        model = Topic
        fields = [
            "id",
            "tracker",
            "tracker_name",
            "external_id",
            "url",
            "title",
            "enabled",
            "policy",
            "interval",
            "cron",
            "tracker_exists",
            "tracker_hash",
            "tracker_registered_at",
            "tracker_checked_at",
            "bindings",
            "clients",
        ]
        read_only_fields = [
            "external_id",
            "bindings",
            "tracker_exists",
            "tracker_hash",
            "tracker_registered_at",
            "tracker_checked_at",
        ]


class TelegramSerializer(ConfigSerializer):
    token = serializers.CharField(required=False, allow_blank=True, write_only=True, max_length=150)
    has_token = serializers.SerializerMethodField()
    events = serializers.ListField(
        child=serializers.ChoiceField(choices=sorted(NOTIFICATION_CODES)), required=False
    )
    thread_id = serializers.IntegerField(min_value=1, allow_null=True, required=False)
    encrypted_fields = {"token": "token_cipher"}

    def validate_token(self, value):
        if value and not re.fullmatch(r"[0-9]{5,20}:[A-Za-z0-9_-]{20,100}", value):
            raise serializers.ValidationError("Enter a valid Telegram bot token.")
        return value

    def validate_chat_id(self, value):
        if value and not re.fullmatch(r"-?[1-9][0-9]{0,18}", value):
            raise serializers.ValidationError("Enter the numeric Telegram chat ID.")
        return value

    def get_has_token(self, obj) -> bool:
        return bool(obj.token_cipher)

    class Meta:
        model = Telegram
        fields = ["token", "has_token", "enabled", "chat_id", "thread_id", "events"]


class JobSerializer(serializers.ModelSerializer):
    topic_title = serializers.CharField(source="binding.topic.title", default="", read_only=True)
    client_name = serializers.CharField(source="binding.client.name", default="", read_only=True)

    class Meta:
        model = Job
        fields = [
            "id",
            "binding",
            "topic_title",
            "client_name",
            "kind",
            "state",
            "stage",
            "error",
            "previous_hash",
            "target_hash",
            "detail",
            "created_at",
            "updated_at",
            "started_at",
        ]


class EventSerializer(serializers.ModelSerializer):
    class Meta:
        model = Event
        fields = ["id", "created_at", "level", "source", "code", "message", "job", "topic", "client", "actor"]


class InstallSerializer(serializers.Serializer):
    save_path = serializers.CharField(max_length=1000)
    category = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")
    tags = serializers.ListField(child=serializers.CharField(max_length=100), max_length=30, default=list)

    def validate_tags(self, tags):
        if any("," in tag for tag in tags):
            raise serializers.ValidationError("The tag delimiter cannot appear inside a tag.")
        return sorted(set(tags))
