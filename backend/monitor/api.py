import csv
import json
from collections import Counter
from uuid import UUID

from django.contrib.auth import authenticate, login, logout
from django.core.cache import cache
from django.db import IntegrityError, connection, transaction
from django.db.models import Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.http import parse_etags
from django.views.decorators.csrf import csrf_protect, ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST
from drf_spectacular.utils import OpenApiParameter, OpenApiTypes, extend_schema, inline_serializer
from rest_framework import generics, serializers
from rest_framework.decorators import api_view, throttle_classes
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle
from rest_framework.views import exception_handler
from rest_framework.viewsets import ModelViewSet, ReadOnlyModelViewSet

from .adapters import ProwlarrAPI, QBittorrent, resolve_fallback
from .engine import path_key
from .identity import HASH, STOPPED, DomainError
from .models import Binding, Client, Delivery, Event, Job, Prowlarr, Telegram, Topic, Tracker, TrackerIcon
from .serializers import (
    BindingSerializer,
    ClientSerializer,
    EventSerializer,
    InstallSerializer,
    JobSerializer,
    SettingsSerializer,
    TopicSerializer,
    TrackerSerializer,
)
from .services import (
    OPEN,
    client_offline,
    client_online,
    definition_for,
    enqueue,
    event,
    exclusive,
    inventory,
    request_tracker_info,
    safe_snapshot,
    send_after_commit,
    stats,
    trackers,
)
from .trackers import REGISTRY


class Page(PageNumberPagination):
    page_size = 50
    max_page_size = 200
    page_size_query_param = "page_size"


class OperatorThrottle(UserRateThrottle):
    scope = "operator"


def error_response(error, context):
    if isinstance(error, DomainError):
        status = (
            409
            if error.code in {"BUSY", "ACTIVE_JOB", "DUPLICATE", "INVALID_STATE", "TRACKER_IN_USE"}
            else 422
        )
        return Response({"code": error.code, "message": str(error)}, status=status)
    if isinstance(error, IntegrityError):
        return Response(
            {"code": "DUPLICATE", "message": "This record conflicts with an existing assignment."}, status=409
        )
    response = exception_handler(error, context)
    if response is not None:
        details = response.data
        message = (
            str(details.get("detail"))
            if isinstance(details, dict) and "detail" in details
            else "Check the submitted fields."
        )
        response.data = {"code": "HTTP_" + str(response.status_code), "message": message, "details": details}
    return response


def identity(user):
    return {
        "authenticated": user.is_authenticated,
        "username": user.get_username() if user.is_authenticated else "",
        "role": "admin"
        if user.is_staff
        else "operator"
        if user.is_authenticated
        and user.groups.filter(
            name="operator",
        ).exists()
        else "viewer",
    }


def require_role(request, admin=False):
    role = identity(request.user)["role"]
    if role == "viewer" or (admin and role != "admin"):
        raise PermissionDenied(
            "This action requires " + ("administrator" if admin else "operator") + " access."
        )


@require_GET
@ensure_csrf_cookie
def session(request):
    return JsonResponse(identity(request.user))


@require_POST
@csrf_protect
def sign_in(request):
    try:
        body = json.loads(request.body)
        username, password = body["username"], body["password"]
        if (
            not isinstance(username, str)
            or not isinstance(password, str)
            or len(username) > 150
            or len(password) > 2000
        ):
            raise ValueError
    except (TypeError, ValueError, KeyError):
        return JsonResponse({"code": "INVALID_FORM", "message": "Enter a username and password."}, status=400)
    key = "login:" + request.META.get("REMOTE_ADDR", "unknown")
    if cache.add(key, 1, 60):
        count = 1
    else:
        try:
            count = cache.incr(key)
        except ValueError:
            cache.add(key, 1, 60)
            count = 1
    if count > 12:
        return JsonResponse(
            {"code": "RATE_LIMIT", "message": "Try signing in again in one minute."}, status=429
        )
    user = authenticate(request, username=username, password=password)
    if user is None:
        return JsonResponse({"code": "AUTH_ERROR", "message": "Invalid username or password."}, status=401)
    login(request, user)
    return JsonResponse(identity(user))


