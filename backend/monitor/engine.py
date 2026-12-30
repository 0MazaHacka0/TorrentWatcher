from datetime import timedelta
from pathlib import PurePosixPath, PureWindowsPath
from time import monotonic, sleep
from uuid import uuid4

from django.db import connection, transaction
from django.utils import timezone

from .adapters import ProwlarrAPI, QBittorrent, resolve_fallback
from .diagnostics import debug_event
from .identity import CHECKING, STOPPED, WRITING, DomainError, classify_trackers
from .metadata import normalized_path, parse_torrent, verify_announces
from .models import Binding, Client, Job, Policy, Prowlarr
from .security import decrypt, encrypt
from .services import (
    TRACKER_ERRORS,
    advance,
    client_offline,
    client_online,
    config,
    event,
    exclusive,
    locate,
    observe,
    policy,
    request_tracker_info,
    safe_snapshot,
    trackers,
)

MUTATIONS = ("stop_old", "add_new", "recheck", "start_new", "retire", "rollback")
READY_STATES = {"uploading", "stalledUP", "queuedUP", "forcedUP", "downloading", "stalledDL", "queuedDL"}
ACCEPT_STATES = READY_STATES | STOPPED
WAIT_SECONDS = 25
RECHECK_SECONDS = 600


def overwrite_consent(detail):
    """Explicit consent to rewrite existing data for this plan (approval checkbox or auto_layout_changes)."""
    return bool(detail.get("overwrite_accepted") or detail.get("layout_auto"))


def summary(torrent):
    return torrent["state"] if torrent else "absent"


def guard(condition, code, message):
    if not condition:
        debug_event("update.guard_failed", code=code, message=message)
        raise DomainError(code, message)


def path_key(value):
    windows = "\\" in value or (len(value) > 1 and value[1] == ":")
    path = PureWindowsPath(value) if windows else PurePosixPath(value)
    guard(
        path.is_absolute() and ".." not in path.parts and bool(value.strip()),
        "PATH_UNKNOWN",
        "The client must report an absolute download path.",
    )
    normalized = path.as_posix().rstrip("/") or "/"
    return normalized_path(normalized) if windows else normalized


def overlaps(left, right):
    left, right = normalized_path(left.rstrip("/")), normalized_path(right.rstrip("/"))
    return left == right or left.startswith(right + "/") or right.startswith(left + "/")


def files_map(rows, require_full=False):
    guard(bool(rows), "FILES_UNKNOWN", "qBittorrent did not return an inspectable file list.")
    result = {}
    seen = set()
    for item in rows:
        name, size = item.get("name"), item.get("size")
        guard(
            isinstance(name, str) and type(size) is int and size >= 0,
            "FILES_UNKNOWN",
            "The client returned invalid file metadata.",
        )
        path = name.replace("\\", "/")
        key = normalized_path(path)
        guard(key not in seen, "LAYOUT_CONFLICT", "The current file paths collide.")
        seen.add(key)
        priority = item.get("priority")
        progress = item.get("progress")
        if require_full:
            guard(
                priority == 1 and isinstance(progress, (int, float)) and progress >= 1,
                "EXISTING_INCOMPLETE",
                "All original files must be complete and use normal priority.",
            )
        result[path] = {"size": size, "priority": priority, "progress": progress}
    return result


def layout_diff(previous, metadata):
    source = {name: item["size"] for name, item in previous.items()}
    target = metadata.files
    return {
        "added": sorted(target.keys() - source.keys()),
        "removed": sorted(source.keys() - target.keys()),
        "changed": sorted(name for name in source.keys() & target.keys() if source[name] != target[name]),
        "estimated_reuse": sum(size for name, size in source.items() if target.get(name) == size),
        "total_size": sum(target.values()),
        "file_count": len(target),
    }


def source_candidate(job, configured, query, current):
    topic = job.binding.topic
    tracker = configured.get(topic.tracker_id)
    prow = Prowlarr.objects.filter(pk=1, enabled=True).first()
    try:
        if not prow:
            raise DomainError("SOURCE_NOT_CONFIGURED", "Enable and configure Prowlarr first.")
        return ProwlarrAPI(prow).resolve(topic, query, current, tracker, configured)
    except DomainError as error:
        if not tracker.fallback_enabled or error.code not in {
            "SOURCE_UNRESOLVED",
            "NETWORK_ERROR",
            "RATE_LIMIT",
            "HTTP_ERROR",
        }:
            raise
        event("warning", "prowlarr", str(error), code=error.code, job=job)
        return resolve_fallback(tracker, configured, topic, current)


