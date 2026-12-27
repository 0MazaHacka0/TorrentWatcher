from django.test import SimpleTestCase

from monitor.engine import layout_diff, path_key
from monitor.identity import DomainError, classify_trackers, comment_topics, parse_topic
from monitor.metadata import parse_torrent, verify_announces
from tests.fixtures import OTHER_TOPIC, TOPIC, TRACKER, fixture


class DomainTests(SimpleTestCase):
    def test_exact_topic(self):
        self.assertEqual(parse_topic(TOPIC + "&x=y#fragment"), "6781234")
        self.assertEqual(parse_topic(OTHER_TOPIC), "67812349")
        self.assertIsNone(parse_topic(TOPIC.replace("rutracker.org", "rutracker.org.example")))
        self.assertIsNone(parse_topic(TOPIC + "&t=1"))
        self.assertEqual(comment_topics(f"Topic ({TOPIC})."), {"6781234"})
        self.assertEqual(comment_topics(TOPIC + " " + OTHER_TOPIC), {"6781234", "67812349"})

    def test_tracker_classification(self):
        not_registered = {"url": TRACKER, "status": 4, "msg": " Not registered. "}
        self.assertEqual(classify_trackers([not_registered]), "not_registered")
        self.assertEqual(classify_trackers([not_registered, {"url": TRACKER, "status": 2}]), "mixed")
        self.assertEqual(classify_trackers([{**not_registered, "msg": "User not registered"}]), "unreachable")
        # qBittorrent 5.x reports a tracker failure reply as status 5 and an unreachable endpoint as 6.
        self.assertEqual(
            classify_trackers([{**not_registered, "status": 5, "msg": "Torrent not registered"}]),
            "not_registered",
        )
        self.assertEqual(
            classify_trackers([{**not_registered, "status": 6, "msg": "timed out"}]), "unreachable"
        )
        self.assertEqual(
            classify_trackers([{**not_registered, "url": "https://not-t-ru.org/ann"}]), "unknown"
        )

    def test_metadata_hash_and_diff(self):
        original = parse_torrent(fixture())
        updated = parse_torrent(fixture(new=True))
        self.assertNotEqual(original.hash, updated.hash)
        self.assertEqual(original.hash, parse_torrent(fixture(comment=OTHER_TOPIC)).hash)
        self.assertEqual(
            layout_diff({path: {"size": size} for path, size in original.files.items()}, updated)["added"],
            ["Archive/notes.txt"],
        )
        verify_announces(updated, [])
        self.assertNotEqual(path_key("/data/A"), path_key("/data/a"))
        self.assertEqual(path_key("C:\\Data\\A"), path_key("c:\\data\\a"))

    def test_tracker_domains_in_multiple_announce_tiers(self):
        extra = "tracker.example"
        urls = [
            "http://BT2.T-RU.ORG.:2710/ann?passkey=test",
            "udp://bt4.t-ru.org:8080/announce",
            "https://bt3.tracker.example/ann",
        ]
        metadata = parse_torrent(fixture(announce_list=[[urls[0].encode()], [u.encode() for u in urls[1:]]]))
        self.assertEqual(metadata.announces, (TRACKER, *urls))
        verify_announces(metadata, [extra])
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(classify_trackers([{"url": url, "status": 2}], [extra]), "working")
        for url in (
            "https://bt2.t-ru.org.example/ann",
            "https://evil-t-ru.org/ann",
            "https://[broken",
            "https://name@bt2.t-ru.org/ann",
            "file://bt2.t-ru.org/ann",
            "https://bt2.t-ru.org:bad/ann",
        ):
            with self.subTest(url=url):
                tracker = {"url": url, "status": 4, "msg": "Not registered"}
                self.assertEqual(classify_trackers([tracker]), "unknown")
                with self.assertRaises(DomainError) as rejected:
                    verify_announces(parse_torrent(fixture(announce_list=[[url.encode()]])), [])
                self.assertEqual(rejected.exception.code, "TRACKER_MISMATCH")

    def test_rutracker_file_with_several_bt_hosts_and_retracker(self):
        """RuTracker files mix bt, bt2..bt4.t-ru.org and always add the LAN retracker.local."""
        urls = [
            b"http://bt.t-ru.org/ann?pk=0123456789abcdef",
            b"http://bt2.t-ru.org/ann?pk=0123456789abcdef",
            b"http://bt3.t-ru.org/ann?pk=0123456789abcdef",
            b"http://bt4.t-ru.org/ann?pk=0123456789abcdef",
            b"http://retracker.local/announce",
        ]
        metadata = parse_torrent(fixture(announce_list=[[urls[0]], urls[1:4], [urls[4]]]))
        verify_announces(metadata, [])
        retracker = {"url": urls[4].decode(), "status": 4, "msg": "Connection refused"}
        not_registered = {"url": urls[3].decode(), "status": 4, "msg": "Torrent not registered"}
        self.assertEqual(classify_trackers([not_registered, retracker]), "not_registered")
        self.assertEqual(classify_trackers([{"url": urls[1].decode(), "status": 1}, retracker]), "unknown")

    def test_auxiliary_trackers_alone_or_unknown_hosts_are_rejected(self):
        retracker = [[b"http://retracker.local/announce"]]
        only_auxiliary = parse_torrent(fixture(announce=None, announce_list=retracker))
        self.assertEqual(only_auxiliary.announces, ("http://retracker.local/announce",))
        with self.assertRaises(DomainError) as missing:
            verify_announces(only_auxiliary, [])
        self.assertIn("no tracker from the allowed RuTracker domains", str(missing.exception))
        foreign = parse_torrent(fixture(announce_list=[[b"udp://open.tracker.example:6969/announce"]]))
        with self.assertRaises(DomainError) as rejected:
            verify_announces(foreign, [])
        self.assertIn("open.tracker.example", str(rejected.exception))
        verify_announces(foreign, [], ["tracker.example"])

    def test_invalid_torrents(self):
        for payload in (
            b"<html>Sign in</html>",
            fixture(files=[(b"..", 16384)]),
            fixture(files=[(b"c:/test", 16384)]),
            fixture(files=[(b"AA", 16384), (b"aa", 16384)]),
            fixture(changes={b"meta version": 2}),
        ):
            with self.subTest(payload=payload[:50]), self.assertRaises(DomainError):
                parse_torrent(payload)


