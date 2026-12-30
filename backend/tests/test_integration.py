import json
from contextlib import ExitStack
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client as Browser
from django.test import TestCase
from django.utils import timezone

from monitor.engine import process
from monitor.identity import DomainError
from monitor.metadata import parse_torrent
from monitor.models import Binding, Client, Delivery, Event, Job, Policy, Prowlarr, Telegram, Topic, Tracker
from monitor.security import encrypt
from monitor.services import config, enqueue
from monitor.sync import sync_client_states, sync_topics_now, sync_tracker_topics
from monitor.tasks import dispatch, sync_topics
from tests.fixtures import (
    OTHER_TOPIC,
    PORNOLAB_TOPIC,
    PORNOLAB_TRACKER,
    TOPIC,
    TRACKER,
    FakeProwlarr,
    FakeQB,
    fixture,
    service,
)


class IntegrationCase(TestCase):
    def setUp(self):
        self.addCleanup(cache.clear)
        self.http = self.enterContext(ExitStack())
        self.admin = get_user_model().objects.create_user(
            "admin", password="fake-login-password", is_staff=True
        )
        self.web = Browser(enforce_csrf_checks=True)
        self.web.force_login(self.admin)
        self.web.get("/api/v1/auth/me")
        self.csrf = self.web.cookies["csrftoken"].value
        self.rutracker = Tracker.objects.create(key="rutracker", indexer_id=7)
        self.topic = Topic.objects.create(
            tracker=self.rutracker, external_id="6781234", url=TOPIC, title="Linux archive"
        )
        self.prefs = config()
        self.prefs.confirmation_checks = 1
        self.prefs.policy = Policy.AUTO
        self.prefs.save()
        self.nas = FakeQB()
        self.nas_binding = self.add_client("Main NAS", self.nas)
        self.source = FakeProwlarr()
        self.source.base = self.http.enter_context(service(self.source.respond)) + "/arr"
        Prowlarr.objects.create(
            base_url=self.source.base, enabled=True, secret_cipher=encrypt("fake-prowlarr-key")
        )

    def add_client(self, name, fake, topic=None):
        url = self.http.enter_context(service(fake.respond)) + "/qbt"
        client = Client.objects.create(
            name=name, base_url=url, username=fake.username, password_cipher=encrypt(fake.password)
        )
        return Binding.objects.create(topic=topic or self.topic, client=client, active_hash=fake.old.hash)

    def add_pornolab(self, indexer_id=9, **options):
        """A synthetic PornoLab topic with the same numeric ID as the RuTracker topic, on its own client."""
        tracker = Tracker.objects.create(key="pornolab", indexer_id=indexer_id, **options)
        topic = Topic.objects.create(
            tracker=tracker, external_id="6781234", url=PORNOLAB_TOPIC, title="Synthetic archive"
        )
        fake = FakeQB(existing={"comment": PORNOLAB_TOPIC, "announce": PORNOLAB_TRACKER})
        fake.tracker_url = PORNOLAB_TRACKER
        return fake, self.add_client("Lab NAS", fake, topic)

    def post(self, url, body=None):
        return self.web.post(
            "/api/v1/" + url,
            body if body is not None else {},
            content_type="application/json",
            HTTP_X_CSRFTOKEN=self.csrf,
        )

    def patch(self, url, body):
        return self.web.patch(
            "/api/v1/" + url, body, content_type="application/json", HTTP_X_CSRFTOKEN=self.csrf
        )

    def delete(self, url):
        return self.web.delete("/api/v1/" + url, HTTP_X_CSRFTOKEN=self.csrf)

    def execute_job(self, binding=None, kind="check"):
        job = enqueue(binding or self.nas_binding, kind)
        process(job.pk)
        job.refresh_from_db()
        return job