def confirm_writers(job, api, snapshot, metadata):
    target = path_key(snapshot["save_path"].rstrip("/\\") + "/" + metadata.name)
    excluded = {job.previous_hash, job.target_hash}
    retired = set(
        job.binding.jobs.filter(state="succeeded")
        .exclude(previous_hash="")
        .values_list("previous_hash", flat=True)
    )

    settings = config()
    configured = trackers()
    topic = job.binding.topic

    def same_topic_stopped(client_api, row):
        # Optional: a stopped torrent of the same tracker topic does not write to the path.
        # Identity comes from the exact topic ID in its comment, never from the name.
        refs: set = set()
        allowed = settings.ignore_stopped_topic_overlap and row.get("state") in STOPPED
        if allowed:
            comment = row.get("comment")
            if not isinstance(comment, str) or not comment:
                comment = client_api.properties(row["hash"]).get("comment", "")
            refs = configured.refs(comment)
            allowed = refs == {(topic.tracker_id, topic.external_id)}
        debug_event(
            "update.path_overlap_ignored" if allowed else "update.path_overlap",
            info_hash=row.get("hash"),
            state=row.get("state"),
            comment_topics=sorted(f"{ref.tracker}:{ref.external_id}" for ref in refs),
            option_enabled=settings.ignore_stopped_topic_overlap,
        )
        return allowed

    def files_outside(client_api, row, content):
        # A torrent without a root folder reports its save path as content path, which contains
        # every other torrent in that directory. Its real file list decides whether it reaches
        # into the target folder. Unknown or unreadable file lists keep the conflict.
        if not target.startswith(content.rstrip("/") + "/") or not row.get("save_path"):
            return False
        base = path_key(row["save_path"])
        try:
            names = [item.get("name") for item in client_api.files(row["hash"])]
        except DomainError:
            return False
        if not names or not all(
            isinstance(name, str) and name and ".." not in name.replace("\\", "/").split("/")
            for name in names
        ):
            return False
        clear = not any(overlaps(target, base + "/" + name.replace("\\", "/")) for name in names)
        debug_event(
            "update.path_overlap_parent",
            info_hash=row.get("hash"),
            state=row.get("state"),
            files=len(names),
            conflict=not clear,
        )
        return clear

    def verify_client_rows(client_api, rows, local):
        for row in rows:
            if local and (
                row.get("hash") in excluded or (row.get("hash") in retired and row.get("state") in STOPPED)
            ):
                continue
            content = row.get("content_path")
            if content:
                guard(
                    not overlaps(target, path_key(content))
                    or files_outside(client_api, row, path_key(content))
                    or same_topic_stopped(client_api, row),
                    "PATH_IN_USE",
                    "Another torrent uses an overlapping content path.",
                )
            elif row.get("state") in WRITING and row.get("save_path"):
                guard(
                    not overlaps(target, path_key(row["save_path"])),
                    "PATH_IN_USE",
                    "Another writer has an overlapping save path.",
                )

    verify_client_rows(api, api.info(), True)
    if group := job.binding.client.storage_group:
        for client in Client.objects.filter(storage_group=group).exclude(pk=job.binding.client_id):
            try:
                with QBittorrent(client) as other:
                    verify_client_rows(other, other.info(), False)
            except DomainError as error:
                if error.code == "PATH_IN_USE":
                    raise
                raise DomainError(
                    "SHARED_STORAGE", "Could not verify paths on another client in this storage group."
                ) from error


def safe_preferences(api, snapshot):
    guard(api.api >= (2, 7), "UNSUPPORTED_CLIENT", "Replacement requires Web API 2.7 or newer.")
    # AutoTMM is allowed: the replacement inherits it and apply() verifies where qBittorrent put it.
    guard(
        not snapshot.get("download_path"),
        "INCOMPLETE_PATH",
        "An explicit incomplete download path is active.",
    )
    prefs = api.prefs()
    guard(
        not prefs.get("temp_path_enabled") and not prefs.get("incomplete_files_ext"),
        "INCOMPLETE_PATH",
        "Disable the separate incomplete path and incomplete filename extension for this workflow.",
    )
    for flag in ("max_ratio_enabled", "max_seeding_time_enabled", "max_inactive_seeding_time_enabled"):
        guard(
            not prefs.get(flag) or prefs.get("max_ratio_act") in (0,),
            "SHARE_LIMIT",
            "The client has a share limit policy that could remove or change torrent state.",
        )


def expected(job, api, hash_):
    row = api.torrent(hash_)
    return safe_snapshot(row) if row else None