class EndpointSerializerTests(SimpleTestCase):
    def test_docker_service_names_are_accepted(self):
        from monitor.serializers import ClientSerializer, ProwlarrSerializer

        client = ClientSerializer(data={"base_url": "http://qbittorrent:8080/"}, partial=True)
        self.assertTrue(client.is_valid(), client.errors)
        self.assertEqual(client.validated_data["base_url"], "http://qbittorrent:8080")
        prowlarr = ProwlarrSerializer(data={"base_url": "http://prowlarr:9696"}, partial=True)
        self.assertTrue(prowlarr.is_valid(), prowlarr.errors)
        self.assertEqual(prowlarr.validated_data["base_url"], "http://prowlarr:9696")

    def test_unsafe_endpoints_are_rejected(self):
        from monitor.serializers import ClientSerializer

        for url in (
            "ftp://qbittorrent:8080",
            "http://user:pass@qbittorrent",
            "http://qbittorrent/?a=1",
            "qbittorrent",
        ):
            with self.subTest(url=url):
                self.assertFalse(ClientSerializer(data={"base_url": url}, partial=True).is_valid())


class QBittorrentLoginTests(SimpleTestCase):
    def connect(self, fake, password=None):
        from types import SimpleNamespace

        from monitor.adapters import QBittorrent
        from monitor.security import encrypt
        from tests.fixtures import service

        with service(fake.respond) as url:
            config = SimpleNamespace(
                pk="fake-client",
                base_url=url + "/qbt",
                username=fake.username,
                password_cipher=encrypt(password or fake.password),
                timeout=5,
                tls_verify=True,
            )
            with QBittorrent(config) as client:
                return client.version

    def test_login_with_ok_body_and_with_no_content(self):
        from tests.fixtures import FakeQB

        for no_content in (False, True):
            with self.subTest(no_content=no_content):
                fake = FakeQB()
                fake.login_no_content = no_content
                self.assertEqual(self.connect(fake), "v5.1.2")

    def test_wrong_password_is_rejected(self):
        from tests.fixtures import FakeQB

        with self.assertRaises(DomainError) as caught:
            self.connect(FakeQB(), password="wrong")
        self.assertEqual(caught.exception.code, "AUTH_ERROR")

    def test_network_error_names_service_and_reason(self):
        from types import SimpleNamespace

        from monitor.adapters import QBittorrent
        from monitor.security import encrypt

        config = SimpleNamespace(
            pk="fake-client",
            name="Remote NAS",
            base_url="http://127.0.0.1:9",
            username="user",
            password_cipher=encrypt("fake-secret"),
            timeout=2,
            tls_verify=True,
        )
        with self.assertRaises(DomainError) as caught, QBittorrent(config):
            pass
        self.assertEqual(caught.exception.code, "NETWORK_ERROR")
        self.assertEqual(
            str(caught.exception),
            "Could not communicate with qBittorrent Remote NAS: the connection was refused.",
        )