class WorkflowTests(IntegrationCase):
    def test_update_only_matching_client_and_retire_without_files(self):
        seedbox = FakeQB(version=4, path="/data/archive", category="seed", tags="replica", status="working")
        other = self.add_client("Seedbox", seedbox)
        self.prefs.remove_old = True
        self.prefs.save()
        job = self.execute_job()
        self.assertEqual(job.state, "succeeded")
        self.nas_binding.refresh_from_db()
        self.assertEqual(self.nas_binding.active_hash, job.target_hash)
        self.assertNotEqual(job.target_hash, self.nas.old.hash)
        self.assertEqual(
            [action for action, _ in self.nas.mutations], ["stop", "add", "recheck", "start", "delete"]
        )
        self.assertEqual(self.nas.rows[job.target_hash]["tags"], "iso,watch")
        self.assertEqual(self.nas.rows[job.target_hash]["category"], "linux")
        self.assertEqual(self.nas.rows[job.target_hash]["save_path"], "/data/isos")
        self.assertEqual(self.nas.mutations[-1][1], {"hashes": [self.nas.old.hash], "deleteFiles": ["false"]})
        self.assertEqual(self.execute_job(other).state, "no_change")
        self.assertEqual(seedbox.mutations, [])

    def test_v4_manual_approval_and_no_export_keeps_previous(self):
        older = FakeQB(version=4)
        older.export = False
        binding = self.add_client("Older NAS", older)
        self.prefs.remove_old = True
        self.prefs.policy = Policy.MANUAL
        self.prefs.save()
        job = self.execute_job(binding)
        self.assertEqual(job.state, "awaiting_approval")
        self.assertFalse(older.mutations)
        self.assertEqual(self.post(f"jobs/{job.pk}/approve").status_code, 202)
        process(job.pk)
        job.refresh_from_db()
        self.assertEqual(job.state, "succeeded")
        self.assertEqual([action for action, _ in older.mutations], ["pause", "add", "recheck", "resume"])
        self.assertEqual(older.rows[older.old.hash]["state"], "pausedUP")

    def test_renamed_file_requires_approval_even_in_auto_mode(self):
        self.prefs.remove_old = True
        self.prefs.save()
        self.source.rows = [(TOPIC, fixture(files=[(b"sample-v2.iso", 16384)]))]
        job = self.execute_job()
        self.assertEqual(job.state, "awaiting_approval")
        self.assertEqual(job.detail["diff"]["removed"], ["Archive/sample.iso"])
        self.assertTrue(job.detail["layout_change"])
        self.assertEqual(job.detail["overwrites"], [])
        self.assertTrue(job.detail["remove_old"])
        self.assertEqual(self.nas.mutations, [])
        self.assertEqual(self.post(f"jobs/{job.pk}/approve").status_code, 202)
        process(job.pk)
        job.refresh_from_db()
        self.assertEqual(job.state, "succeeded", job.detail)
        self.assertEqual(job.detail["verified_reuse"], 0)
        self.assertEqual(
            [action for action, _ in self.nas.mutations], ["stop", "add", "recheck", "start", "delete"]
        )
        self.assertEqual(self.nas.mutations[-1][1]["deleteFiles"], ["false"])

    def test_resized_file_requires_overwrite_acknowledgement_and_keeps_old(self):
        self.prefs.remove_old = True
        self.prefs.save()
        self.source.rows = [(TOPIC, fixture(files=[(b"sample.iso", 20000), (b"notes.txt", 75)]))]
        job = self.execute_job()
        self.assertEqual(job.state, "awaiting_approval")
        self.assertEqual(job.detail["overwrites"], ["Archive/sample.iso"])
        self.assertFalse(job.detail["remove_old"])
        response = self.post(f"jobs/{job.pk}/approve")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["code"], "OVERWRITE_CONFIRMATION_REQUIRED")
        job.refresh_from_db()
        self.assertEqual(job.state, "awaiting_approval")
        self.assertEqual(self.post(f"jobs/{job.pk}/approve", {"accept_overwrite": True}).status_code, 202)
        process(job.pk)
        job.refresh_from_db()
        self.assertEqual(job.state, "succeeded", job.detail)
        self.assertTrue(job.detail["overwrite_accepted"])
        self.assertEqual([action for action, _ in self.nas.mutations], ["stop", "add", "recheck", "start"])
        self.assertEqual(self.nas.rows[self.nas.old.hash]["state"], "stoppedUP")

    def test_auto_layout_changes_apply_resized_files_without_approval(self):
        self.source.rows = [(TOPIC, fixture(files=[(b"sample.iso", 20000), (b"notes.txt", 75)]))]
        self.patch("settings", {"auto_layout_changes": True, "policy": "manual"})
        self.assertEqual(self.execute_job().state, "awaiting_approval")
        Job.objects.update(state="rejected")
        self.source.rows = [(TOPIC, fixture(files=[(b"sample.iso", 30000)]))]
        self.patch("settings", {"policy": "auto"})
        job = self.execute_job()
        self.assertEqual(job.state, "succeeded", job.detail)
        self.assertTrue(job.detail["layout_auto"])
        self.assertFalse(job.detail.get("approved"))
        self.assertEqual(job.detail["overwrites"], ["Archive/sample.iso"])
        self.assertEqual([action for action, _ in self.nas.mutations], ["stop", "add", "recheck", "start"])
        self.assertEqual(self.nas.rows[self.nas.old.hash]["state"], "stoppedUP")
        self.assertTrue(Event.objects.filter(job=job, message__contains="automatically").exists())

    def test_plan_waits_for_approval_only_under_manual_policy(self):
        self.patch("settings", {"policy": "manual"})
        job = self.execute_job(kind="plan")
        self.assertEqual(job.state, "awaiting_approval")
        self.assertFalse(self.nas.mutations)
        self.post(f"jobs/{job.pk}/reject")
        self.patch("settings", {"policy": "auto"})
        self.assertEqual(self.execute_job(kind="plan").state, "succeeded")
        self.assertEqual([action for action, _ in self.nas.mutations], ["stop", "add", "recheck", "start"])

    def test_old_layout_conflict_failure_does_not_block_a_new_review(self):
        self.source.rows = [(TOPIC, fixture(files=[(b"sample-v2.iso", 16384)]))]
        first = self.execute_job()
        Job.objects.filter(pk=first.pk).update(
            state="failed", stage="validating", error="FAILED", detail={"error_code": "LAYOUT_CONFLICT"}
        )
        self.assertEqual(self.execute_job().state, "awaiting_approval")

    def test_mismatches_and_timeouts_do_not_write(self):
        self.source.rows = [(OTHER_TOPIC, fixture(new=True))]
        self.assertEqual(self.execute_job().detail["error_code"], "SOURCE_UNRESOLVED")
        self.source.rows = [(TOPIC, fixture(new=True, comment=OTHER_TOPIC))]
        self.assertEqual(self.execute_job().detail["error_code"], "TOPIC_MISMATCH")
        self.assertEqual(self.nas.mutations, [])
        self.nas.status = "timeout"
        self.assertEqual(self.execute_job().state, "no_change")
        self.nas.status = "unregistered"
        self.nas.extra_trackers = [{"url": TRACKER, "status": 2}]
        self.assertEqual(self.execute_job().state, "no_change")
        self.assertFalse(self.nas.mutations)

    def test_tracker_debug_output_and_revoked_domain(self):
        response = self.patch("trackers/rutracker", {"announce_hosts": ["TRACKER.EXAMPLE"]})
        self.assertEqual(response.json()["allowed_announce_domains"], ["t-ru.org", "tracker.example"])
        self.patch("settings", {"policy": "manual"})
        self.nas.extra_trackers = [
            {
                "url": "http://BT2.T-RU.ORG.:80/private-path/ann?key=private-query",
                "msg": "upstream message https://bt2.t-ru.org/private-path?pk=private-key passkey=private-key",
                "status": 1,
            }
        ]
        candidate = fixture(
            new=True,
            announce_list=[
                [b"https://bt3.t-ru.org/private-metadata?key=private-query"],
                [b"udp://tracker.example:2710/announce"],
                [b"http://retracker.local/announce"],
            ],
        )
        self.source.rows = [(TOPIC, candidate)]
        with self.assertLogs("torrentwatcher", "DEBUG") as logs:
            job = self.execute_job()
        self.assertEqual(job.state, "awaiting_approval")
        records = [json.loads(row.getMessage()) for row in logs.records if row.levelname == "DEBUG"]
        observation = next(row for row in records if row["event"] == "qbittorrent.observation")
        self.assertEqual(observation["job_id"], str(job.pk))
        self.assertEqual(observation["state"], "uploading")
        self.assertEqual(observation["announce"], "not_registered")
        self.assertEqual(
            [
                {key: item[key] for key in ("host", "status", "unregistered_message", "relevant", "message")}
                for item in observation["trackers"]
            ],
            [
                {
                    "host": "bt1.t-ru.org",
                    "status": 4,
                    "unregistered_message": True,
                    "relevant": True,
                    "message": "Torrent not registered",
                },
                {
                    "host": "bt2.t-ru.org",
                    "status": 1,
                    "unregistered_message": False,
                    "relevant": True,
                    "message": "upstream message [URL] passkey=[redacted]",
                },
            ],
        )
        validation = next(
            row
            for row in records
            if row["event"] == "torrent.tracker_validation" and row["info_hash"] == job.target_hash
        )
        self.assertEqual(validation["result"], "accepted")
        self.assertEqual(
            [(item["host"], item["role"]) for item in validation["trackers"]],
            [
                ("bt1.t-ru.org", "tracker"),
                ("bt3.t-ru.org", "tracker"),
                ("tracker.example", "tracker"),
                ("retracker.local", "auxiliary"),
            ],
        )
        self.assertTrue(
            any(
                row["event"] == "qbittorrent.response"
                and row["operation"] == "auth/login"
                and row["body"] == "Ok."
                for row in records
            )
        )
        self.assertTrue(
            any(row.get("operation") == "torrents/trackers" and row["http_status"] == 200 for row in records)
        )
        hosts = next(
            row["hosts"]
            for row in records
            if row["event"] == "torrent.trackers" and row["info_hash"] == job.target_hash
        )
        self.assertEqual(hosts, ["bt1.t-ru.org", "bt3.t-ru.org", "tracker.example", "retracker.local"])
        for secret in ("private-", self.nas.password, "fake-session", "fake-prowlarr-key"):
            self.assertNotIn(secret, "\n".join(logs.output))

        self.patch("trackers/rutracker", {"announce_hosts": []})
        self.assertEqual(self.post(f"jobs/{job.pk}/approve").status_code, 202)
        with self.assertLogs("torrentwatcher", "INFO") as logs:
            process(job.pk)
        self.assertNotIn("torrent.trackers", "\n".join(logs.output))
        job.refresh_from_db()
        self.assertEqual(job.detail["error_code"], "TRACKER_MISMATCH")
        self.assertFalse(self.nas.mutations)

    def test_client_state_sync_is_read_only_and_skips_open_jobs(self):
        hash_ = self.nas.old.hash
        self.nas.rows[hash_]["state"] = "pausedUP"
        self.assertEqual(sync_client_states(), 1)
        self.nas_binding.refresh_from_db()
        self.assertEqual(self.nas_binding.state, "pausedUP")
        self.assertEqual(self.nas_binding.snapshot["state"], "pausedUP")
        self.assertIsNotNone(self.nas_binding.state_at)
        self.assertEqual(self.nas_binding.announce, "unknown")
        self.assertEqual(self.nas.mutations, [])
        response = self.web.get(f"/api/v1/releases/{self.topic.pk}").json()
        self.assertEqual(response["bindings"][0]["state"], "pausedUP")
        self.assertIsNotNone(response["bindings"][0]["state_at"])

        del self.nas.rows[hash_]
        sync_client_states()
        self.nas_binding.refresh_from_db()
        self.assertEqual(self.nas_binding.state, "missing")
        self.assertEqual(self.nas_binding.active_hash, hash_)

        self.nas.add_existing(self.nas.torrents[hash_], state="downloading")
        enqueue(self.nas_binding, "check")
        self.assertEqual(sync_client_states(), 0)
        self.nas_binding.refresh_from_db()
        self.assertEqual(self.nas_binding.state, "missing")
        self.assertEqual(self.nas.mutations, [])

    def test_ambiguous_and_same_hash(self):
        self.source.rows = [(TOPIC, fixture(new=True)), (TOPIC, fixture())]
        self.assertEqual(self.execute_job().detail["error_code"], "AMBIGUOUS")
        self.source.rows = [(TOPIC, fixture())]
        self.assertEqual(self.execute_job().error, "NO_NEW_VERSION")
        self.assertFalse(self.nas.mutations)

    def test_uncertain_add_can_be_inspected_and_rolled_back(self):
        self.nas.add_failure = True
        with self.assertLogs("torrentwatcher", "DEBUG") as logs:
            job = self.execute_job()
        responses = [json.loads(row.getMessage()) for row in logs.records if row.levelname == "DEBUG"]
        self.assertTrue(
            any(row.get("operation") == "torrents/add" and row["http_status"] == 503 for row in responses)
        )
        self.assertEqual(job.state, "uncertain")
        self.assertIn(job.target_hash, self.nas.rows)
        self.assertEqual(self.post(f"jobs/{job.pk}/reconcile").status_code, 202)
        process(job.pk)
        job.refresh_from_db()
        self.assertEqual(job.detail["reconciliation"]["new"], "stoppedDL")
        self.assertEqual(self.post(f"jobs/{job.pk}/rollback").status_code, 202)
        process(job.pk)
        job.refresh_from_db()
        self.assertEqual(job.state, "cancelled")
        self.assertEqual([action for action, _ in self.nas.mutations], ["stop", "add", "delete"])
        self.assertEqual(self.nas.rows[self.nas.old.hash]["state"], "stoppedUP")

    def test_failed_recheck_preserves_both_stopped_entries(self):
        self.nas.bad_recheck = True
        job = self.execute_job()
        self.assertEqual(job.state, "uncertain")
        self.assertEqual(job.detail["error_code"], "REUSE_FAILED")
        self.assertEqual([action for action, _ in self.nas.mutations], ["stop", "add", "recheck"])
        self.nas_binding.refresh_from_db()
        self.assertEqual(self.nas_binding.active_hash, self.nas.old.hash)

    TWO = [(b"sample.iso", 16384), (b"extra.bin", 16384)]
    RENAMED = [(b"sample-v2.iso", 16384), (b"extra.bin", 16384)]

    def test_auto_layout_change_tolerates_recheck_mismatch_and_keeps_previous_entry(self):
        self.prefs.auto_layout_changes = True
        self.prefs.remove_old = True
        self.prefs.save()
        qb = FakeQB(files=self.TWO)
        binding = self.add_client("Multi NAS", qb)
        self.source.rows = [(TOPIC, fixture(files=self.RENAMED))]
        qb.recheck_files = {"Archive/extra.bin": 0.5}
        job = self.execute_job(binding)
        self.assertEqual(job.state, "succeeded", job.detail)
        self.assertTrue(job.detail["layout_auto"])
        self.assertTrue(job.detail["verified"])
        self.assertEqual(
            job.detail["reuse_mismatch"], [{"name": "Archive/extra.bin", "size": 16384, "progress": 0.5}]
        )
        self.assertEqual(job.detail["reuse_mismatch_bytes"], 16384)
        self.assertEqual(job.detail["verified_reuse"], 0)
        self.assertIs(job.detail["remove_old"], False)
        self.assertEqual([action for action, _ in qb.mutations], ["stop", "add", "recheck", "start"])
        self.assertEqual(qb.rows[qb.old.hash]["state"], "stoppedUP")
        self.assertEqual(qb.rows[job.target_hash]["state"], "downloading")
        binding.refresh_from_db()
        self.assertEqual(binding.active_hash, job.target_hash)
        self.assertTrue(Event.objects.filter(job=job, level="warning", code="REUSE_MISMATCH").exists())

    def test_overwrite_approval_tolerates_mismatch_and_keeps_stopped_replacement(self):
        self.patch("settings", {"policy": "manual"})
        qb = FakeQB(files=self.TWO)
        qb.rows[qb.old.hash]["state"] = "stoppedUP"
        binding = self.add_client("Multi NAS", qb)
        self.source.rows = [(TOPIC, fixture(files=[(b"sample.iso", 20000), (b"extra.bin", 16384)]))]
        qb.recheck_files = {"Archive/extra.bin": 0}
        job = self.execute_job(binding, kind="plan")
        self.assertEqual(job.state, "awaiting_approval", job.detail)
        self.assertEqual(job.detail["overwrites"], ["Archive/sample.iso"])
        self.assertEqual(self.post(f"jobs/{job.pk}/approve", {"accept_overwrite": True}).status_code, 202)
        process(job.pk)
        job.refresh_from_db()
        self.assertEqual(job.state, "succeeded", job.detail)
        self.assertTrue(job.detail["overwrite_accepted"])
        self.assertTrue(job.detail["verified"])
        self.assertEqual(
            job.detail["reuse_mismatch"], [{"name": "Archive/extra.bin", "size": 16384, "progress": 0}]
        )
        self.assertEqual([action for action, _ in qb.mutations], ["add", "recheck"])
        self.assertEqual(qb.rows[job.target_hash]["state"], "stoppedDL")
        binding.refresh_from_db()
        self.assertEqual(binding.active_hash, job.target_hash)

    def test_recheck_mismatch_without_overwrite_consent_stays_uncertain(self):
        self.prefs.auto_layout_changes = True
        self.prefs.save()
        self.nas.bad_recheck = True
        job = self.execute_job()
        self.assertEqual(job.state, "uncertain")
        self.assertEqual(job.detail["error_code"], "REUSE_FAILED")
        self.assertNotIn("verified", job.detail)
        self.assertNotIn("reuse_mismatch", job.detail)
        self.assertEqual([action for action, _ in self.nas.mutations], ["stop", "add", "recheck"])
        self.nas_binding.refresh_from_db()
        self.assertEqual(self.nas_binding.active_hash, self.nas.old.hash)

        self.patch("settings", {"policy": "manual"})
        qb = FakeQB(files=self.TWO)
        binding = self.add_client("Multi NAS", qb)
        self.source.rows = [(TOPIC, fixture(files=self.RENAMED))]
        qb.recheck_files = {"Archive/extra.bin": 0.5}
        job = self.execute_job(binding, kind="plan")
        self.assertEqual(job.state, "awaiting_approval", job.detail)
        self.assertEqual(job.detail["overwrites"], [])
        self.assertEqual(self.post(f"jobs/{job.pk}/approve").status_code, 202)
        process(job.pk)
        job.refresh_from_db()
        self.assertEqual(job.state, "uncertain")
        self.assertEqual(job.detail["error_code"], "REUSE_FAILED")
        self.assertEqual([action for action, _ in qb.mutations], ["stop", "add", "recheck"])
        binding.refresh_from_db()
        self.assertEqual(binding.active_hash, qb.old.hash)

    def test_accepted_overwrite_still_requires_normal_priority(self):
        self.prefs.auto_layout_changes = True
        self.prefs.remove_old = True
        self.prefs.save()
        qb = FakeQB(files=self.TWO)
        binding = self.add_client("Multi NAS", qb)
        candidate = fixture(files=self.RENAMED)
        self.source.rows = [(TOPIC, candidate)]
        qb.priorities[(parse_torrent(candidate).hash, "Archive/extra.bin")] = 0
        job = self.execute_job(binding)
        self.assertEqual(job.state, "uncertain")
        self.assertEqual(job.detail["error_code"], "REUSE_FAILED")
        self.assertNotIn("start", [action for action, _ in qb.mutations])
        binding.refresh_from_db()
        self.assertEqual(binding.active_hash, qb.old.hash)

    def test_accept_replacement_adopts_completed_target_and_keeps_previous(self):
        self.prefs.remove_old = True
        self.prefs.save()
        self.nas.bad_recheck = True
        job = self.execute_job()
        self.assertEqual(job.state, "uncertain")
        self.assertEqual(job.detail["error_code"], "REUSE_FAILED")
        self.nas.complete(job.target_hash)
        response = self.post(f"jobs/{job.pk}/accept-replacement")
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["state"], "queued")
        process(job.pk)
        job.refresh_from_db()
        self.assertEqual(job.state, "succeeded", job.detail)
        self.assertTrue(job.detail["accepted"])
        self.assertTrue(job.detail["committed"])
        self.assertEqual(job.detail["retired_entry"], "kept")
        self.assertIs(job.detail["remove_old"], False)
        self.nas_binding.refresh_from_db()
        self.assertEqual(self.nas_binding.active_hash, job.target_hash)
        self.assertEqual(self.nas_binding.state, "uploading")
        self.assertEqual([action for action, _ in self.nas.mutations], ["stop", "add", "recheck"])
        self.assertEqual(self.nas.rows[self.nas.old.hash]["state"], "stoppedUP")
        self.assertTrue(
            Event.objects.filter(
                job=job, actor="admin", message="Requested job action accept-replacement."
            ).exists()
        )
        response = self.post(f"jobs/{job.pk}/accept-replacement")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["code"], "INVALID_STATE")
        self.nas.status = "working"
        self.assertEqual(self.execute_job().state, "no_change")
        self.nas_binding.refresh_from_db()
        self.assertEqual(self.nas_binding.active_hash, job.target_hash)

    def test_accept_replacement_refuses_unverifiable_target(self):
        self.nas.bad_recheck = True
        job = self.execute_job()
        self.assertEqual(job.state, "uncertain")
        target, old = job.target_hash, self.nas.old.hash

        def attempt(code):
            self.assertEqual(self.post(f"jobs/{job.pk}/accept-replacement").status_code, 202)
            process(job.pk)
            job.refresh_from_db()
            self.assertEqual(job.state, "uncertain")
            self.assertEqual(job.detail["error_code"], code)
            self.nas_binding.refresh_from_db()
            self.assertEqual(self.nas_binding.active_hash, old)

        attempt("TARGET_INCOMPLETE")
        self.nas.complete(target, state="checkingUP")
        attempt("TARGET_STATE")
        self.nas.complete(target)
        self.nas.rows[target]["category"] = "other"
        attempt("SETTINGS_MISMATCH")
        self.nas.rows[target]["category"] = self.nas.category
        self.nas.rows[target]["save_path"] = "/data/other"
        attempt("PATH_MISMATCH")
        self.nas.rows[target]["save_path"] = self.nas.path
        self.nas.file_progress[target] = {"Archive/sample.iso": 1, "Archive/notes.txt": 0.5}
        attempt("TARGET_INCOMPLETE")
        self.nas.file_progress.pop(target)
        self.nas.rows[old]["state"] = "uploading"
        attempt("PREVIOUS_ACTIVE")
        self.nas.rows[old]["state"] = "stoppedUP"
        self.nas.rows.pop(target)
        attempt("TARGET_MISSING")
        self.assertEqual([action for action, _ in self.nas.mutations], ["stop", "add", "recheck"])

    def test_import_idempotent_and_secrets_masked(self):
        self.nas_binding.delete()
        client = Client.objects.get(name="Main NAS")
        self.assertEqual(
            self.post("imports/preview", {"client": str(client.pk)}).json()["items"][0]["topics"],
            [{"tracker": "rutracker", "tracker_name": "RuTracker", "external_id": "6781234"}],
        )
        stopped = self.nas.add_existing(fixture(changes={b"private": 1}), state="stoppedUP")
        listing = self.post("imports/preview", {"client": str(client.pk)}).json()
        self.assertNotIn(stopped.hash, [item["hash"] for item in listing["items"]])
        self.assertEqual((listing["total"], listing["hidden_stopped"]), (1, 1))
        listing = self.post("imports/preview", {"client": str(client.pk), "include_stopped": True}).json()
        self.assertIn(stopped.hash, [item["hash"] for item in listing["items"]])
        self.assertEqual((listing["total"], listing["hidden_stopped"]), (2, 0))
        other = self.nas.add_existing(fixture(name=b"Concert Recording"))
        query = {"client": str(client.pk), "include_stopped": True}
        listing = self.post("imports/preview", {**query, "search": "  concert "}).json()
        self.assertEqual([item["hash"] for item in listing["items"]], [other.hash])
        self.assertEqual((listing["total"], listing["hidden_stopped"]), (1, 0))
        listing = self.post("imports/preview", {**query, "search": self.nas.old.hash[:8].upper()}).json()
        self.assertEqual([item["hash"] for item in listing["items"]], [self.nas.old.hash])
        listing = self.post("imports/preview", {"client": str(client.pk), "search": "nothing"}).json()
        self.assertEqual((listing["items"], listing["total"], listing["hidden_stopped"]), ([], 0, 1))
        del self.nas.rows[stopped.hash]
        del self.nas.rows[other.hash]
        payload = {"client": str(client.pk), "hashes": [self.nas.old.hash]}
        self.assertEqual(self.post("imports/commit", payload).json()["imported"], 1)
        self.assertEqual(self.post("imports/commit", payload).json()["imported"], 0)
        self.assertEqual(self.nas.mutations, [])
        serialized = self.web.get("/api/v1/clients/" + str(client.pk))
        self.assertTrue(serialized.json()["has_password"])
        self.assertNotIn(self.nas.password.encode(), serialized.content)
        self.assertNotIn(b"fake-prowlarr-key", self.web.get("/api/v1/sources/prowlarr").content)
        self.assertEqual(self.post("sources/prowlarr/test").json()["items"][0]["id"], 7)

    def test_scheduler_and_telegram_outbox(self):
        self.prefs.policy = Policy.NOTIFY
        self.prefs.save()
        Telegram.objects.create(
            enabled=True,
            chat_id="-88001",
            events=["NOT_REGISTERED"],
            token_cipher=encrypt("123456:synthetic_test_token_AAAAAAAA"),
        )
        with patch("monitor.tasks.send_telegram", side_effect=[60]) as send:
            dispatch()
        self.assertEqual(send.call_count, 1)
        delivery = Delivery.objects.get()
        self.assertEqual(delivery.state, "queued")
        self.assertGreater(delivery.next_attempt, timezone.now())
        self.assertFalse(self.nas.mutations)
        self.nas_binding.refresh_from_db()
        self.assertGreater(self.nas_binding.next_check, timezone.now())
        self.assertEqual(self.execute_job().state, "no_change")
        self.assertEqual(Delivery.objects.count(), 1)
        self.assertEqual(self.web.get("/api/v1/logs?q=Not%20Registered").status_code, 200)

    def test_first_not_registered_observation_and_replacement_are_notified(self):
        self.prefs.confirmation_checks = 2
        self.prefs.save()
        Telegram.objects.create(
            enabled=True,
            chat_id="-88001",
            events=["NOT_REGISTERED", "UPDATED"],
            token_cipher=encrypt("123456:synthetic_test_token_AAAAAAAA"),
        )
        self.assertEqual(self.execute_job().state, "no_change")
        self.assertFalse(self.nas.mutations)
        first = Delivery.objects.get()
        self.assertIn("observation 1 of 2", first.text)
        Job.objects.update(updated_at=timezone.now() - timedelta(minutes=2))
        job = self.execute_job()
        self.assertEqual(job.state, "succeeded")
        keys = set(Delivery.objects.values_list("key", flat=True))
        self.assertEqual(keys, {first.key, f"UPDATED:{job.pk}"})

    def test_worker_restart_marks_mutation_for_reconciliation(self):
        abandoned = enqueue(self.nas_binding, "check")
        abandoned.state = "running"
        abandoned.stage = "add_new"
        abandoned.lease_expires = timezone.now() - timedelta(seconds=2)
        abandoned.save()
        dispatch()
        abandoned.refresh_from_db()
        self.assertEqual(abandoned.state, "uncertain")
        self.assertFalse(self.nas.mutations)
        response = self.post(f"jobs/{abandoned.pk}/accept-replacement")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["code"], "INVALID_STATE")

    def test_policy_and_permissions(self):
        Binding.objects.update(next_check=timezone.now() + timedelta(days=1))
        lab, lab_binding = self.add_pornolab()
        lab_binding.next_check = timezone.now() + timedelta(days=1)
        lab_binding.save()
        tracker = self.patch("trackers/rutracker", {"topic_hosts": ["mirror.example"]})
        self.assertEqual(tracker.status_code, 200)
        self.assertEqual(tracker.json()["topic_hosts"], ["mirror.example"])
        self.assertIn("mirror.example", tracker.json()["allowed_topic_hosts"])
        # A domain change re-checks only that tracker's bindings.
        self.nas_binding.refresh_from_db()
        lab_binding.refresh_from_db()
        self.assertLessEqual(self.nas_binding.next_check, timezone.now())
        self.assertGreater(lab_binding.next_check, timezone.now())
        self.assertEqual(self.patch("settings", {"check_minutes": 20}).status_code, 200)
        outsider = get_user_model().objects.create_user("viewer")
        self.web.force_login(outsider)
        self.web.get("/api/v1/auth/me")
        self.csrf = self.web.cookies["csrftoken"].value
        self.assertEqual(self.web.get("/api/v1/logs").status_code, 200)
        self.assertEqual(self.post("checks").status_code, 403)
        self.assertEqual(self.web.get("/api/v1/sources/prowlarr").status_code, 403)
        self.assertEqual(self.web.get("/api/v1/trackers").status_code, 200)
        self.assertEqual(self.patch("trackers/rutracker", {"indexer_id": 1}).status_code, 403)
        self.web.force_login(self.admin)
        self.assertEqual(self.web.post("/api/v1/checks").status_code, 403)
        self.assertTrue(Event.objects.filter(actor="admin").exists())

    def test_auto_tmm_replacement_inherits_category_path(self):
        self.nas.rows[self.nas.old.hash]["auto_tmm"] = True
        job = self.execute_job()
        self.assertEqual(job.state, "succeeded")
        self.assertTrue(Event.objects.filter(job=job, level="warning", code="AUTO_TMM").exists())
        self.assertEqual([action for action, _ in self.nas.mutations], ["stop", "add", "recheck", "start"])
        added = self.nas.mutations[1][1]
        self.assertEqual((added["autoTMM"], added["category"]), (b"true", b"linux"))
        self.assertNotIn("savepath", added)
        self.assertTrue(self.nas.rows[job.target_hash]["auto_tmm"])
        self.assertEqual(self.nas.rows[job.target_hash]["save_path"], "/data/isos")

    def test_auto_tmm_different_path_keeps_replacement_stopped(self):
        self.nas.rows[self.nas.old.hash]["auto_tmm"] = True
        self.nas.category_path = "/data/elsewhere"
        Telegram.objects.create(
            enabled=True,
            chat_id="-88001",
            events=["UNCERTAIN"],
            token_cipher=encrypt("123456:synthetic_test_token_AAAAAAAA"),
        )
        job = self.execute_job()
        self.assertIn("/data/elsewhere", Delivery.objects.get(key=f"UNCERTAIN:{job.pk}").text)
        self.assertEqual((job.state, job.detail["error_code"]), ("uncertain", "AUTO_TMM_PATH"))
        self.assertEqual(job.detail["auto_tmm_path"], "/data/elsewhere")
        self.assertEqual([action for action, _ in self.nas.mutations], ["stop", "add"])
        self.assertEqual(self.nas.rows[job.target_hash]["state"], "stoppedDL")
        self.assertEqual(self.nas.rows[self.nas.old.hash]["state"], "stoppedUP")
        notice = Event.objects.get(job=job, code="UNCERTAIN")
        self.assertIn("/data/elsewhere", notice.message)
        self.nas_binding.refresh_from_db()
        self.assertEqual(self.nas_binding.active_hash, self.nas.old.hash)
        self.assertEqual(self.post(f"jobs/{job.pk}/rollback").status_code, 202)
        process(job.pk)
        job.refresh_from_db()
        self.assertEqual(job.state, "cancelled")
        self.assertNotIn(job.target_hash, self.nas.rows)
        self.assertEqual(
            self.nas.mutations[-1], ("delete", {"hashes": [job.target_hash], "deleteFiles": ["false"]})
        )

    def test_tracker_fallback_host_must_be_approved(self):
        for host in ("rutracker.org/../../", "evil.example"):
            with self.subTest(host=host):
                result = self.patch("trackers/rutracker", {"fallback_host": host, "cookie": "session=secret"})
                self.assertEqual(result.status_code, 400)
        self.rutracker.refresh_from_db()
        self.assertEqual(bytes(self.rutracker.cookie_cipher), b"")
        result = self.patch("trackers/rutracker", {"fallback_host": "RuTracker.net"})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["fallback_host"], "rutracker.net")

    def test_manual_clicks_do_not_bypass_confirmation_interval(self):
        self.prefs.confirmation_checks = 2
        self.prefs.save()
        self.assertEqual(self.execute_job().state, "no_change")
        self.nas_binding.refresh_from_db()
        # The confirming check is scheduled shortly after the first observation, not a full interval later.
        self.assertLessEqual(self.nas_binding.next_check, timezone.now() + timedelta(seconds=75))
        self.assertGreater(self.nas_binding.next_check, timezone.now() + timedelta(seconds=60))
        self.assertEqual(self.execute_job().state, "no_change")
        self.assertFalse(self.nas.mutations)
        self.nas_binding.refresh_from_db()
        self.assertEqual(self.nas_binding.consecutive, 1)
        Job.objects.update(updated_at=timezone.now() - timedelta(minutes=2))
        self.assertEqual(self.execute_job().state, "succeeded")

    def test_shared_directory_blocks_update_before_stop(self):
        other = self.add_client("Same shared directory", FakeQB(status="working"))
        Client.objects.filter(pk__in=[other.client_id, self.nas_binding.client_id]).update(
            storage_group="archive"
        )
        self.assertEqual(self.execute_job().detail["error_code"], "PATH_IN_USE")
        self.assertFalse(self.nas.mutations)

    def test_stopped_older_version_of_same_topic_does_not_block_path(self):
        stale = self.nas.add_existing(fixture(changes={b"private": 1}), state="stoppedUP")
        foreign = self.nas.add_existing(
            fixture(comment=OTHER_TOPIC, changes={b"source": b"other"}), state="stoppedUP"
        )
        self.assertEqual(self.execute_job().detail["error_code"], "PATH_IN_USE")
        self.assertFalse(self.nas.mutations)
        del self.nas.rows[foreign.hash]
        self.assertEqual(self.execute_job(kind="plan").detail["error_code"], "PATH_IN_USE")
        self.assertEqual(self.patch("settings", {"ignore_stopped_topic_overlap": True}).status_code, 200)
        self.nas.rows[stale.hash]["state"] = "uploading"
        self.assertEqual(self.execute_job(kind="plan").detail["error_code"], "PATH_IN_USE")
        self.nas.rows[stale.hash]["state"] = "stoppedUP"
        job = self.execute_job(kind="plan")
        self.assertEqual(job.state, "succeeded", job.detail)
        self.assertEqual(self.nas.rows[stale.hash]["state"], "stoppedUP")

    def test_torrent_without_root_folder_blocks_only_when_its_files_reach_the_target(self):
        loose = self.nas.add_existing(
            fixture(comment=OTHER_TOPIC, name=b"Loose", changes={b"source": b"loose"}), state="missingFiles"
        )
        self.nas.rows[loose.hash]["content_path"] = self.nas.path
        self.patch("settings", {"policy": "manual"})
        job = self.execute_job(kind="plan")
        self.assertEqual(job.state, "awaiting_approval", job.detail)
        self.post(f"jobs/{job.pk}/reject")
        intruder = self.nas.add_existing(
            fixture(comment=OTHER_TOPIC, changes={b"source": b"intruder"}), state="missingFiles"
        )
        self.nas.rows[intruder.hash]["content_path"] = self.nas.path
        self.assertEqual(self.execute_job(kind="plan").detail["error_code"], "PATH_IN_USE")
        self.assertFalse(self.nas.mutations)

    def test_stopped_previous_is_started_only_with_explicit_setting(self):
        self.nas.rows[self.nas.old.hash]["state"] = "stoppedUP"
        job = self.execute_job(kind="plan")
        self.assertEqual(job.state, "succeeded", job.detail)
        self.assertEqual([action for action, _ in self.nas.mutations], ["add", "recheck"])
        self.assertEqual(self.nas.rows[job.target_hash]["state"], "stoppedDL")

    def test_start_after_verify_starts_replacement_of_stopped_torrent(self):
        self.patch("settings", {"start_after_verify": True})
        self.nas.rows[self.nas.old.hash]["state"] = "stoppedUP"
        job = self.execute_job(kind="plan")
        self.assertEqual(job.state, "succeeded", job.detail)
        self.assertEqual([action for action, _ in self.nas.mutations], ["add", "recheck", "start"])
        self.assertEqual(self.nas.rows[self.nas.old.hash]["state"], "stoppedUP")

    def test_import_queues_tracker_info_for_unchecked_topics(self):
        self.nas_binding.delete()
        client = Client.objects.get(name="Main NAS")
        payload = {"client": str(client.pk), "hashes": [self.nas.old.hash]}
        with patch("config.celery.app.send_task") as send, self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.post("imports/commit", payload).json()["imported"], 1)
        send.assert_called_once_with("monitor.sync_topics", args=[[str(self.topic.pk)]])
        self.assertEqual(sync_topics(*send.call_args.kwargs["args"]), None)
        self.topic.refresh_from_db()
        self.assertTrue(self.topic.tracker_exists)
        self.assertIsNotNone(self.topic.tracker_checked_at)
        Binding.objects.filter(topic=self.topic, client=client).delete()
        with patch("config.celery.app.send_task") as send, self.captureOnCommitCallbacks(execute=True):
            self.post("imports/commit", payload)
        send.assert_not_called()
        self.assertEqual(self.nas.mutations, [])

    def test_manual_check_refreshes_tracker_info_only_on_tracker_error(self):
        self.nas.status = "working"
        self.prefs.confirmation_checks = 2
        self.prefs.save()
        with patch("monitor.engine.request_tracker_info") as request:
            self.post(f"bindings/{self.nas_binding.pk}/check")
            process(Job.objects.filter(binding=self.nas_binding).latest("created_at").pk)
            request.assert_not_called()
            self.nas.status = "unregistered"
            self.execute_job()
            request.assert_not_called()
            self.post(f"bindings/{self.nas_binding.pk}/check")
            process(Job.objects.filter(binding=self.nas_binding).latest("created_at").pk)
            request.assert_called_once_with([self.topic.pk])
        self.assertEqual(self.nas.mutations, [])

    def test_on_demand_tracker_sync_respects_settings(self):
        self.patch("settings", {"tracker_info_enabled": False})
        self.assertEqual(sync_topics_now([self.topic.pk]), 0)
        self.patch("settings", {"tracker_info_enabled": True})
        self.assertEqual(sync_topics_now([self.topic.pk]), 1)

    def test_tracker_sync_uses_prowlarr_search_without_downloads(self):
        missing = Topic.objects.create(
            tracker=self.rutracker,
            external_id="999",
            url=TOPIC.replace("6781234", "999"),
            title="Removed topic",
        )
        self.assertEqual(sync_tracker_topics(), 2)
        self.topic.refresh_from_db()
        missing.refresh_from_db()
        self.assertTrue(self.topic.tracker_exists)
        self.assertEqual(self.topic.tracker_registered_at.isoformat(), "2026-12-10T08:00:00+00:00")
        self.assertIsNotNone(self.topic.tracker_checked_at)
        self.assertFalse(missing.tracker_exists)
        self.assertIsNone(missing.tracker_registered_at)
        self.assertFalse(any("/download" in path for path in self.source.requests))
        data = self.web.get(f"/api/v1/releases/{self.topic.pk}").json()
        self.assertTrue(data["tracker_exists"])
        self.assertEqual(self.nas.mutations, [])

    def test_install_missing_requires_a_separate_approval(self):
        self.nas.rows.clear()
        self.nas_binding.active_hash = ""
        self.nas_binding.save()
        result = self.post(
            f"bindings/{self.nas_binding.pk}/install",
            {"save_path": self.nas.path, "category": self.nas.category, "tags": ["iso"]},
        )
        self.assertEqual(result.status_code, 202)
        job = Job.objects.get(pk=result.json()["id"])
        process(job.pk)
        job.refresh_from_db()
        self.assertEqual(job.state, "awaiting_approval")
        self.assertFalse(self.nas.mutations)
        self.assertEqual(self.post(f"jobs/{job.pk}/approve").status_code, 202)
        process(job.pk)
        job.refresh_from_db()
        self.assertEqual(job.state, "succeeded")
        self.assertEqual([action for action, _ in self.nas.mutations], ["add", "recheck", "start"])


