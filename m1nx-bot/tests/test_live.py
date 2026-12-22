import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import live


class MockServer:
    def __init__(self, responder):
        self.requests = []
        self.responder = responder
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw_body = self.rfile.read(length).decode("utf-8")
                body = json.loads(raw_body) if raw_body else None
                outer.requests.append(
                    {
                        "path": self.path,
                        "body": body,
                        "content_type": self.headers.get("Content-Type"),
                        "user_agent": self.headers.get("User-Agent"),
                        "accept": self.headers.get("Accept"),
                    }
                )
                result = outer.responder(self.path, body)
                if len(result) == 4:
                    status, headers, response_body, delay = result
                    time.sleep(delay)
                else:
                    status, headers, response_body = result
                try:
                    self.send_response(status)
                    for key, value in headers.items():
                        self.send_header(key, value)
                    self.send_header("Content-Length", str(len(response_body)))
                    self.end_headers()
                    self.wfile.write(response_body)
                except OSError:
                    pass

            def log_message(self, format, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base_url(self):
        host, port = self.server.server_address
        return "http://{}:{}".format(host, port)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def __enter__(self):
        return self.start()

    def __exit__(self, exc_type, exc, tb):
        self.stop()


def json_response(payload, status=200):
    return (
        status,
        {"Content-Type": "application/json"},
        json.dumps(payload).encode("utf-8"),
    )


class LiveClientTest(unittest.TestCase):
    API_KEY = "live-secret-api-key-123"
    KEY_NAME = "M1NX-AAAA-BBBB"

    def make_client(self, mock, timeout=20.0):
        return live.LiveClient(
            mock.base_url + "/112244.php?bot_api=1",
            self.API_KEY,
            request_timeout=timeout,
            allow_insecure_loopback=True,
        )

    def test_create_key_sends_expected_payload_and_returns_live_key(self):
        with MockServer(lambda path, body: json_response({
            "success": True,
            "key_name": "M1NX-LIVE-1",
            "expires_formatted": "2026-12-22 00:00:00",
        })) as mock:
            client = self.make_client(mock)
            result = client.create_key(self.KEY_NAME, 24.0, 1)
        self.assertEqual(result["key_name"], "M1NX-LIVE-1")
        self.assertEqual(result["expires_formatted"], "2026-12-22 00:00:00")
        self.assertEqual(len(mock.requests), 1)
        request = mock.requests[0]
        self.assertEqual(request["path"], "/112244.php?bot_api=1")
        self.assertEqual(request["content_type"], "application/json")
        self.assertEqual(
            request["body"],
            {
                "api_key": self.API_KEY,
                "action": "create",
                "key_name": self.KEY_NAME,
                "duration_hours": 24.0,
                "max_devices": 1,
            },
        )

    def test_requests_use_browser_like_user_agent_and_accept_json(self):
        with MockServer(lambda path, body: json_response({
            "success": True,
            "key_name": "M1NX-LIVE-1",
        })) as mock:
            client = self.make_client(mock)
            client.create_key(self.KEY_NAME, 24.0, 1)
        request = mock.requests[0]
        self.assertIn("Mozilla/5.0", request["user_agent"])
        self.assertNotIn("Python-urllib", request["user_agent"])
        self.assertEqual(request["accept"], "application/json")

    def test_create_key_uses_different_live_returned_name(self):
        with MockServer(lambda path, body: json_response({
            "success": True,
            "key_name": "M1NX-OTHER-2",
            "expires_formatted": "",
        })) as mock:
            client = self.make_client(mock)
            result = client.create_key(self.KEY_NAME, 24.0, 1)
        self.assertEqual(result["key_name"], "M1NX-OTHER-2")

    def test_create_key_failure_raises_without_leaking_secrets(self):
        with MockServer(lambda path, body: json_response({
            "success": False,
            "error": "nope",
        })) as mock:
            client = self.make_client(mock)
            with self.assertRaises(live.LiveError) as raised:
                client.create_key(self.KEY_NAME, 24.0, 1)
        message = str(raised.exception)
        self.assertNotIn(self.API_KEY, message)
        self.assertNotIn(self.KEY_NAME, message)

    def test_create_key_invalid_json_or_missing_key_name_raises(self):
        with MockServer(lambda path, body: (
            200,
            {"Content-Type": "application/json"},
            b"not-json",
        )) as mock:
            client = self.make_client(mock)
            with self.assertRaises(live.LiveError) as raised:
                client.create_key(self.KEY_NAME, 24.0, 1)
        self.assertNotIn(self.API_KEY, str(raised.exception))

        with MockServer(lambda path, body: json_response({
            "success": True,
        })) as mock:
            client = self.make_client(mock)
            with self.assertRaises(live.LiveError):
                client.create_key(self.KEY_NAME, 24.0, 1)

    def test_timeout_raises_live_timeout_without_retry(self):
        with MockServer(lambda path, body: (
            200,
            {"Content-Type": "application/json"},
            json.dumps({"success": True, "key_name": "M1NX-SLOW-1"}).encode("utf-8"),
            0.5,
        )) as mock:
            client = self.make_client(mock, timeout=0.2)
            with self.assertRaises(live.LiveTimeout) as raised:
                client.create_key(self.KEY_NAME, 24.0, 1)
            self.assertEqual(len(mock.requests), 1)
        self.assertNotIn(self.API_KEY, str(raised.exception))

    def test_redirect_is_refused_without_contacting_target(self):
        with MockServer(lambda path, body: json_response(
            {"success": True, "key_name": "M1NX-TARGET-1"}
        )) as target:
            with MockServer(lambda path, body: (
                302,
                {"Location": target.base_url + "/stolen"},
                b"",
            )) as redirector:
                client = live.LiveClient(
                    redirector.base_url + "/112244.php?bot_api=1",
                    self.API_KEY,
                    allow_insecure_loopback=True,
                )
                with self.assertRaises(live.LiveError) as raised:
                    client.create_key(self.KEY_NAME, 24.0, 1)
            self.assertEqual(len(target.requests), 0)
        self.assertNotIn(self.API_KEY, str(raised.exception))

    def test_delete_key_sends_expected_payload(self):
        with MockServer(lambda path, body: json_response({"success": True})) as mock:
            client = self.make_client(mock)
            result = client.delete_key(self.KEY_NAME)
        self.assertEqual(result["success"], True)
        self.assertEqual(result["deleted_key"], self.KEY_NAME)
        self.assertEqual(
            mock.requests[0]["body"],
            {
                "api_key": self.API_KEY,
                "action": "delete",
                "key_name": self.KEY_NAME,
            },
        )

    def test_delete_failure_raises_live_error(self):
        with MockServer(lambda path, body: json_response({"success": False})) as mock:
            client = self.make_client(mock)
            with self.assertRaises(live.LiveError) as raised:
                client.delete_key(self.KEY_NAME)
        self.assertNotIn(self.API_KEY, str(raised.exception))

    def test_constructor_validates_url(self):
        bad_urls = [
            "http://m1nxvip.site/112244.php?bot_api=1",
            "https://m1nxvip.site/other.php?bot_api=1",
            "https://m1nxvip.site/112244.php",
            "https://m1nxvip.site/112244.php?bot_api=0",
        ]
        for url in bad_urls:
            with self.assertRaises(live.LiveError):
                live.LiveClient(url, self.API_KEY)
        with self.assertRaises(live.LiveError):
            live.LiveClient(
                "http://example.com/112244.php?bot_api=1",
                self.API_KEY,
                allow_insecure_loopback=True,
            )
        live.LiveClient(
            "https://m1nxvip.site/112244.php?bot_api=1", self.API_KEY
        )
        live.LiveClient(
            "http://127.0.0.1:1/112244.php?bot_api=1",
            self.API_KEY,
            allow_insecure_loopback=True,
        )


if __name__ == "__main__":
    unittest.main()