@require_POST
@csrf_protect
def sign_out(request):
    logout(request)
    return JsonResponse(identity(request.user))


@require_GET
def live(request):
    return JsonResponse({"status": "ok"})


@require_GET
def ready(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
        cache.get("worker-pulse")
        return JsonResponse({"status": "ready"})
    except Exception:
        return JsonResponse({"status": "unavailable"}, status=503)


@extend_schema(responses=OpenApiTypes.OBJECT)
@api_view(["GET"])
def dashboard(request):
    return Response(
        {
            **stats(),
            "worker_seen": cache.get("worker-pulse"),
            "recent": EventSerializer(Event.objects.all()[:10], many=True).data,
        }
    )


class Guarded(ModelViewSet):
    pagination_class = Page
    admin_only = False
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def check_permissions(self, request):
        super().check_permissions(request)
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            require_role(request, self.admin_only)

    def perform_create(self, serializer):
        with exclusive(), transaction.atomic():
            instance = serializer.save()
            event(
                "info",
                "audit",
                f"Created {instance._meta.verbose_name}.",
                actor=self.request.user.get_username(),
            )

    def perform_update(self, serializer):
        with exclusive(), transaction.atomic():
            self.ensure_idle(serializer.instance)
            instance = serializer.save()
            event(
                "info",
                "audit",
                f"Updated {instance._meta.verbose_name}.",
                actor=self.request.user.get_username(),
            )

    def perform_destroy(self, instance):
        with exclusive(), transaction.atomic():
            self.ensure_idle(instance)
            self.verify_delete(instance)
            label = instance._meta.verbose_name
            instance.delete()
            event("info", "audit", f"Unlinked {label}.", actor=self.request.user.get_username())

    def verify_delete(self, instance):
        pass

    def ensure_idle(self, instance):
        jobs = (
            instance.jobs
            if isinstance(instance, Binding)
            else Job.objects.filter(**{"binding__" + instance._meta.model_name: instance})
        )
        if jobs.filter(state__in=OPEN).exists():
            raise DomainError("ACTIVE_JOB", "Resolve the open jobs for this record first.")


class ClientView(Guarded):
    queryset = Client.objects.order_by("name")
    serializer_class = ClientSerializer
    admin_only = True

    def verify_delete(self, instance):
        if instance.bindings.exists():
            raise DomainError("ACTIVE_JOB", "Unlink this client from its topics first.")


class TopicsView(Guarded):
    serializer_class = TopicSerializer
    queryset = Topic.objects.prefetch_related("bindings__client").order_by("title", "external_id")

    def get_queryset(self):
        results = self.queryset.all()
        query = self.request.query_params.get("q", "").strip()[:200]
        if query:
            results = results.filter(
                Q(title__icontains=query)
                | Q(external_id__icontains=query)
                | Q(tracker__key__icontains=query)
                | Q(bindings__active_hash__icontains=query)
            ).distinct()
        status = self.request.query_params.get("status", "")
        if status == "missing":
            results = results.filter(bindings__state="missing").distinct()
        elif status:
            results = results.filter(bindings__announce=status).distinct()
        return results

    def perform_create(self, serializer):
        with exclusive(), transaction.atomic():
            ids = set(serializer.validated_data.pop("clients", []))
            clients = list(Client.objects.filter(pk__in=ids))
            if len(clients) != len(ids):
                raise ValidationError("At least one selected client no longer exists.")
            ref = trackers().parse_url(serializer.validated_data["url"])
            if not ref:
                raise ValidationError({"url": ["Enter a topic URL of an added tracker."]})
            if Topic.objects.filter(tracker_id=ref.tracker, external_id=ref.external_id).exists():
                raise DomainError("DUPLICATE", "This topic is already monitored.")
            topic = serializer.save(tracker_id=ref.tracker, external_id=ref.external_id)
            Binding.objects.bulk_create(Binding(topic=topic, client=client) for client in clients)
            event(
                "info",
                "audit",
                f"Added {REGISTRY[ref.tracker].name} topic #{ref.external_id}.",
                actor=self.request.user.get_username(),
            )

    def perform_update(self, serializer):
        if "clients" in serializer.validated_data:
            raise ValidationError("Edit assignments using the binding endpoints.")
        return super().perform_update(serializer)


class TrackersView(Guarded):
    serializer_class = TrackerSerializer
    queryset = Tracker.objects.order_by("key")
    admin_only = True
    lookup_field = "key"
    lookup_value_regex = "[a-z0-9_]{1,32}"
    host_fields = ("topic_hosts", "announce_hosts", "auxiliary_hosts")

    def perform_create(self, serializer):
        with exclusive(), transaction.atomic():
            instance = serializer.save()
            event(
                "info",
                "audit",
                f"Added tracker {definition_for(instance.key).name}.",
                actor=self.request.user.get_username(),
            )
            send_after_commit("monitor.sync_icons")

    def perform_update(self, serializer):
        with exclusive(), transaction.atomic():
            before = {name: getattr(serializer.instance, name) for name in self.host_fields}
            instance = serializer.save()
            if any(getattr(instance, name) != value for name, value in before.items()):
                Binding.objects.filter(topic__tracker=instance).update(next_check=timezone.now())
            event(
                "info",
                "audit",
                f"Updated tracker {definition_for(instance.key).name}.",
                actor=self.request.user.get_username(),
            )

    def perform_destroy(self, instance):
        with exclusive(), transaction.atomic():
            if instance.topics.exists():
                raise DomainError("TRACKER_IN_USE", "Remove this tracker's topics first.")
            name = definition_for(instance.key).name
            instance.delete()
            event("info", "audit", f"Removed tracker {name}.", actor=self.request.user.get_username())


@extend_schema(responses={(200, "image/*"): OpenApiTypes.BINARY, 304: None, 404: OpenApiTypes.OBJECT})
@api_view(["GET"])
def tracker_icon(request, key):
    """Tracker site favicon cached by the service; the browser never contacts the tracker."""
    icon = get_object_or_404(TrackerIcon.objects.exclude(sha256=""), pk=key)
    etag = f'"{icon.sha256}"'
    sent = {tag.removeprefix("W/") for tag in parse_etags(request.headers.get("If-None-Match", ""))}
    if etag in sent or "*" in sent:
        response = HttpResponse(status=304)
    else:
        response = HttpResponse(bytes(icon.data), content_type=icon.content_type)
    response["ETag"] = etag
    response["Cache-Control"] = "private, max-age=3600"
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'"
    return response


@extend_schema(responses=OpenApiTypes.OBJECT)
@api_view(["GET"])
def tracker_kinds(request):
    configured = set(Tracker.objects.values_list("key", flat=True))
    return Response(
        {
            "items": [
                {
                    "key": item.key,
                    "name": item.name,
                    "canonical_host": item.canonical_host,
                    "url_example": item.url_example,
                    "topic_hosts": list(item.topic_hosts),
                    "announce_domains": list(item.announce_domains),
                    "auxiliary_domains": list(item.auxiliary_domains),
                    "prowlarr_definitions": list(item.prowlarr_definitions),
                    "configured": item.key in configured,
                }
                for item in REGISTRY.values()
            ]
        }
    )


class BindingsView(Guarded):
    http_method_names = ["get", "patch", "delete", "head", "options"]
    serializer_class = BindingSerializer
    queryset = Binding.objects.select_related("client", "topic").order_by("client__name")

    def perform_update(self, serializer):
        binding = serializer.instance
        if serializer.validated_data.get("client", binding.client).pk != binding.client_id:
            raise ValidationError("Create a separate assignment for a different client.")
        with exclusive(), transaction.atomic():
            self.ensure_idle(binding)
            hash_ = serializer.validated_data.get("active_hash", binding.active_hash)
            values = {"next_check": timezone.now()}
            if hash_ != binding.active_hash:
                if binding.jobs.filter(
                    previous_hash=hash_, state__in=["succeeded", "cleanup_pending"]
                ).exists():
                    raise ValidationError("That info hash is a retired version.")
                values.update(
                    {
                        "snapshot": {},
                        "announce": "unknown",
                        "state": "unknown",
                        "consecutive": 0,
                        "observed_at": None,
                    }
                )
            binding = serializer.save(**values)
            event(
                "info",
                "audit",
                "Updated a client assignment.",
                binding=binding,
                actor=self.request.user.get_username(),
            )


@extend_schema(methods=["GET"], responses=BindingSerializer(many=True))
@extend_schema(methods=["POST"], request=BindingSerializer, responses={201: BindingSerializer})
@api_view(["GET", "POST"])
def topic_bindings(request, topic_id):
    topic = get_object_or_404(Topic, pk=topic_id)
    if request.method == "GET":
        return Response(BindingSerializer(topic.bindings.select_related("client"), many=True).data)
    require_role(request)
    serializer = BindingSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    with exclusive(), transaction.atomic():
        binding = serializer.save(topic=topic)
        event(
            "info", "audit", "Assigned a download client.", binding=binding, actor=request.user.get_username()
        )
    return Response(serializer.data, status=201)


@extend_schema(request=InstallSerializer, responses={202: JobSerializer})
@api_view(["POST"])
@throttle_classes([OperatorThrottle])
def binding_action(request, binding_id, action):
    require_role(request)
    binding = get_object_or_404(Binding.objects.select_related("topic", "client"), pk=binding_id)
    kind = {"check": "check", "plan-update": "plan", "install": "install"}.get(action)
    if not kind:
        return Response({"code": "NOT_FOUND", "message": "Unknown binding action."}, status=404)
    extra = {"manual": True} if kind == "check" else {}
    if kind == "install":
        serializer = InstallSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        path_key(serializer.validated_data["save_path"])
        extra["install"] = {**serializer.validated_data, "auto_tmm": False}
    job = enqueue(binding, kind, extra)
    event("info", "audit", f"Requested {kind}.", job=job, actor=request.user.get_username())
    return Response(JobSerializer(job).data, status=202)


@extend_schema(request=None, responses=OpenApiTypes.OBJECT)
@api_view(["POST"])
@throttle_classes([OperatorThrottle])
def check_all(request):
    require_role(request)
    count = 0
    bindings = Binding.objects.filter(enabled=True, client__enabled=True, topic__enabled=True)
    for binding in bindings.iterator():
        try:
            enqueue(binding, "check")
            count += 1
        except DomainError as error:
            if error.code != "ACTIVE_JOB":
                raise
    event(
        "info", "audit", f"Requested checks on {count} client assignments.", actor=request.user.get_username()
    )
    return Response({"queued": count}, status=202)


class JobsView(ReadOnlyModelViewSet):
    serializer_class = JobSerializer
    queryset = Job.objects.select_related("binding__client", "binding__topic")
    pagination_class = Page

    def get_queryset(self):
        query = self.queryset.all()
        if state := self.request.query_params.get("state"):
            query = query.filter(state=state)
        if binding := self.request.query_params.get("binding"):
            try:
                query = query.filter(binding_id=UUID(binding))
            except ValueError as exc:
                raise ValidationError("Invalid binding ID.") from exc
        return query


@extend_schema(
    request=inline_serializer(
        "JobActionRequest",
        {"accept_overwrite": serializers.BooleanField(required=False)},
    ),
    parameters=[
        OpenApiParameter(
            "action",
            OpenApiTypes.STR,
            OpenApiParameter.PATH,
            enum=[
                "approve",
                "reject",
                "cancel",
                "reconcile",
                "rollback",
                "accept-replacement",
                "cleanup",
                "keep-old",
                "retry",
            ],
        )
    ],
    responses={202: JobSerializer},
    description=(
        "Actions by job state: `approve` and `reject` for `awaiting_approval` (`approve` of a plan that "
        "rewrites resized files requires `accept_overwrite: true`, otherwise 422 "
        "`OVERWRITE_CONFIRMATION_REQUIRED`); `cancel` for a queued job that has not started; `reconcile`, "
        "`rollback` and `accept-replacement` for `uncertain`; `cleanup` and `keep-old` for "
        "`cleanup_pending`; `retry` for `failed` and `cancelled`. `accept-replacement` queues a read-only "
        "inspection of both hashes. The client moves to the replacement only if it is complete, not "
        "checking, moving or in error, keeps the planned save path, content path, category, tags and "
        "Automatic Torrent Management setting, and the previous torrent is stopped or absent. Nothing is "
        "started, stopped or removed. Otherwise the job returns to `uncertain` with `detail.error_code` "
        "(`ACCEPT_DENIED`, `TARGET_MISSING`, `TARGET_STATE`, `SETTINGS_MISMATCH`, `PATH_MISMATCH`, "
        "`LAYOUT_CONFLICT`, `TARGET_INCOMPLETE`, `PREVIOUS_ACTIVE`, `TARGET_BOUND`). An action unavailable "
        "in the current state returns 409 `INVALID_STATE`."
    ),
)
@api_view(["POST"])
@throttle_classes([OperatorThrottle])
def job_action(request, job_id, action):
    require_role(request)
    with exclusive(), transaction.atomic():
        job = get_object_or_404(Job.objects.select_for_update(), pk=job_id)
        if not job.binding_id:
            raise DomainError("INVALID_STATE", "The client assignment is no longer monitored.")
        if action in {"approve", "reject"} and job.state == "awaiting_approval":
            if action == "approve":
                accept = isinstance(request.data, dict) and request.data.get("accept_overwrite") is True
                if job.detail.get("overwrites") and not accept:
                    raise DomainError(
                        "OVERWRITE_CONFIRMATION_REQUIRED",
                        "Resized files will be rewritten. Confirm the overwrite to approve.",
                    )
                job.state = "queued"
                job.detail.update({"action": action, "approved": True})
                if job.detail.get("overwrites"):
                    job.detail["overwrite_accepted"] = True
            else:
                job.state = "rejected"
        elif action == "cancel" and job.state == "queued" and job.stage == "":
            job.state = "cancelled"
        elif action in {"reconcile", "rollback", "accept-replacement"} and job.state == "uncertain":
            if action == "accept-replacement" and not (
                job.target_hash and job.target_blob and job.detail.get("snapshot")
            ):
                raise DomainError("INVALID_STATE", "This job has no planned replacement to accept.")
            job.state = "queued"
            job.detail["action"] = action
        elif action == "keep-old" and job.state == "cleanup_pending" and job.detail.get("committed"):
            job.state, job.error = "succeeded", ""
            job.detail["retired_entry"] = "kept"
        elif action == "cleanup" and job.state == "cleanup_pending":
            job.state = "queued"
            job.detail["action"] = "cleanup"
        elif action == "retry" and job.state in {"failed", "cancelled"}:
            if job.kind == "install":
                raise DomainError("INVALID_STATE", "Submit installation details again.")
            original = job
            job = enqueue(original.binding, original.kind)
        else:
            raise DomainError("INVALID_STATE", "This action is unavailable in the current state.")
        job.save()
        event("info", "audit", f"Requested job action {action}.", job=job, actor=request.user.get_username())
    return Response(JobSerializer(job).data, status=202)


class SetupView(generics.RetrieveUpdateAPIView):
    http_method_names = ["get", "patch", "head", "options"]

    def get_object(self):
        if self.request.method != "GET" or self.serializer_class is not SettingsSerializer:
            require_role(self.request, admin=True)
        return self.serializer_class.Meta.model.objects.get_or_create(pk=1)[0]

    def perform_update(self, serializer):
        with exclusive(), transaction.atomic():
            instance = serializer.save()
            if self.serializer_class is SettingsSerializer:
                Binding.objects.update(next_check=timezone.now())
            event(
                "info",
                "audit",
                f"Updated {instance._meta.verbose_name}.",
                actor=self.request.user.get_username(),
            )


@extend_schema(
    request=None,
    responses=OpenApiTypes.OBJECT,
)
@api_view(["POST"])
@throttle_classes([OperatorThrottle])
def test_client(request, client_id):
    require_role(request, admin=True)
    client = get_object_or_404(Client, pk=client_id)
    try:
        with QBittorrent(client) as api:
            client_online(client, api)
            count = len(api.info())
    except DomainError as error:
        client_offline(client, error)
        event("warning", "client", str(error), code=error.code, actor=request.user.get_username())
        raise
    event(
        "success",
        "client",
        f"qBittorrent connection passed for {client.name}.",
        actor=request.user.get_username(),
    )
    return Response({"version": client.version, "api_version": client.api_version, "torrents": count})


class PreviewInput(serializers.Serializer):
    client = serializers.UUIDField()
    offset = serializers.IntegerField(min_value=0, default=0)
    page_size = serializers.IntegerField(min_value=1, max_value=50, default=15)
    include_stopped = serializers.BooleanField(
        default=False,
        help_text="Include stopped and paused torrents. The response field hidden_stopped counts the excluded ones.",
    )
    search = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=200,
        trim_whitespace=True,
        help_text="Case-insensitive substring of the torrent name or info hash.",
    )