def poll(read, condition, seconds, code, message):
    deadline = monotonic() + seconds
    last = object()
    while True:
        item = read()
        observed = (item.get("state"), item.get("progress")) if isinstance(item, dict) else None
        if observed != last:
            # Log qBittorrent state transitions only, not every 0.5 s sample.
            last = observed
            debug_event(
                "qbittorrent.poll",
                waiting_for=code,
                info_hash=item.get("hash") if isinstance(item, dict) else None,
                state=observed[0] if observed else "missing",
                progress=observed[1] if observed else None,
            )
        if condition(item):
            return item
        if monotonic() >= deadline:
            debug_event("qbittorrent.poll_timeout", waiting_for=code, seconds=seconds)
            raise DomainError(code, message)
        sleep(0.5)


def verify_content_path(actual, save_path, root, files):
    base = save_path.rstrip("/\\") + "/"
    locations = {path_key(base + root)}
    if len(files) == 1:
        # qBittorrent may report the file itself for a single-file torrent in a directory.
        locations.add(path_key(base + next(iter(files))))
    guard(path_key(actual) in locations, "LAYOUT_CONFLICT", "qBittorrent reported a different content path.")


def verify_settings(actual, wanted, metadata, save_path=None):
    """Compare a client row with the planned settings; save_path overrides the planned path."""
    save_path = save_path or wanted["save_path"]
    for field in ("category", "tags"):
        guard(actual[field] == wanted[field], "SETTINGS_MISMATCH", f"qBittorrent did not preserve {field}.")
    guard(
        actual.get("auto_tmm") is bool(wanted.get("auto_tmm")) and not actual.get("download_path"),
        "SETTINGS_MISMATCH",
        "qBittorrent selected an unexpected management policy or incomplete download path.",
    )
    guard(
        path_key(actual["save_path"]) == path_key(save_path),
        "PATH_MISMATCH",
        "qBittorrent reported a different save path.",
    )
    verify_content_path(actual["content_path"], save_path, metadata.name, metadata.files)


def stage(job, value):
    if job.owner is not None:
        guard(connection.connection is job.worker_connection, "LOST_LEASE", "The database session was lost.")
        count = Job.objects.filter(
            pk=job.pk, owner=job.owner, state="running", lease_expires__gt=timezone.now()
        ).update(
            stage=value,
            updated_at=timezone.now(),
        )
        guard(count == 1, "LOST_LEASE", "The worker no longer owns this update.")
    job.stage = value
    event("info", "update", f"Stage: {value}.", job=job)


def finish(job, state, code="", message=""):
    job.state, job.error, job.owner, job.lease_expires = state, code, None, None
    job.detail.pop("action", None)
    job.save()
    if message:
        event(
            "success"
            if state == "succeeded"
            else "warning"
            if state in {"awaiting_approval", "uncertain", "cleanup_pending"}
            else "info"
            if state in {"no_change", "cancelled"}
            else "error",
            "update",
            message,
            job=job,
            code=code or ("UPDATED" if state == "succeeded" else ""),
        )
    if state == "cleanup_pending" and job.detail.get("committed"):
        # The replacement is already active; report it even though retiring the old entry is pending.
        event(
            "success",
            "update",
            "The replacement was verified and assigned to its original client.",
            job=job,
            code="UPDATED",
        )


