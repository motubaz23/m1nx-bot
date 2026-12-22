import base64
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import github_state


class FakeContentsClient:
    def __init__(self, remote=None):
        self.remote = remote
        self.blobs = []
        self.get_calls = 0

    def get_blob(self):
        self.get_calls += 1
        return self.remote

    def put_blob(self, blob):
        self.blobs.append(blob)
        self.remote = blob


class StateCryptoTest(unittest.TestCase):
    def test_encrypt_decrypt_round_trip_and_randomized(self):
        secret = "a" * 64
        data = b"SQLite format 3\x00example payload"
        first = github_state.encrypt_state(data, secret)
        second = github_state.encrypt_state(data, secret)
        self.assertNotEqual(first, second)
        self.assertNotIn(data, first)
        self.assertEqual(github_state.decrypt_state(first, secret), data)

    def test_wrong_key_is_refused(self):
        blob = github_state.encrypt_state(b"payload", "a" * 64)
        with self.assertRaises(github_state.StateSyncError):
            github_state.decrypt_state(blob, "b" * 64)

    def test_tampered_ciphertext_is_refused(self):
        blob = bytearray(github_state.encrypt_state(b"payload", "a" * 64))
        blob[-1] ^= 0x01
        with self.assertRaises(github_state.StateSyncError):
            github_state.decrypt_state(bytes(blob), "a" * 64)

    def test_short_secret_is_refused(self):
        with self.assertRaises(github_state.StateSyncError):
            github_state.encrypt_state(b"payload", "too-short")