class ImportInput(serializers.Serializer):
    client = serializers.UUIDField()
    hashes = serializers.ListField(
        child=serializers.RegexField(HASH),
        allow_empty=False,
        max_length=50,
    )


@extend_schema(request=PreviewInput, responses=OpenApiTypes.OBJECT)
@api_view(["POST"])
@throttle_classes([OperatorThrottle])
def import_preview(request):
    require_role(request)
    values = PreviewInput(data=request.data)
    values.is_valid(raise_exception=True)
    values = values.validated_data
    client = get_object_or_404(Client.objects.filter(enabled=True), pk=values["client"])
    configured = trackers()
    with QBittorrent(client) as api:
        listed = api.info()
        rows = [row for row in listed if values["include_stopped"] or row.get("state") not in STOPPED]
        hidden_stopped = len(listed) - len(rows)
        # Filter before inventory(): each matched row costs one properties request to the client.
        needle = values.get("search", "").casefold()
        if needle:
            rows = [
                row
                for row in rows
                if needle in str(row.get("name", "")).casefold()
                or needle in str(row.get("hash", "")).casefold()
            ]
        offset = values["offset"]
        limit = offset + values["page_size"]
        preview = [
            {**safe_snapshot(row), "refs": sorted(refs)}
            for row, refs in inventory(api, configured, rows[offset:limit])
        ]
        counts = Counter(item["refs"][0] for item in preview if len(item["refs"]) == 1)
        for item in preview:
            refs = item.pop("refs")
            item["ambiguous"] = len(refs) > 1 or any(counts[ref] > 1 for ref in refs)
            item["topics"] = [
                {
                    "tracker": ref.tracker,
                    "tracker_name": REGISTRY[ref.tracker].name,
                    "external_id": ref.external_id,
                }
                for ref in refs
            ]
    return Response(
        {
            "items": preview,
            "total": len(rows),
            "hidden_stopped": hidden_stopped,
            "offset": offset,
            "next": limit if limit < len(rows) else None,
        }
    )


