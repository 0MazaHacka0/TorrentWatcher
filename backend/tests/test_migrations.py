from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

BEFORE = [("monitor", "0006_globalconfig_auto_layout_changes")]
AFTER = [("monitor", "0009_tracker_cleanup")]


class TrackerMigrationTests(TransactionTestCase):
    """0006 -> 0009: the global RuTracker configuration moves into a Tracker row."""

    def migrate(self, target):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(target)
        return MigrationExecutor(connection).loader.project_state(target).apps

    def setUp(self):
        self.old = self.migrate(BEFORE)

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def seed(self):
        apps = self.old
        apps.get_model("monitor", "GlobalConfig").objects.create(
            topic_hosts=["rutracker.net", "mirror.example"],
            announce_hosts=["t-ru.org", "tracker.example"],
            auxiliary_hosts=["retracker.example"],
        )
        apps.get_model("monitor", "Prowlarr").objects.create(indexer_id=7)
        apps.get_model("monitor", "Fallback").objects.create(
            host="rutracker.net", cookie_cipher=b"x", enabled=True
        )
        topic = apps.get_model("monitor", "Topic")
        for value in ("1", "2"):
            topic.objects.create(
                external_id=value, url="https://rutracker.org/forum/viewtopic.php?t=" + value
            )

    def test_upgrade_moves_rutracker_settings(self):
        self.seed()
        apps = self.migrate(AFTER)
        tracker = apps.get_model("monitor", "Tracker").objects.get()
        self.assertEqual(tracker.key, "rutracker")
        self.assertEqual(tracker.indexer_id, 7)
        self.assertEqual(tracker.fallback_host, "rutracker.net")
        self.assertTrue(tracker.fallback_enabled)
        self.assertEqual(bytes(tracker.cookie_cipher), b"x")
        self.assertEqual(tracker.topic_hosts, ["mirror.example"])
        self.assertEqual(tracker.announce_hosts, ["tracker.example"])
        self.assertEqual(tracker.auxiliary_hosts, ["retracker.example"])
        topics = apps.get_model("monitor", "Topic").objects.all()
        self.assertEqual(
            sorted(topics.values_list("tracker_id", "external_id")), [("rutracker", "1"), ("rutracker", "2")]
        )

    def test_empty_database_creates_no_tracker(self):
        apps = self.migrate(AFTER)
        self.assertEqual(apps.get_model("monitor", "Tracker").objects.count(), 0)

    def test_reverse_restores_settings(self):
        self.seed()
        self.migrate(AFTER)
        apps = self.migrate(BEFORE)
        self.assertEqual(apps.get_model("monitor", "Prowlarr").objects.get().indexer_id, 7)
        fallback = apps.get_model("monitor", "Fallback").objects.get()
        self.assertEqual(
            (fallback.host, bytes(fallback.cookie_cipher), fallback.enabled), ("rutracker.net", b"x", True)
        )
        self.assertEqual(
            apps.get_model("monitor", "GlobalConfig").objects.get().topic_hosts, ["mirror.example"]
        )

    def test_reverse_refuses_non_rutracker_topics(self):
        apps = self.migrate(AFTER)
        tracker = apps.get_model("monitor", "Tracker").objects.create(key="pornolab")
        apps.get_model("monitor", "Topic").objects.create(
            tracker=tracker, external_id="5", url="https://pornolab.net/forum/viewtopic.php?t=5"
        )
        with self.assertRaisesMessage(RuntimeError, "Remove non-RuTracker topics before downgrading."):
            self.migrate(BEFORE)
