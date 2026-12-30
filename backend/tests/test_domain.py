from django.test import SimpleTestCase

from monitor.engine import layout_diff, path_key
from monitor.identity import DomainError, classify_trackers
from monitor.metadata import parse_torrent, verify_announces
from monitor.trackers import TopicRef, Trackers, TrackerSettings
from monitor.trackers.pornolab import PORNOLAB
from monitor.trackers.rutracker import RUTRACKER
from tests.fixtures import OTHER_TOPIC, PORNOLAB_TOPIC, PORNOLAB_TRACKER, TOPIC, TRACKER, fixture

RU = TrackerSettings.build(RUTRACKER)
PL = TrackerSettings.build(PORNOLAB)


def ru(announce=(), auxiliary=()):
    return TrackerSettings.build(RUTRACKER, announce_hosts=announce, auxiliary_hosts=auxiliary)


def classify(items, tracker=RU):
    return classify_trackers(items, tracker.announce_domains, tracker.definition.unregistered_messages)


class DomainTests(SimpleTestCase):
    def test_rutracker_topic_parse_exact(self):
        parse = RU.parse
        self.assertEqual(parse(TOPIC + "&x=y#fragment"), "6781234")
        self.assertEqual(parse(OTHER_TOPIC), "67812349")
        self.assertEqual(parse("https://rutracker.org/forum/viewtopic.php?t=123&foo=1"), "123")
        self.assertEqual(parse("https://rutracker.org/forum/viewtopic.php?t=000123"), "123")
        for mirror in ("www.rutracker.org", "rutracker.net", "rutracker.nl"):
            self.assertEqual(parse(TOPIC.replace("rutracker.org", mirror)), "6781234")
        for bad in (
            TOPIC.replace("rutracker.org", "rutracker.org.example"),
            TOPIC + "&t=1",
            TOPIC.replace("rutracker.org", "rutracker.org:8443"),
            TOPIC.replace("https://", "https://user@"),
            TOPIC.replace("/forum/viewtopic.php", "/forum/dl.php"),
            "https://rutracker.org/forum/viewtopic.php?t=0",
            None,
        ):
            with self.subTest(url=bad):
                self.assertIsNone(parse(bad))
        configured = Trackers([RU])
        self.assertEqual(configured.refs(f"Topic ({TOPIC})."), {TopicRef("rutracker", "6781234")})
        self.assertEqual(
            configured.refs(TOPIC + " " + OTHER_TOPIC),
            {TopicRef("rutracker", "6781234"), TopicRef("rutracker", "67812349")},
        )

    def test_pornolab_topic_parse_and_canonical_url(self):
        self.assertEqual(PL.parse("https://pornolab.net/forum/viewtopic.php?t=42"), "42")
        self.assertEqual(PORNOLAB.topic_url("42"), "https://pornolab.net/forum/viewtopic.php?t=42")
        self.assertIsNone(PL.parse(TOPIC))
        self.assertIsNone(RU.parse(PORNOLAB_TOPIC))

    def test_refs_distinguish_trackers_with_same_id(self):
        comment = "https://rutracker.org/forum/viewtopic.php?t=5 https://pornolab.net/forum/viewtopic.php?t=5"
        self.assertEqual(
            Trackers([RU, PL]).refs(comment), {TopicRef("rutracker", "5"), TopicRef("pornolab", "5")}
        )
        self.assertEqual(Trackers([RU]).refs(comment), {TopicRef("rutracker", "5")})
        with self.assertRaises(DomainError) as missing:
            Trackers([RU]).get("pornolab")
        self.assertEqual(missing.exception.code, "TRACKER_NOT_CONFIGURED")

    def test_classify_uses_only_given_tracker_domains(self):
        item = {"url": "http://bt.t-ru.org/ann", "status": 4, "msg": "Torrent not registered"}
        self.assertEqual(classify([item], PL), "unknown")
        self.assertEqual(classify([item], RU), "not_registered")
        own = {"url": PORNOLAB_TRACKER, "status": 4, "msg": "Torrent not registered"}
        self.assertEqual(classify([own], PL), "not_registered")
        self.assertEqual(classify([own], RU), "unknown")

    def test_verify_announces_rejects_other_tracker(self):
        pornolab = parse_torrent(fixture(comment=PORNOLAB_TOPIC, announce=PORNOLAB_TRACKER))
        verify_announces(pornolab, PL)
        with self.assertRaises(DomainError) as rejected:
            verify_announces(pornolab, RU)
        self.assertEqual(rejected.exception.code, "TRACKER_MISMATCH")
        self.assertIn("unapproved tracker", str(rejected.exception))
        only_auxiliary = parse_torrent(
            fixture(announce=None, announce_list=[[b"http://retracker.local/announce"]])
        )
        with self.assertRaises(DomainError) as missing:
            verify_announces(only_auxiliary, PL)
        self.assertIn("no tracker from the allowed PornoLab domains", str(missing.exception))

    def test_download_links_same_origin_only(self):
        page_url = "https://rutracker.org/forum/viewtopic.php?t=5"
        page = (
            b'<a href="dl.php?t=5">ok</a>'
            b'<a href="https://evil.example/forum/dl.php?t=5">foreign</a>'
            b'<a href="dl.php?t=6">other</a>'
            b'<a href="https://user@rutracker.org/forum/dl.php?t=5">userinfo</a>'
            b'<a href="/forum/viewtopic.php?t=5">topic</a>'
        )
        self.assertEqual(
            RUTRACKER.download_links(page, page_url, "5"), {"https://rutracker.org/forum/dl.php?t=5"}
        )

    def test_tracker_classification(self):
        not_registered = {"url": TRACKER, "status": 4, "msg": " Not registered. "}
        self.assertEqual(classify([not_registered]), "not_registered")
        self.assertEqual(classify([not_registered, {"url": TRACKER, "status": 2}]), "mixed")
        self.assertEqual(classify([{**not_registered, "msg": "User not registered"}]), "unreachable")
        # qBittorrent 5.x reports a tracker failure reply as status 5 and an unreachable endpoint as 6.
        self.assertEqual(
            classify([{**not_registered, "status": 5, "msg": "Torrent not registered"}]),
            "not_registered",
        )
        self.assertEqual(classify([{**not_registered, "status": 6, "msg": "timed out"}]), "unreachable")
        self.assertEqual(classify([{**not_registered, "url": "https://not-t-ru.org/ann"}]), "unknown")

    def test_metadata_hash_and_diff(self):
        original = parse_torrent(fixture())
        updated = parse_torrent(fixture(new=True))
        self.assertNotEqual(original.hash, updated.hash)
        self.assertEqual(original.hash, parse_torrent(fixture(comment=OTHER_TOPIC)).hash)
        self.assertEqual(
            layout_diff({path: {"size": size} for path, size in original.files.items()}, updated)["added"],
            ["Archive/notes.txt"],
        )
        verify_announces(updated, RU)
        self.assertNotEqual(path_key("/data/A"), path_key("/data/a"))
        self.assertEqual(path_key("C:\\Data\\A"), path_key("c:\\data\\a"))

    def test_tracker_domains_in_multiple_announce_tiers(self):
        extra = ru(["tracker.example"])
        urls = [
            "http://BT2.T-RU.ORG.:2710/ann?passkey=test",
            "udp://bt4.t-ru.org:8080/announce",
            "https://bt3.tracker.example/ann",
        ]
        metadata = parse_torrent(fixture(announce_list=[[urls[0].encode()], [u.encode() for u in urls[1:]]]))
        self.assertEqual(metadata.announces, (TRACKER, *urls))
        verify_announces(metadata, extra)
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(classify([{"url": url, "status": 2}], extra), "working")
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
                self.assertEqual(classify([tracker]), "unknown")
                with self.assertRaises(DomainError) as rejected:
                    verify_announces(parse_torrent(fixture(announce_list=[[url.encode()]])), RU)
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
        verify_announces(metadata, RU)
        retracker = {"url": urls[4].decode(), "status": 4, "msg": "Connection refused"}
        not_registered = {"url": urls[3].decode(), "status": 4, "msg": "Torrent not registered"}
        self.assertEqual(classify([not_registered, retracker]), "not_registered")
        self.assertEqual(classify([{"url": urls[1].decode(), "status": 1}, retracker]), "unknown")

    def test_auxiliary_trackers_alone_or_unknown_hosts_are_rejected(self):
        retracker = [[b"http://retracker.local/announce"]]
        only_auxiliary = parse_torrent(fixture(announce=None, announce_list=retracker))
        self.assertEqual(only_auxiliary.announces, ("http://retracker.local/announce",))
        with self.assertRaises(DomainError) as missing:
            verify_announces(only_auxiliary, RU)
        self.assertIn("no tracker from the allowed RuTracker domains", str(missing.exception))
        foreign = parse_torrent(fixture(announce_list=[[b"udp://open.tracker.example:6969/announce"]]))
        with self.assertRaises(DomainError) as rejected:
            verify_announces(foreign, RU)
        self.assertIn("open.tracker.example", str(rejected.exception))
        verify_announces(foreign, ru(auxiliary=["tracker.example"]))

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