@extend_schema(request=ImportInput, responses=OpenApiTypes.OBJECT)
@api_view(["POST"])
@throttle_classes([OperatorThrottle])
def import_commit(request):
    require_role(request)
    values = ImportInput(data=request.data)
    values.is_valid(raise_exception=True)
    values = values.validated_data
    with exclusive():
        client = get_object_or_404(Client.objects.filter(enabled=True), pk=values["client"])
        configured = trackers()
        selected = set(values["hashes"])
        with QBittorrent(client) as api:
            matches = list(
                inventory(api, configured, [row for row in api.info() if row.get("hash") in selected])
            )
        if len(matches) != len(selected) or any(len(refs) != 1 for _, refs in matches):
            raise ValidationError(
                "Every selected torrent must have one identifiable topic of an added tracker."
            )
        refs = [next(iter(item)) for _, item in matches]
        if len(set(refs)) != len(refs):
            raise ValidationError("Select only one torrent per topic on this client.")
        created = 0
        unchecked = []
        with transaction.atomic():
            for (row, _), ref in zip(matches, refs, strict=True):
                topic, _ = Topic.objects.get_or_create(
                    tracker_id=ref.tracker,
                    external_id=ref.external_id,
                    defaults={
                        "title": safe_snapshot(row)["name"],
                        "url": REGISTRY[ref.tracker].topic_url(ref.external_id),
                    },
                )
                binding, added = Binding.objects.get_or_create(
                    topic=topic,
                    client=client,
                    defaults={
                        "active_hash": row["hash"],
                        "snapshot": safe_snapshot(row),
                        "state": row["state"],
                    },
                )
                if not added and binding.active_hash != row["hash"]:
                    raise ValidationError(
                        "This topic is already assigned. Edit the existing assignment explicitly."
                    )
                created += int(added)
                if topic.tracker_checked_at is None:
                    unchecked.append(topic.pk)
            request_tracker_info(unchecked)
            event(
                "info", "audit", f"Imported {created} client assignments.", actor=request.user.get_username()
            )
    return Response({"imported": created})