def start_server(plan, keep_alive=False):
    calls = []
    protocol = "HTTP/1.1" if keep_alive else "HTTP/1.0"

    class Handler(BaseHTTPRequestHandler):
        protocol_version = protocol

        def log_message(self, fmt, *args):
            pass

        def _read_body(self):
            length = int(self.headers.get("Content-Length", "0") or 0)
            return self.rfile.read(length) if length else b""

        def _handle(self, method):
            body = self._read_body() if method == "PUT" else b""
            calls.append(
                {
                    "method": method,
                    "path": self.path,
                    "authorization": self.headers.get("Authorization"),
                    "body": body,
                    "client_address": self.client_address,
                }
            )
            if not plan:
                self.send_response(500)
                self.end_headers()
                return
            expected_method, status, response_body = plan.pop(0)
            if expected_method != method:
                self.send_response(500)
                self.end_headers()
                return
            payload = json.dumps(response_body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            self._handle("GET")

        def do_PUT(self):
            self._handle("PUT")

    server_cls = ThreadingHTTPServer if keep_alive else HTTPServer
    server = server_cls(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, calls


class GitHubContentsClientTest(unittest.TestCase):
    def test_put_blob_uses_contents_api_and_cached_sha(self):
        server, calls = start_server(
            [
                ("GET", 404, {"message": "Not Found"}),
                ("PUT", 201, {"content": {"sha": "sha-1"}}),
                ("PUT", 200, {"content": {"sha": "sha-2"}}),
            ]
        )
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        token = "github-secret-token"
        client = github_state.GitHubContentsClient(
            "motubaz23/m1nx-bot",
            "main",
            "state/bot-state.enc",
            token,
            api_base="http://127.0.0.1:{}".format(server.server_port),
            allow_insecure_loopback=True,
        )
        client.put_blob(b"one")
        client.put_blob(b"two")

        self.assertEqual(len(calls), 3)
        self.assertEqual(
            calls[0]["path"],
            "/repos/motubaz23/m1nx-bot/contents/state/bot-state.enc?ref=main",
        )
        for call in calls:
            self.assertEqual(call["authorization"], "Bearer " + token)
            self.assertNotIn(token, call["path"])
        first = json.loads(calls[1]["body"].decode("utf-8"))
        second = json.loads(calls[2]["body"].decode("utf-8"))
        self.assertEqual(base64.b64decode(first["content"]), b"one")
        self.assertEqual(first["branch"], "main")
        self.assertNotIn("sha", first)
        self.assertEqual(base64.b64decode(second["content"]), b"two")
        self.assertEqual(second["sha"], "sha-1")

    def test_client_reuses_persistent_connection(self):
        server, calls = start_server(
            [
                ("GET", 404, {"message": "Not Found"}),
                ("PUT", 201, {"content": {"sha": "sha-1"}}),
                ("PUT", 200, {"content": {"sha": "sha-2"}}),
            ],
            keep_alive=True,
        )
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        client = github_state.GitHubContentsClient(
            "motubaz23/m1nx-bot",
            "main",
            "state/bot-state.enc",
            "tok",
            api_base="http://127.0.0.1:{}".format(server.server_port),
            allow_insecure_loopback=True,
        )
        client.put_blob(b"one")
        client.put_blob(b"two")
        self.assertEqual(len(calls), 3)
        self.assertEqual(
            len({call["client_address"][1] for call in calls}),
            1,
        )
        client.close()

    def test_put_blob_conflict_aborts_without_overwrite(self):
        server, calls = start_server(
            [
                ("GET", 200, {"sha": "old-sha"}),
                ("PUT", 409, {"message": "Conflict"}),
            ]
        )
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        client = github_state.GitHubContentsClient(
            "motubaz23/m1nx-bot",
            "main",
            "state/bot-state.enc",
            "tok",
            api_base="http://127.0.0.1:{}".format(server.server_port),
            allow_insecure_loopback=True,
        )
        with self.assertRaises(github_state.StateSyncError):
            client.put_blob(b"payload")

        self.assertEqual([call["method"] for call in calls], ["GET", "PUT"])
        put = json.loads(calls[1]["body"].decode("utf-8"))
        self.assertEqual(put["sha"], "old-sha")

    def test_get_blob_decodes_content_and_caches_sha(self):
        encoded = base64.b64encode(b"remote-blob").decode("ascii")
        server, calls = start_server(
            [
                (
                    "GET",
                    200,
                    {
                        "sha": "remote-sha",
                        "encoding": "base64",
                        "content": encoded[:4] + "\n" + encoded[4:] + "\n",
                    },
                ),
                ("PUT", 200, {"content": {"sha": "new-sha"}}),
            ]
        )
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        client = github_state.GitHubContentsClient(
            "motubaz23/m1nx-bot",
            "main",
            "state/bot-state.enc",
            "tok",
            api_base="http://127.0.0.1:{}".format(server.server_port),
            allow_insecure_loopback=True,
        )
        self.assertEqual(client.get_blob(), b"remote-blob")
        client.put_blob(b"next-blob")
        self.assertEqual([call["method"] for call in calls], ["GET", "PUT"])
        put = json.loads(calls[1]["body"].decode("utf-8"))
        self.assertEqual(put["sha"], "remote-sha")

    def test_get_blob_missing_returns_none(self):
        server, calls = start_server([("GET", 404, {"message": "Not Found"})])
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        client = github_state.GitHubContentsClient(
            "motubaz23/m1nx-bot",
            "main",
            "state/bot-state.enc",
            "tok",
            api_base="http://127.0.0.1:{}".format(server.server_port),
            allow_insecure_loopback=True,
        )
        self.assertIsNone(client.get_blob())
        self.assertEqual([call["method"] for call in calls], ["GET"])

    def test_http_error_raises_generic_error_without_token(self):
        server, _ = start_server(
            [
                ("GET", 404, {"message": "Not Found"}),
                ("PUT", 500, {"message": "Server error"}),
            ]
        )
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        client = github_state.GitHubContentsClient(
            "motubaz23/m1nx-bot",
            "main",
            "state/bot-state.enc",
            "github-secret-token",
            api_base="http://127.0.0.1:{}".format(server.server_port),
            allow_insecure_loopback=True,
        )
        with self.assertRaises(github_state.StateSyncError) as ctx:
            client.put_blob(b"payload")
        self.assertNotIn("github-secret-token", str(ctx.exception))

    def test_non_https_non_loopback_base_is_refused(self):
        with self.assertRaises(github_state.StateSyncError):
            github_state.GitHubContentsClient(
                "motubaz23/m1nx-bot",
                "main",
                "state/bot-state.enc",
                "tok",
                api_base="http://example.com",
            )


class GitHubSyncingStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = os.path.join(self.tmp.name, "bot.sqlite")
        self.enc_path = os.path.join(self.tmp.name, "state", "bot-state.enc")
        os.makedirs(os.path.dirname(self.enc_path), exist_ok=True)
        self.secret = "s" * 64

    def _snapshot_rows(self, blob, table, columns):
        data = github_state.decrypt_state(blob, self.secret)
        snap_path = os.path.join(self.tmp.name, "snapshot.sqlite")
        with open(snap_path, "wb") as handle:
            handle.write(data)
        conn = sqlite3.connect(snap_path)
        try:
            return conn.execute(
                "SELECT {} FROM {}".format(", ".join(columns), table)
            ).fetchall()
        finally:
            conn.close()

    def test_fresh_store_syncs_and_reserve_persists_pending_before_live(self):
        client = FakeContentsClient()
        store = github_state.open_github_store(
            self.db_path, self.enc_path, self.secret, client
        )
        self.addCleanup(store.close)
        self.assertEqual(len(client.blobs), 1)
        self.assertNotIn(b"SQLite format 3", client.blobs[0])
        client.blobs.clear()

        self.assertTrue(store.reserve_update(77, 5, "new"))
        self.assertEqual(len(client.blobs), 0)
        store.flush()
        self.assertEqual(len(client.blobs), 1)
        rows = self._snapshot_rows(client.blobs[0], "updates", ["status"])
        self.assertEqual(rows, [("pending",)])

        self.assertFalse(store.reserve_update(77, 5, "new"))
        store.flush()
        self.assertEqual(len(client.blobs), 1)

    def test_mutations_sync_and_restore_preserves_state(self):
        client = FakeContentsClient()
        store = github_state.open_github_store(
            self.db_path, self.enc_path, self.secret, client
        )
        store.reserve_update(10, 5, "new")
        store.record_issued_key("M1NX-KEY-1", 24.0, 1, "2026", 123)
        store.mark_update_done(10)
        store.set_meta("telegram_offset", "11")
        store.record_issued_key("M1NX-KEY-2", 48.0, 2, "2026", 123)
        store.mark_key_deleted("M1NX-KEY-2")
        store.reserve_update(11, 5, "new")
        store.mark_update_unknown(11, "timeout")
        store.reserve_update(12, 5, "new")
        rows = store.recover_pending_updates()
        self.assertEqual(len(rows), 1)
        store.flush()
        final_blob = client.blobs[-1]
        store.close()

        Path(self.enc_path).write_bytes(final_blob)
        restored_db = os.path.join(self.tmp.name, "restored.sqlite")
        client2 = FakeContentsClient(remote=final_blob)
        restored = github_state.open_github_store(
            restored_db, self.enc_path, self.secret, client2
        )
        self.addCleanup(restored.close)
        self.assertEqual(client2.get_calls, 1)
        self.assertEqual(client2.blobs, [])
        self.assertEqual(restored.get_meta("telegram_offset"), "11")
        self.assertEqual(
            restored.get_issued_key("M1NX-KEY-1")["key_name"], "M1NX-KEY-1"
        )
        self.assertIsNotNone(restored.get_issued_key("M1NX-KEY-2")["deleted_at"])
        self.assertIsNone(restored.get_issued_key("M1NX-KEY-1")["deleted_at"])
        conn = sqlite3.connect(restored_db)
        try:
            statuses = dict(
                conn.execute("SELECT update_id, status FROM updates").fetchall()
            )
        finally:
            conn.close()
        self.assertEqual(statuses[10], "done")
        self.assertEqual(statuses[11], "unknown")
        self.assertEqual(statuses[12], "unknown")

    def test_corrupt_remote_state_is_refused_without_creating_db(self):
        Path(self.enc_path).write_bytes(b"corrupt")
        with self.assertRaises(github_state.StateSyncError):
            github_state.open_github_store(
                self.db_path,
                self.enc_path,
                self.secret,
                FakeContentsClient(remote=b"corrupt"),
            )
        self.assertFalse(os.path.exists(self.db_path))

    def test_local_state_without_remote_is_refused_without_creating_db(self):
        Path(self.enc_path).write_bytes(b"local-only")
        with self.assertRaises(github_state.StateSyncError):
            github_state.open_github_store(
                self.db_path, self.enc_path, self.secret, FakeContentsClient()
            )
        self.assertFalse(os.path.exists(self.db_path))

    def test_remote_state_overrides_stale_local_cache(self):
        client = FakeContentsClient()
        store = github_state.open_github_store(
            self.db_path, self.enc_path, self.secret, client
        )
        store.record_issued_key("M1NX-REMOTE-1", 24.0, 1, "2026", 123)
        store.flush()
        remote_blob = client.blobs[-1]
        store.close()

        stale_db = os.path.join(self.tmp.name, "stale.sqlite")
        stale_enc = os.path.join(self.tmp.name, "stale", "bot-state.enc")
        os.makedirs(os.path.dirname(stale_enc), exist_ok=True)
        stale_client = FakeContentsClient()
        stale = github_state.open_github_store(
            stale_db, stale_enc, self.secret, stale_client
        )
        stale_blob = stale_client.blobs[-1]
        stale.close()
        Path(self.enc_path).write_bytes(stale_blob)
        os.remove(self.db_path)

        restored_client = FakeContentsClient(remote=remote_blob)
        restored = github_state.open_github_store(
            self.db_path, self.enc_path, self.secret, restored_client
        )
        self.addCleanup(restored.close)
        self.assertIsNotNone(restored.get_issued_key("M1NX-REMOTE-1"))
        self.assertEqual(restored_client.blobs, [])


class EnvironmentConfigTest(unittest.TestCase):
    def test_open_from_env_uses_expected_paths_and_client(self):
        env = {
            "GITHUB_REPOSITORY": "motubaz23/m1nx-bot",
            "GITHUB_TOKEN": "token-value",
            "GITHUB_BRANCH": "main",
            "STATE_ENCRYPTION_KEY": "k" * 64,
        }
        fake_client = object()
        fake_store = object()
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch.object(
                github_state, "GitHubContentsClient", return_value=fake_client
            ) as client_cls:
                with mock.patch.object(
                    github_state, "open_github_store", return_value=fake_store
                ) as open_fn:
                    result = github_state.open_github_store_from_env(
                        "/tmp/data/bot.sqlite", "/tmp/workspace"
                    )
        self.assertIs(result, fake_store)
        client_cls.assert_called_once_with(
            "motubaz23/m1nx-bot",
            "main",
            "state/bot-state.enc",
            "token-value",
        )
        open_fn.assert_called_once_with(
            "/tmp/data/bot.sqlite",
            "/tmp/workspace/state/bot-state.enc",
            "k" * 64,
            fake_client,
        )

    def test_open_from_env_refuses_missing_settings(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(github_state.StateSyncError):
                github_state.open_github_store_from_env(
                    "/tmp/data/bot.sqlite", "/tmp/workspace"
                )


if __name__ == "__main__":
    unittest.main()