class TrackerTests(IntegrationCase):
    """Tracker modules: configuration API, identity per tracker, per-tracker indexer and fallback."""

    def record_requests(self):
        """Wrap adapters.read_response: local fakes pass through, tracker hosts are answered here."""
        from monitor import adapters

        real = adapters.read_response
        calls = []
        pages = {}

        def fake(client, method, url, *args, **kwargs):
            calls.append((url, client.headers.get("Cookie")))
            if url in pages:
                return pages[url]
            if url.startswith("http://127.0.0.1"):
                return real(client, method, url, *args, **kwargs)
            raise AssertionError("Unexpected external request " + url)

        self.enterContext(patch("monitor.adapters.read_response", side_effect=fake))
        return calls, pages

    def test_tracker_crud_and_secret_masking(self):
        created = self.post("trackers", {"key": "pornolab", "cookie": "session=secret", "indexer_id": 9})
        self.assertEqual(created.status_code, 201, created.content)
        self.assertTrue(created.json()["has_cookie"])
        self.assertEqual(created.json()["name"], "PornoLab")
        self.assertEqual(created.json()["allowed_announce_domains"], ["plab.site"])
        listing = self.web.get("/api/v1/trackers")
        detail = self.web.get("/api/v1/trackers/pornolab")
        for body in (created.content, listing.content, detail.content):
            self.assertNotIn(b"secret", body)
        self.assertEqual([item["key"] for item in listing.json()["results"]], ["pornolab", "rutracker"])
        self.assertFalse(Event.objects.filter(message__contains="secret").exists())
        self.assertTrue(Event.objects.filter(message="Added tracker PornoLab.").exists())
        duplicate = self.post("trackers", {"key": "pornolab"})
        self.assertEqual((duplicate.status_code, duplicate.json()["code"]), (409, "DUPLICATE"))
        self.assertEqual(self.post("trackers", {"key": "unknown"}).status_code, 400)
        changed = self.patch("trackers/rutracker", {"key": "pornolab"})
        self.assertEqual(changed.status_code, 400)
        self.assertIn("cannot be changed", json.dumps(changed.json()))
        cleared = self.patch("trackers/pornolab", {"clear_cookie": True})
        self.assertFalse(cleared.json()["has_cookie"])
        kinds = self.web.get("/api/v1/tracker-kinds").json()["items"]
        self.assertEqual(
            {item["key"]: item["configured"] for item in kinds}, {"rutracker": True, "pornolab": True}
        )

    def test_tracker_delete_blocked_with_topics(self):
        blocked = self.delete("trackers/rutracker")
        self.assertEqual((blocked.status_code, blocked.json()["code"]), (409, "TRACKER_IN_USE"))
        self.topic.delete()
        self.assertEqual(self.delete("trackers/rutracker").status_code, 204)
        self.assertFalse(Tracker.objects.exists())

    def test_tracker_domain_overlap_rejected(self):
        self.assertEqual(self.post("trackers", {"key": "pornolab"}).status_code, 201)
        for field, value in (
            ("announce_hosts", "t-ru.org"),
            ("announce_hosts", "bt.t-ru.org"),
            ("topic_hosts", "rutracker.net"),
        ):
            with self.subTest(field=field, value=value):
                result = self.patch("trackers/pornolab", {field: [value]})
                self.assertEqual(result.status_code, 400)
                self.assertIn("already belongs to RuTracker", json.dumps(result.json()))
        self.assertEqual(
            self.patch("trackers/pornolab", {"auxiliary_hosts": ["retracker.local"]}).status_code, 200
        )

    def test_topic_same_id_on_two_trackers(self):
        unadded = self.post("releases", {"url": PORNOLAB_TOPIC, "title": "Lab"})
        self.assertEqual(unadded.status_code, 400)
        Tracker.objects.create(key="pornolab")
        lab = self.post("releases", {"url": PORNOLAB_TOPIC, "title": "Lab"})
        self.assertEqual(lab.status_code, 201, lab.content)
        self.assertEqual((lab.json()["tracker"], lab.json()["tracker_name"]), ("pornolab", "PornoLab"))
        self.assertEqual(lab.json()["external_id"], "6781234")
        self.assertEqual(lab.json()["url"], PORNOLAB_TOPIC)
        self.assertTrue(Event.objects.filter(message="Added PornoLab topic #6781234.").exists())
        for url in (PORNOLAB_TOPIC, TOPIC):
            with self.subTest(url=url):
                repeat = self.post("releases", {"url": url})
                self.assertEqual((repeat.status_code, repeat.json()["code"]), (409, "DUPLICATE"))
        self.topic.delete()
        ru = self.post("releases", {"url": TOPIC.replace("rutracker.org", "rutracker.net")})
        self.assertEqual(ru.status_code, 201)
        self.assertEqual((ru.json()["tracker"], ru.json()["url"]), ("rutracker", TOPIC))
        self.assertEqual(Topic.objects.filter(external_id="6781234").count(), 2)
        found = self.web.get("/api/v1/releases?q=pornolab").json()["results"]
        self.assertEqual([item["tracker"] for item in found], ["pornolab"])

    def test_import_preview_reports_tracker_refs(self):
        Tracker.objects.create(key="pornolab")
        self.topic.delete()
        client = Client.objects.get(name="Main NAS")
        both = self.nas.add_existing(fixture(comment=TOPIC + " " + PORNOLAB_TOPIC, changes={b"x": 1}))
        items = {
            item["hash"]: item
            for item in self.post("imports/preview", {"client": str(client.pk)}).json()["items"]
        }
        self.assertEqual(
            items[self.nas.old.hash]["topics"],
            [{"tracker": "rutracker", "tracker_name": "RuTracker", "external_id": "6781234"}],
        )
        self.assertEqual(
            {(ref["tracker"], ref["external_id"]) for ref in items[both.hash]["topics"]},
            {("rutracker", "6781234"), ("pornolab", "6781234")},
        )
        self.assertTrue(items[both.hash]["ambiguous"])
        rejected = self.post("imports/commit", {"client": str(client.pk), "hashes": [both.hash]})
        self.assertEqual(rejected.status_code, 400)
        self.assertIn("added tracker", json.dumps(rejected.json()))
        payload = {"client": str(client.pk), "hashes": [self.nas.old.hash]}
        self.assertEqual(self.post("imports/commit", payload).json()["imported"], 1)
        topic = Topic.objects.get()
        self.assertEqual((topic.tracker_id, topic.external_id, topic.url), ("rutracker", "6781234", TOPIC))

    def test_pornolab_replacement_uses_its_indexer(self):
        lab, binding = self.add_pornolab(indexer_id=9)
        self.source.indexer = 9
        self.source.rows = [
            (PORNOLAB_TOPIC, fixture(new=True, comment=PORNOLAB_TOPIC, announce=PORNOLAB_TRACKER))
        ]
        job = self.execute_job(binding)
        self.assertEqual(job.state, "succeeded", job.detail)
        self.assertEqual(job.detail["source"], "Prowlarr")
        self.assertEqual(self.source.searched, ["9"])
        self.assertEqual([action for action, _ in lab.mutations], ["stop", "add", "recheck", "start"])
        self.assertEqual(self.nas.mutations, [])
        binding.refresh_from_db()
        self.assertEqual(binding.active_hash, job.target_hash)
        # A RuTracker-announce file offered for the PornoLab topic is not accepted.
        self.source.rows = [(PORNOLAB_TOPIC, fixture(files=[(b"other.iso", 16384)], comment=PORNOLAB_TOPIC))]
        lab.status = "unregistered"
        failed = self.execute_job(binding)
        self.assertEqual(failed.detail["error_code"], "TRACKER_MISMATCH")

    def test_indexer_not_selected_reports_tracker(self):
        calls, _ = self.record_requests()
        lab, binding = self.add_pornolab(
            indexer_id=0, fallback_enabled=True, cookie_cipher=encrypt("session=lab-cookie")
        )
        job = self.execute_job(binding)
        self.assertEqual((job.state, job.detail["error_code"]), ("failed", "INDEXER_REQUIRED"))
        self.assertIn("PornoLab", Event.objects.get(job=job, code="INDEXER_REQUIRED").message)
        self.assertEqual(lab.mutations, [])
        self.assertFalse(any("pornolab.net" in url or cookie for url, cookie in calls))

    def test_fallback_per_tracker(self):
        calls, pages = self.record_requests()
        self.rutracker.fallback_enabled = True
        self.rutracker.cookie_cipher = encrypt("session=ru-cookie")
        self.rutracker.save()
        self.source.rows = []
        topic_url = "https://rutracker.org/forum/viewtopic.php?t=6781234"
        pages[topic_url] = b'<a href="dl.php?t=6781234">download</a>'
        pages["https://rutracker.org/forum/dl.php?t=6781234"] = fixture(new=True)
        job = self.execute_job()
        self.assertEqual(job.state, "succeeded", job.detail)
        self.assertEqual(job.detail["source"], "RuTracker")
        self.assertIn((topic_url, "session=ru-cookie"), calls)
        self.assertFalse(Event.objects.filter(message__contains="ru-cookie").exists())

        calls.clear()
        lab, binding = self.add_pornolab(indexer_id=9)
        self.source.indexer = 9
        failed = self.execute_job(binding)
        self.assertEqual(failed.detail["error_code"], "SOURCE_UNRESOLVED")
        self.assertFalse(any("pornolab.net" in url for url, _ in calls))
        self.assertEqual(lab.mutations, [])

    def test_tracker_test_endpoint_topic_must_match(self):
        Tracker.objects.create(key="pornolab", fallback_enabled=True, cookie_cipher=encrypt("session=x"))
        result = self.post("trackers/pornolab/test", {"topic": str(self.topic.pk)})
        self.assertEqual(result.status_code, 400)
        self.assertIn("topic of this tracker", json.dumps(result.json()))

    def test_settings_no_longer_exposes_hosts(self):
        settings = self.web.get("/api/v1/settings").json()
        for field in ("announce_hosts", "topic_hosts", "auxiliary_hosts", "allowed_announce_domains"):
            self.assertNotIn(field, settings)
        self.assertEqual(self.web.get("/api/v1/sources/rutracker").status_code, 404)
        self.assertNotIn("indexer_id", self.web.get("/api/v1/sources/prowlarr").json())

    def test_prowlarr_indexers_include_definition(self):
        items = self.web.get("/api/v1/sources/prowlarr/indexers").json()["items"]
        self.assertEqual((items[0]["id"], items[0]["definition"]), (7, "rutracker"))

    def test_missing_tracker_row_fails_before_mutation(self):
        with patch("monitor.services.REGISTRY", {}):
            job = self.execute_job()
        self.assertEqual(job.detail["error_code"], "TRACKER_NOT_CONFIGURED")
        self.assertEqual(self.nas.mutations, [])

    def test_tracker_icon_is_cached_served_and_kept_on_failure(self):
        from monitor.icons import refresh_icons
        from monitor.models import TrackerIcon

        png = b"\x89PNG\r\n\x1a\n" + b"\x01" * 8
        self.assertEqual(self.web.get("/api/v1/trackers/rutracker/icon").status_code, 404)
        with patch("monitor.icons.download", return_value=(png, "image/png")) as download:
            self.assertEqual(refresh_icons(), 1)
            self.assertEqual(refresh_icons(), 0)  # fresh icons are not downloaded again within a day
        self.assertEqual(download.call_count, 1)
        response = self.web.get("/api/v1/trackers/rutracker/icon")
        self.assertEqual((response.status_code, response["Content-Type"]), (200, "image/png"))
        self.assertEqual(response.content, png)
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        cached = self.web.get("/api/v1/trackers/rutracker/icon", HTTP_IF_NONE_MATCH=response["ETag"])
        self.assertEqual(cached.status_code, 304)
        weak = self.web.get(
            "/api/v1/trackers/rutracker/icon", HTTP_IF_NONE_MATCH=f'"x", W/{response["ETag"]}'
        )
        self.assertEqual(weak.status_code, 304)
        TrackerIcon.objects.update(checked_at=timezone.now() - timedelta(days=2))
        failure = DomainError("NETWORK_ERROR", "offline")
        with patch("monitor.icons.download", side_effect=failure):
            self.assertEqual(refresh_icons(), 0)
        self.assertEqual(self.web.get("/api/v1/trackers/rutracker/icon").content, png)
        self.assertGreater(TrackerIcon.objects.get().checked_at, timezone.now() - timedelta(minutes=1))
        self.web.logout()
        self.assertEqual(self.web.get("/api/v1/trackers/rutracker/icon").status_code, 403)