@extend_schema(responses=OpenApiTypes.OBJECT)
@api_view(["GET"])
@throttle_classes([OperatorThrottle])
def indexers(request):
    require_role(request, admin=True)
    config = get_object_or_404(Prowlarr, pk=1)
    return Response({"items": ProwlarrAPI(config).indexers()})


@extend_schema(request=None, responses=OpenApiTypes.OBJECT)
@api_view(["POST"])
@throttle_classes([OperatorThrottle])
def test_prowlarr(request):
    require_role(request, admin=True)
    connection = get_object_or_404(Prowlarr, pk=1)
    items = ProwlarrAPI(connection).indexers()
    event("success", "prowlarr", "Prowlarr connection passed.", actor=request.user.get_username())
    return Response({"items": items})


class TrackerTest(serializers.Serializer):
    topic = serializers.UUIDField()


@extend_schema(request=TrackerTest, responses=OpenApiTypes.OBJECT)
@api_view(["POST"])
@throttle_classes([OperatorThrottle])
def test_tracker(request, key):
    require_role(request, admin=True)
    values = TrackerTest(data=request.data)
    values.is_valid(raise_exception=True)
    get_object_or_404(Tracker, pk=key)
    topic = get_object_or_404(Topic, pk=values.validated_data["topic"])
    if topic.tracker_id != key:
        raise ValidationError({"topic": ["Select a topic of this tracker."]})
    configured = trackers()
    candidate = resolve_fallback(configured.get(key), configured, topic, "")
    return Response({"hash": candidate.metadata.hash, "files": len(candidate.metadata.files)})