def prepare(job, api, settings, configured, old, *, install=False, approval=True):
    stage(job, "resolving")
    base = safe_snapshot(old) if old else job.detail["install"]
    old_hash = old["hash"] if old else ""
    query = job.binding.topic.title or (old.get("name") if old else "")
    guard(bool(query), "SEARCH_TITLE_REQUIRED", "Set a search title for this topic.")
    candidate = source_candidate(job, configured, query, old_hash)
    stage(job, "validating")
    job.previous_hash, job.target_hash = old_hash, candidate.metadata.hash
    prior = (
        job.binding.jobs.exclude(pk=job.pk)
        .filter(
            previous_hash=old_hash, target_hash=job.target_hash, state__in=["rejected", "failed", "succeeded"]
        )
        # Layout changes used to fail preflight outright; such plans now go to manual review.
        .exclude(state="failed", stage="validating", detail__error_code="LAYOUT_CONFLICT")
        .exists()
    )
    if job.kind == "check" and prior:
        return finish(job, "no_change", "KNOWN_PLAN", "This replacement already has a recorded outcome.")
    safe_preferences(api, base)
    guard(
        not expected(job, api, job.target_hash),
        "TARGET_EXISTS",
        "The replacement hash already exists on the client.",
    )
    old_files = files_map(api.files(old_hash), require_full=True) if old else {}
    diff = layout_diff(old_files, candidate.metadata)
    # Removed or renamed files stay on disk untouched; resized files are rewritten in place by
    # qBittorrent. Such a plan needs manual approval unless the operator enabled
    # auto_layout_changes for the automatic policy (a documented deviation from the spec).
    layout_change = bool(old and (diff["removed"] or diff["changed"]))
    if old:
        verify_content_path(base["content_path"], base["save_path"], candidate.metadata.name, old_files)
    confirm_writers(job, api, base, candidate.metadata)
    job.detail.update(
        {
            "snapshot": base,
            "old_files": old_files,
            "diff": diff,
            "source": candidate.source,
            "expires_at": (timezone.now() + timedelta(minutes=30)).isoformat(),
            # Resized files invalidate the previous torrent's data, so its stopped entry is kept.
            "remove_old": settings.remove_old
            and not install
            and base.get("state") not in STOPPED
            and not diff["changed"],
            "was_stopped": not install and base.get("state") in STOPPED,
            "layout_change": layout_change,
            "overwrites": diff["changed"] if old else [],
            "auto_tmm": bool(base.get("auto_tmm")),
        }
    )
    job.target_blob = encrypt(candidate.payload)
    job.save()
    if job.detail["auto_tmm"]:
        event(
            "warning",
            "update",
            "Automatic Torrent Management is enabled for this torrent. The replacement is added with the "
            "same category and AutoTMM, so qBittorrent chooses its save path. If it differs from "
            f"{base['save_path']}, the replacement stays stopped and the update stops for review.",
            job=job,
            code="AUTO_TMM",
        )
    if layout_change and (approval or not settings.auto_layout_changes):
        return finish(
            job,
            "awaiting_approval",
            "APPROVAL",
            "The source removed, renamed or resized existing files. Review the file changes and approve.",
        )
    if layout_change:
        job.detail["layout_auto"] = True
        job.save(update_fields=["detail", "updated_at"])
        event(
            "warning",
            "update",
            f"Applying a file layout change automatically: {len(diff['removed'])} removed or renamed, "
            f"{len(diff['changed'])} resized and rewritten in place.",
            job=job,
        )
    if approval:
        return finish(
            job, "awaiting_approval", "APPROVAL", "An exact replacement passed preflight and awaits approval."
        )
    return apply(job, api, settings, configured, old)


def settings_key(item):
    return {
        name: item.get(name)
        for name in (
            "save_path",
            "content_path",
            "category",
            "tags",
            "auto_tmm",
            "download_path",
            "up_limit",
            "dl_limit",
            "ratio_limit",
            "seeding_time_limit",
            "inactive_seeding_time_limit",
        )
    }


