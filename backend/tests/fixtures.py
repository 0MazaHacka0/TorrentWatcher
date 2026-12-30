import json
from contextlib import contextmanager
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import parse_qs, urlsplit

from monitor.metadata import parse_torrent

TOPIC = "https://rutracker.org/forum/viewtopic.php?t=6781234"
OTHER_TOPIC = "https://rutracker.org/forum/viewtopic.php?t=67812349"
TRACKER = "https://bt1.t-ru.org/ann"
# Synthetic PornoLab-shaped values; no real tracker data or passkeys.
PORNOLAB_TOPIC = "https://pornolab.net/forum/viewtopic.php?t=6781234"
PORNOLAB_TRACKER = "https://bt.pornolab.net/ann"


def bencode(value):
    if isinstance(value, bytes):
        return str(len(value)).encode() + b":" + value
    if isinstance(value, int):
        return b"i" + str(value).encode() + b"e"
    if isinstance(value, list):
        return b"l" + b"".join(map(bencode, value)) + b"e"
    return b"d" + b"".join(bencode(key) + bencode(value[key]) for key in sorted(value)) + b"e"


def fixture(
    *,
    new=False,
    comment=TOPIC,
    name=b"Archive",
    files=None,
    changes=None,
    announce_list=None,
    announce=TRACKER,
):
    paths = files or [(b"sample.iso", 16384)] + ([(b"notes.txt", 75)] if new else [])
    info = {
        b"name": name,
        b"piece length": 16384,
        b"pieces": b"x" * (20 * ((sum(length for _, length in paths) + 16383) // 16384)),
        b"files": [{b"path": [file], b"length": length} for file, length in paths],
    }
    info.update(changes or {})
    metadata = {b"info": info, b"comment": comment.encode()}
    if announce is not None:
        metadata[b"announce"] = announce.encode()
    if announce_list is not None:
        metadata[b"announce-list"] = announce_list
    return bencode(metadata)


@contextmanager
def service(respond):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.dispatch()

        def do_POST(self):  # noqa: N802
            self.dispatch()

        def dispatch(self):
            message = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            status, headers, body = respond(self.command, self.path, self.headers, message)
            if not isinstance(body, bytes):
                body = json.dumps(body).encode()
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield "http://127.0.0.1:" + str(server.server_port)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


class FakeQB:
    def __init__(
        self,
        version=5,
        path="/data/isos",
        category="linux",
        tags="iso, watch",
        status="unregistered",
        files=None,
        existing=None,
    ):
        self.version = version
        self.status = status
        self.path, self.category, self.tags = path, category, tags
        self.export = True
        self.bad_recheck = False
        self.add_failure = False
        self.ignored_add = False
        self.extra_trackers = []
        self.tracker_url = TRACKER
        self.login_no_content = False
        self.category_path = ""
        self.mutations = []
        self.rows = {}
        self.torrents = {}
        self.progress = {}
        self.checking = {}
        self.recheck_files: dict[str, float] = {}
        self.file_progress: dict[str, dict[str, float]] = {}
        self.priorities: dict[tuple[str, str], int] = {}
        self.username, self.password = f"qb{version}", f"fake-secret-{version}"
        self.old = self.add_existing(fixture(files=files, **(existing or {})))

    def add_existing(self, data, state="uploading"):
        metadata = parse_torrent(data)
        self.torrents[metadata.hash] = data
        self.rows[metadata.hash] = {
            "hash": metadata.hash,
            "name": metadata.name,
            "save_path": self.path,
            "content_path": self.path + "/" + metadata.name,
            "category": self.category,
            "tags": self.tags,
            "auto_tmm": False,
            "state": state,
            "progress": 1 if state == "uploading" else 0,
        }
        self.progress[metadata.hash] = self.rows[metadata.hash]["progress"]
        return metadata

    def complete(self, hash_, state="uploading"):
        """Simulate the operator finishing the torrent in qBittorrent."""
        self.rows[hash_].update({"state": state, "progress": 1})
        self.progress[hash_] = 1
        self.file_progress.pop(hash_, None)

    def payload(self, headers, message):
        body = (
            b"Content-Type: " + headers["Content-Type"].encode() + b"\r\nMIME-Version: 1.0\r\n\r\n" + message
        )
        parsed = BytesParser(policy=policy.default).parsebytes(body)
        return {
            item.get_param("name", header="content-disposition"): item.get_payload(decode=True)
            for item in parsed.iter_parts()
        }

    def respond(self, method, address, headers, message):
        parsed = urlsplit(address)
        action = parsed.path.removeprefix("/qbt").removeprefix("/api/v2/")
        query = parse_qs(parsed.query)
        if action == "auth/login":
            fields = parse_qs(message.decode())
            if fields.get("username") == [self.username] and fields.get("password") == [self.password]:
                cookie = {"Set-Cookie": "SID=fake-session; Path=/"}
                return (204, cookie, b"") if self.login_no_content else (200, cookie, b"Ok.")
            return 200, {}, b"Fails."
        if headers.get("Cookie") != "SID=fake-session":
            return 403, {}, b""
        if action == "app/version":
            return 200, {}, b"v5.1.2" if self.version == 5 else b"v4.6.7"
        if action == "app/webapiVersion":
            return 200, {}, b"2.11.4" if self.version == 5 else b"2.8.19"
        if action == "app/preferences":
            return 200, {}, {"temp_path_enabled": False, "incomplete_files_ext": False, "max_ratio_act": 0}
        if action == "torrents/info":
            selected = query["hashes"][0].split("|") if query.get("hashes") else list(self.rows)
            result = []
            for hash_ in selected:
                if hash_ not in self.rows:
                    continue
                if self.checking.get(hash_) == 1:
                    self.checking[hash_] = 0
                    result.append({**self.rows[hash_], "state": "checkingDL"})
                else:
                    result.append(self.rows[hash_].copy())
            return 200, {}, result
        key = (query.get("hash") or [""])[0]
        if action == "torrents/properties":
            return 200, {}, {"comment": parse_torrent(self.torrents[key]).comment}
        if action == "torrents/trackers":
            code, message = {
                "unregistered": (4, "Torrent not registered"),
                "timeout": (4, "Connection timeout"),
                "working": (2, ""),
            }[self.status]
            return 200, {}, [{"url": self.tracker_url, "status": code, "msg": message}, *self.extra_trackers]
        if action == "torrents/files":
            return (
                200,
                {},
                [
                    {
                        "name": name,
                        "size": length,
                        "priority": self.priorities.get((key, name), 1),
                        "progress": self.file_progress.get(key, {}).get(name, self.progress[key]),
                    }
                    for name, length in parse_torrent(self.torrents[key]).files.items()
                ],
            )
        if action == "torrents/export":
            return (200, {}, self.torrents[key]) if self.export else (404, {}, b"")
        if action == "torrents/add":
            parts = self.payload(headers, message)
            self.mutations.append(("add", parts))
            if not self.ignored_add:
                assert parts["stopped" if self.version == 5 else "paused"] == b"true"
                torrent = self.add_existing(
                    parts["torrents"], "stoppedDL" if self.version == 5 else "pausedDL"
                )
                auto_tmm = parts["autoTMM"] == b"true"
                # AutoTMM ignores savepath and uses the category path, like qBittorrent.
                save_path = (self.category_path or self.path) if auto_tmm else parts["savepath"].decode()
                self.rows[torrent.hash].update(
                    {
                        "save_path": save_path,
                        "category": parts["category"].decode(),
                        "tags": parts["tags"].decode(),
                        "auto_tmm": auto_tmm,
                    }
                )
                if auto_tmm:
                    self.rows[torrent.hash]["content_path"] = save_path + "/" + torrent.name
            return (503, {}, b"") if self.add_failure else (200, {}, b"Ok.")
        fields = parse_qs(message.decode())
        hash_ = fields.get("hashes", [""])[0]
        op = action.removeprefix("torrents/")
        if hash_ and method == "POST":
            self.mutations.append((op, fields))
            if op in {"stop", "pause"}:
                self.rows[hash_]["state"] = "stoppedUP" if self.version == 5 else "pausedUP"
            elif op == "recheck":
                self.checking[hash_] = 1
                files = parse_torrent(self.torrents[hash_]).files
                base = 0 if self.bad_recheck else 1
                self.file_progress[hash_] = {name: self.recheck_files.get(name, base) for name in files}
                total = sum(files.values())
                self.progress[hash_] = (
                    sum(files[name] * value for name, value in self.file_progress[hash_].items()) / total
                    if total
                    else base
                )
                self.rows[hash_]["progress"] = self.progress[hash_]
            elif op in {"start", "resume"}:
                self.rows[hash_]["state"] = "uploading" if self.progress[hash_] >= 1 else "downloading"
            elif op == "delete":
                assert fields["deleteFiles"] == ["false"]
                del self.rows[hash_]
            return 200, {}, b""
        return 404, {}, b""


class FakeProwlarr:
    def __init__(self, rows=None, indexer=7):
        self.base = ""
        self.rows = rows if rows is not None else [(TOPIC, fixture(new=True))]
        self.indexer = indexer
        self.requests = []
        self.searched: list[str] = []
        self.publish_date = "2026-12-10T08:00:00Z"

    def respond(self, method, address, headers, message):
        parsed = urlsplit(address)
        assert headers.get("X-Api-Key") == "fake-prowlarr-key"
        self.requests.append(parsed.path)
        if parsed.path == "/arr/api/v1/indexer":
            return (
                200,
                {},
                [
                    {
                        "id": 7,
                        "name": "RuTracker",
                        "enable": True,
                        "protocol": "torrent",
                        "definitionName": "rutracker",
                    }
                ],
            )
        if parsed.path == "/arr/api/v1/search":
            self.searched.extend(parse_qs(parsed.query)["indexerIds"])
            assert parse_qs(parsed.query)["indexerIds"] == [str(self.indexer)]
            return (
                200,
                {},
                [
                    {
                        "indexerId": self.indexer,
                        "infoUrl": url,
                        "downloadUrl": self.base + f"/{self.indexer}/download?link={offset}",
                        "publishDate": self.publish_date,
                    }
                    for offset, (url, _) in enumerate(self.rows)
                ],
            )
        if parsed.path == f"/arr/{self.indexer}/download":
            offset = int(parse_qs(parsed.query)["link"][0])
            return 200, {}, self.rows[offset][1]
        return 404, {}, b""