@extend_schema(request=None, responses=OpenApiTypes.OBJECT)
@api_view(["POST"])
@throttle_classes([OperatorThrottle])
def test_telegram(request):
    require_role(request, admin=True)
    channel = get_object_or_404(Telegram, pk=1, enabled=True)
    if not channel.token_cipher or not channel.chat_id:
        raise ValidationError("Save the bot token and chat ID first.")
    test = Delivery.objects.create(
        text="TorrentWatcher test notification.", key="test:" + str(timezone.now())
    )
    return Response({"id": test.id, "state": test.state}, status=202)


def filtered_events(request):
    entries = Event.objects.all()
    if query := request.query_params.get("q", "").strip()[:200]:
        terms = (
            Q(message__icontains=query)
            | Q(source__icontains=query)
            | Q(topic__icontains=query)
            | Q(client__icontains=query)
            | Q(code__icontains=query)
        )
        try:
            terms |= Q(job_id=UUID(query))
        except ValueError:
            pass
        entries = entries.filter(terms)
    for name in ["level", "source"]:
        if value := request.query_params.get(name):
            entries = entries.filter(**{name: value[:40]})
    if request.query_params.get("audit") == "1":
        entries = entries.exclude(actor="")
    return entries


class EventList(generics.ListAPIView):
    serializer_class = EventSerializer
    pagination_class = Page

    def get_queryset(self):
        return filtered_events(self.request)


@extend_schema(responses=OpenApiTypes.BINARY)
@api_view(["GET"])
def export_logs(request):
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="torrentwatcher-logs.csv"'
    writer = csv.writer(response)
    writer.writerow(["time", "level", "source", "message", "topic", "client", "job"])

    def spreadsheet_safe(value):
        return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value

    for entry in filtered_events(request)[:5000]:
        writer.writerow(
            map(
                spreadsheet_safe,
                [
                    entry.created_at.isoformat(),
                    entry.level,
                    entry.source,
                    entry.message,
                    entry.topic,
                    entry.client,
                    str(entry.job_id or ""),
                ],
            )
        )
    return response