def apply(job, api, settings, configured, old):
    from django.utils.dateparse import parse_datetime

    snapshot = job.detail["snapshot"]
    previous, target = job.previous_hash, job.target_hash
    payload = decrypt(job.target_blob)
    metadata = parse_torrent(payload)
    tracker = configured.get(job.binding.topic.tracker_id)
    verify_announces(metadata, tracker)
    guard(
        metadata.hash == target and not expected(job, api, target),
        "TARGET_EXISTS",
        "The planned hash is already present or the saved metadata changed.",
    )
    guard(
        parse_datetime(job.detail["expires_at"]) > timezone.now(), "PLAN_EXPIRED", "Create a new update plan."
    )
    guard(
        job.binding.enabled and job.binding.topic.enabled and job.binding.client.enabled,
        "DISABLED",
        "The assignment, topic or client is disabled.",
    )
    guard(
        policy(job.binding, settings) != Policy.DISABLED,
        "DISABLED",
        "Updates are disabled for this assignment.",
    )
    guard(
        not job.detail.get("layout_change") or job.detail.get("approved") or job.detail.get("layout_auto"),
        "APPROVAL_REQUIRED",
        "A file layout change requires manual approval.",
    )
    guard(
        not job.detail.get("overwrites") or overwrite_consent(job.detail),
        "OVERWRITE_NOT_ACCEPTED",
        "Resized files would be rewritten. Approve with explicit overwrite acknowledgement.",
    )
    safe_preferences(api, snapshot)
    if previous:
        guard(
            old and old["hash"] == previous and settings_key(safe_snapshot(old)) == settings_key(snapshot),
            "STALE_PLAN",
            "The previous torrent or its settings changed. Create a new plan.",
        )
        guard(
            (old["state"] in STOPPED) == job.detail["was_stopped"],
            "STALE_PLAN",
            "The previous torrent pause state changed. Create a new plan.",
        )
        guard(
            files_map(api.files(previous), require_full=True) == job.detail["old_files"],
            "STALE_PLAN",
            "The previous file layout or progress changed.",
        )
        if job.kind == "check" and not job.detail.get("approved"):
            guard(
                classify_trackers(
                    api.trackers(previous), tracker.announce_domains, tracker.definition.unregistered_messages
                )
                == "not_registered",
                "TRACKER_CHANGED",
                "The tracker no longer reports Not Registered.",
            )
    else:
        guard(
            old is None and not job.binding.active_hash,
            "STALE_PLAN",
            "A torrent is now assigned to this client.",
        )
    confirm_writers(job, api, snapshot, metadata)
    if previous and job.detail["remove_old"]:
        try:
            blob = api.export(previous)
            if blob and parse_torrent(blob).hash == previous:
                job.old_blob = encrypt(blob)
        except DomainError:
            pass
        if not job.old_blob:
            job.detail["remove_old"] = False
            event(
                "warning",
                "update",
                "The old metadata could not be verified. Its paused entry will be kept.",
                job=job,
            )
        job.save(update_fields=["old_blob", "detail", "updated_at"])
    if previous and not job.detail["was_stopped"]:
        stage(job, "stop_old")
        api.mutate("stop", previous)
        poll(
            lambda: expected(job, api, previous),
            lambda row: row and row["state"] in STOPPED,
            WAIT_SECONDS,
            "STOP_UNCONFIRMED",
            "Could not confirm the previous torrent was stopped.",
        )
    stage(job, "add_new")
    api.add_stopped(payload, snapshot)
    new = poll(
        lambda: expected(job, api, target),
        lambda row: row and row["state"] in STOPPED,
        WAIT_SECONDS,
        "ADD_UNCONFIRMED",
        "The expected stopped replacement was not observed.",
    )
    if snapshot.get("auto_tmm") and path_key(new["save_path"]) != path_key(snapshot["save_path"]):
        # The category placed the replacement elsewhere. It was added stopped and is neither
        # rechecked nor started, so nothing is written there; the operator decides what to do.
        verify_settings(new, snapshot, metadata, save_path=new["save_path"])
        job.detail.update({"auto_tmm_path": new["save_path"], "error_code": "AUTO_TMM_PATH"})
        job.save(update_fields=["detail", "updated_at"])
        return finish(
            job,
            "uncertain",
            "UNCERTAIN",
            f"AutoTMM placed the replacement in {new['save_path']} instead of {snapshot['save_path']}. "
            "The replacement and the previous torrent are kept stopped. Roll back to remove the staged "
            "entry, or move it in qBittorrent, complete it and accept the replacement.",
        )
    verify_settings(new, snapshot, metadata)
    before = files_map(api.files(target))
    guard(
        {name: value["size"] for name, value in before.items()} == metadata.files,
        "LAYOUT_CONFLICT",
        "The replacement client paths differ from the verified metadata.",
    )
    stage(job, "recheck")
    api.mutate("recheck", target)
    checking_seen = False

    def checked(row):
        nonlocal checking_seen
        if not row:
            raise DomainError("TARGET_MISSING", "The replacement disappeared during verification.")
        if row["state"] in CHECKING:
            checking_seen = True
            return False
        guard(
            row["state"] in STOPPED,
            "RECHECK_STATE",
            "The replacement did not remain stopped during verification.",
        )
        return checking_seen or row["progress"] != new["progress"]

    new = poll(
        lambda: expected(job, api, target),
        checked,
        RECHECK_SECONDS,
        "RECHECK_UNCONFIRMED",
        "Unable to prove that the replacement completed a file recheck.",
    )
    verify_settings(new, snapshot, metadata)
    after = files_map(api.files(target))
    guard(
        {name: value["size"] for name, value in after.items()} == metadata.files,
        "LAYOUT_CONFLICT",
        "The replacement file list changed during verification.",
    )
    # Only files kept with the same path and size are expected to be reused verbatim.
    reused = {
        name: value
        for name, value in job.detail["old_files"].items()
        if metadata.files.get(name) == value["size"]
    }
    mismatch = sorted(name for name in reused if after[name]["progress"] != 1)
    # Overwrite consent lets files that kept their path and size fail the recheck: their content
    # changed or they share pieces with resized or added files. qBittorrent rewrites only pieces
    # that fail their hash. Normal priority and a numeric progress are still required.
    guard(
        all(
            after[name]["priority"] == 1 and isinstance(after[name]["progress"], (int, float))
            for name in reused
        )
        and (not mismatch or overwrite_consent(job.detail)),
        "REUSE_FAILED",
        "At least one original file did not pass the replacement's hash check.",
    )
    job.detail["verified"] = True
    job.detail["verified_reuse"] = sum(reused[name]["size"] for name in reused if name not in mismatch)
    if mismatch:
        job.detail["reuse_mismatch"] = [
            {"name": name, "size": reused[name]["size"], "progress": after[name]["progress"]}
            for name in mismatch
        ]
        job.detail["reuse_mismatch_bytes"] = sum(reused[name]["size"] for name in mismatch)
        # The previous version no longer verifies rewritten data: keep its stopped entry.
        job.detail["remove_old"] = False
    job.save(update_fields=["detail", "updated_at"])
    if mismatch:
        event(
            "warning",
            "update",
            f"The recheck did not confirm {len(mismatch)} files that kept their path and size "
            f"({job.detail['reuse_mismatch_bytes']} bytes). Overwrite was accepted for this update: "
            "qBittorrent downloads the differing pieces and the previous entry is kept stopped.",
            job=job,
            code="REUSE_MISMATCH",
        )
    # A stopped predecessor stays stopped unless the operator explicitly allows the start.
    if not job.detail["was_stopped"] or settings.start_after_verify:
        if previous:
            prior = expected(job, api, previous)
            guard(
                prior and prior["state"] in STOPPED,
                "STOP_UNCONFIRMED",
                "The previous torrent is no longer stopped.",
            )
        stage(job, "start_new")
        api.mutate("start", target)
        new = poll(
            lambda: expected(job, api, target),
            lambda row: row and row["state"] in READY_STATES,
            WAIT_SECONDS,
            "START_UNCONFIRMED",
            "Could not confirm the replacement started or queued.",
        )
        verify_settings(new, snapshot, metadata)
    commit_binding(job, new)
    if job.detail["remove_old"] and job.old_blob:
        try:
            retire(job, api)
        except DomainError:
            return finish(
                job,
                "cleanup_pending",
                "CLEANUP_PENDING",
                "The replacement is active. Removal of the previous entry needs review.",
            )
    if job.detail.get("reuse_mismatch"):
        message = (
            f"The replacement was assigned to its original client. {len(job.detail['reuse_mismatch'])} "
            "files that kept their path and size failed the recheck and are downloaded again "
            "(overwrite accepted)."
        )
    else:
        message = "The replacement was verified and assigned to its original client."
    return finish(job, "succeeded", "", message)


@transaction.atomic
def commit_binding(job, state):
    binding = Binding.objects.select_for_update().get(pk=job.binding_id)
    binding.active_hash, binding.snapshot, binding.state = job.target_hash, state, state["state"]
    binding.announce, binding.consecutive, binding.state_at = "unknown", 0, timezone.now()
    binding.save(update_fields=["active_hash", "snapshot", "state", "state_at", "announce", "consecutive"])
    job.detail["committed"] = True
    job.save(update_fields=["detail", "updated_at"])


def retire(job, api):
    guard(
        job.detail.get("committed")
        and job.detail.get("verified")
        and job.detail.get("remove_old")
        and job.old_blob
        and job.previous_hash
        and job.previous_hash != job.target_hash,
        "RETIRE_DENIED",
        "Only an exported, retired version can be removed.",
    )
    current = expected(job, api, job.target_hash)
    guard(
        current and current["state"] in READY_STATES,
        "RETIRE_DENIED",
        "The replacement is not running or queued.",
    )
    verify_settings(current, job.detail["snapshot"], parse_torrent(decrypt(job.target_blob)))
    old = expected(job, api, job.previous_hash)
    if old:
        guard(
            old["state"] in STOPPED and settings_key(old) == settings_key(job.detail["snapshot"]),
            "RETIRE_DENIED",
            "The old torrent is not stopped or its settings changed.",
        )
        stage(job, "retire")
        api.mutate("delete", job.previous_hash)
        poll(
            lambda: expected(job, api, job.previous_hash),
            lambda row: row is None,
            WAIT_SECONDS,
            "RETIRE_UNCONFIRMED",
            "The client did not confirm removal of the retired entry.",
        )
    job.detail["retired_entry"] = "removed"
    job.save(update_fields=["detail", "updated_at"])
    event("success", "update", "Removed the previous torrent entry and retained its files.", job=job)


def reconcile(job, api):
    old = expected(job, api, job.previous_hash) if job.previous_hash else None
    new = expected(job, api, job.target_hash) if job.target_hash else None
    job.detail["reconciliation"] = {
        "old": summary(old),
        "new": summary(new),
        "at": timezone.now().isoformat(),
    }
    job.save(update_fields=["detail", "updated_at"])
    if new and job.detail.get("verified"):
        metadata = parse_torrent(decrypt(job.target_blob))
        verify_settings(new, job.detail["snapshot"], metadata)
        if (job.detail["was_stopped"] and new["state"] in STOPPED) or (
            not job.detail["was_stopped"] and new["state"] in READY_STATES
        ):
            commit_binding(job, new)
            if job.detail["remove_old"] and old:
                return finish(
                    job, "cleanup_pending", "CLEANUP_PENDING", "The previous entry is still present."
                )
            if job.detail["remove_old"]:
                job.detail["retired_entry"] = "removed"
            return finish(job, "succeeded", "", "Reconciled the verified replacement.")
    return finish(
        job, "uncertain", "UNCERTAIN", "Both hashes were inspected. Further actions require operator review."
    )


def accept_replacement(job, api):
    """Adopt a replacement the operator completed in qBittorrent. Never mutates the client."""
    guard(
        job.target_hash
        and job.target_blob
        and job.detail.get("snapshot")
        and not job.detail.get("committed"),
        "ACCEPT_DENIED",
        "This job has no planned replacement to accept.",
    )
    old = expected(job, api, job.previous_hash) if job.previous_hash else None
    new = expected(job, api, job.target_hash)
    job.detail["reconciliation"] = {
        "old": summary(old),
        "new": summary(new),
        "at": timezone.now().isoformat(),
    }
    job.save(update_fields=["detail", "updated_at"])
    guard(new is not None, "TARGET_MISSING", "The replacement is not present in qBittorrent.")
    metadata = parse_torrent(decrypt(job.target_blob))
    guard(
        metadata.hash == job.target_hash,
        "ACCEPT_DENIED",
        "The saved metadata does not match the planned hash.",
    )
    guard(
        new["state"] in ACCEPT_STATES,
        "TARGET_STATE",
        "The replacement is checking, moving, missing files or reports an error in qBittorrent.",
    )
    verify_settings(new, job.detail["snapshot"], metadata)
    files = files_map(api.files(job.target_hash))
    guard(
        {name: value["size"] for name, value in files.items()} == metadata.files,
        "LAYOUT_CONFLICT",
        "The replacement file list differs from the verified metadata.",
    )
    guard(
        isinstance(new["progress"], (int, float))
        and new["progress"] >= 1
        and all(
            isinstance(value["progress"], (int, float)) and value["progress"] >= 1 for value in files.values()
        ),
        "TARGET_INCOMPLETE",
        "The replacement is not completely downloaded and verified in qBittorrent.",
    )
    guard(
        old is None or old["state"] in STOPPED,
        "PREVIOUS_ACTIVE",
        "Stop the previous torrent in qBittorrent first; both entries use the same files.",
    )
    guard(
        not Binding.objects.filter(client_id=job.binding.client_id, active_hash=job.target_hash)
        .exclude(pk=job.binding_id)
        .exists(),
        "TARGET_BOUND",
        "Another assignment already uses the replacement hash.",
    )
    job.detail.update({"remove_old": False, "retired_entry": "kept", "accepted": True})
    commit_binding(job, new)  # persists detail together with "committed"
    return finish(
        job,
        "succeeded",
        "",
        "The completed replacement was accepted and assigned to its original client. The previous entry was kept.",
    )


def rollback(job, api):
    previous = expected(job, api, job.previous_hash) if job.previous_hash else None
    target = expected(job, api, job.target_hash) if job.target_hash else None
    guard(
        not job.detail.get("committed") and job.stage not in {"start_new", "retire"},
        "ROLLBACK_DENIED",
        "The replacement may already have started. Resolve this in qBittorrent.",
    )
    if job.previous_hash:
        guard(
            previous
            and previous["state"] in STOPPED
            and settings_key(previous) == settings_key(job.detail["snapshot"]),
            "ROLLBACK_DENIED",
            "The previous torrent cannot be verified as stopped with its original settings.",
        )
    if target:
        guard(
            target["state"] in STOPPED, "ROLLBACK_DENIED", "The replacement must be stopped in qBittorrent."
        )
        verified = parse_torrent(decrypt(job.target_blob))
        # An AutoTMM replacement may sit where qBittorrent placed it; that path was recorded.
        verify_settings(target, job.detail["snapshot"], verified, save_path=job.detail.get("auto_tmm_path"))
        stage(job, "rollback")
        api.mutate("delete", job.target_hash)
        poll(
            lambda: expected(job, api, job.target_hash),
            lambda row: row is None,
            WAIT_SECONDS,
            "ROLLBACK_UNCONFIRMED",
            "Removal of the staged torrent could not be verified.",
        )
    return finish(
        job, "cancelled", "", "The staged entry was discarded. Existing torrents and files were retained."
    )


def run_open_job(job):
    settings = config()
    configured = trackers()
    binding = job.binding
    guard(binding and binding.client.enabled, "DISABLED", "The assigned client is disabled or unlinked.")
    connected = False
    try:
        with QBittorrent(binding.client) as api:
            connected = True
            if client_online(binding.client, api):
                event(
                    "info",
                    "client",
                    "The qBittorrent instance is reachable again.",
                    code="CLIENT_RESTORED",
                    job=job,
                )
            action = job.detail.get("action", "")
            if action == "reconcile":
                return reconcile(job, api)
            if action == "accept-replacement":
                return accept_replacement(job, api)
            if action == "cleanup":
                retire(job, api)
                return finish(job, "succeeded", "", "Verified retirement of the previous torrent entry.")
            if action == "rollback":
                return rollback(job, api)
            if action == "approve":
                old = locate(binding, api, configured)
                return apply(job, api, settings, configured, old)
            if (
                not binding.enabled
                or not binding.topic.enabled
                or policy(binding, settings) == Policy.DISABLED
            ):
                binding.next_check = advance(binding, settings, timezone.now())
                binding.save(update_fields=["next_check"])
                return finish(job, "no_change", "DISABLED", "Monitoring is disabled for this assignment.")
            try:
                old = observe(job, api, settings, configured)
            except DomainError as exc:
                binding.next_check = advance(binding, settings, timezone.now())
                binding.save(update_fields=["next_check"])
                raise exc
            if job.kind == "check" and job.detail.get("manual") and binding.announce in TRACKER_ERRORS:
                # Operator-requested check that saw a tracker error: refresh what the tracker reports.
                request_tracker_info([binding.topic_id])
            if job.kind == "install":
                guard(
                    old is None and not binding.active_hash, "ALREADY_BOUND", "A torrent is already assigned."
                )
                return prepare(job, api, settings, configured, None, install=True)
            if not old:
                return finish(job, "no_change", "MISSING", "No torrent matched on the assigned client.")
            if job.kind == "plan":
                # An operator-requested plan runs straight through under the automatic policy.
                return prepare(
                    job, api, settings, configured, old, approval=policy(binding, settings) != Policy.AUTO
                )
            confirmed = binding.consecutive >= settings.confirmation_checks
            if binding.announce == "not_registered" and binding.consecutive >= 1:
                # Notify on the first observation; the dedup key keeps it to one message per hash.
                event(
                    "warning",
                    "tracker",
                    "Not Registered confirmed on the assigned client."
                    if confirmed
                    else f"Not Registered reported on the assigned client "
                    f"(observation {binding.consecutive} of {settings.confirmation_checks}).",
                    job=job,
                    code="NOT_REGISTERED",
                    dedup=f"unregistered:{binding.pk}:{binding.active_hash}",
                )
            if not confirmed:
                return finish(job, "no_change", "CHECKED", "Tracker status recorded without updating.")
            mode = policy(binding, settings)
            if mode == Policy.NOTIFY:
                return finish(
                    job, "no_change", "CHECKED", "Notification-only policy recorded the tracker issue."
                )
            return prepare(job, api, settings, configured, old, approval=mode != Policy.AUTO)
    except DomainError as error:
        if error.code in {"NETWORK_ERROR", "AUTH_ERROR"} and not connected:
            if client_offline(binding.client, error):
                event("warning", "client", str(error), code="CLIENT_OFFLINE", job=job)
            binding.next_check = timezone.now() + timedelta(minutes=settings.check_minutes)
            binding.consecutive = 0
            binding.save(update_fields=["next_check", "consecutive"])
        raise


def process(job_id):
    with exclusive():
        now = timezone.now()
        original_connection = connection.connection
        job = (
            Job.objects.select_related("binding__topic", "binding__client")
            .filter(pk=job_id, state="queued")
            .first()
        )
        if not job:
            return
        job.worker_connection = original_connection
        job.state, job.started_at, job.owner = "running", now, uuid4()
        job.lease_expires = now + timedelta(minutes=20)
        job.save(update_fields=["state", "started_at", "owner", "lease_expires", "updated_at"])
        try:
            run_open_job(job)
        except Exception as unexpected:
            if connection.vendor == "postgresql" and connection.connection is not original_connection:
                raise
            if isinstance(unexpected, DomainError):
                code, message = unexpected.code, str(unexpected)
            else:
                code, message = "INTERNAL_ERROR", "Unexpected worker error. Inspect the job and client state."
                event("error", "worker", type(unexpected).__name__, code=code, job=job)
            job.detail["error_code"] = code
            if job.detail.get("committed"):
                finish(job, "cleanup_pending", "CLEANUP_PENDING", message)
            elif job.stage in MUTATIONS:
                event("error", "update", message, code=code, job=job)
                finish(job, "uncertain", "UNCERTAIN", "A client operation needs reconciliation. " + message)
            elif code == "NO_NEW_VERSION":
                finish(job, "no_change", code, message)
            else:
                if job.stage == "resolving":
                    event("error", "source", message, code="SOURCE_ERROR", job=job)
                event("error", "update", message, code=code, job=job)
                finish(job, "failed", "FAILED", message)
