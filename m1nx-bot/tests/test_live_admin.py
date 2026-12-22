import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import live
import live_admin


class MockServer:
    def __init__(self, responder):
        self.requests = []
        self.responder = responder
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self._handle("GET", None)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode("utf-8") if length else ""
                fields = (
                    {k: v[-1] for k, v in urllib.parse.parse_qs(raw).items()}
                    if raw
                    else None
                )
                self._handle("POST", fields)

            def _handle(self, method, fields):
                outer.requests.append(
                    {
                        "method": method,
                        "path": self.path,
                        "fields": fields,
                        "cookie": self.headers.get("Cookie"),
                    }
                )
                result = outer.responder(method, self.path, fields)
                if len(result) == 4:
                    status, headers, body, delay = result
                    time.sleep(delay)
                else:
                    status, headers, body = result
                try:
                    self.send_response(status)
                    for key, value in headers.items():
                        self.send_header(key, value)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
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

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


PAGE = """
<table><tbody>
<tr>
<td><code>M1NX-AAAA-BBBB</code></td>
<td><form method="POST">
<input type="hidden" name="key_id" value="77">
<input type="number" name="renew_hours" value="24">
<button type="submit" name="renew_key" value="1">+Add</button>
</form></td>
<td><form method="POST">
<input type="hidden" name="key_id" value="77">
<button type="submit" name="toggle_key" value="1">Disable</button>
<button type="submit" name="reset_device" value="1">Reset Dev</button>
<button type="submit" name="delete_key" value="1">Delete</button>
</form></td>
</tr>
</tbody></table>
"""


def html(body):
    return 200, {"Content-Type": "text/html"}, body.encode("utf-8")


class LiveAdminClientTest(unittest.TestCase):
    PASSWORD = "live-admin-secret"

    def make_client(self, mock, timeout=20.0):
        return live_admin.LiveAdminClient(
            mock.base_url + "/112244.php",
            self.PASSWORD,
            request_timeout=timeout,
            allow_insecure_loopback=True,
        )

    def test_renew_reset_toggle_delete_post_expected_fields(self):
        def responder(method, path, fields):
            if method == "POST" and fields and fields.get("admin_login") == "1":
                return (
                    200,
                    {
                        "Content-Type": "text/html",
                        "Set-Cookie": "PHPSESSID=abc; Path=/",
                    },
                    b"ok",
                )
            if method == "GET":
                return html(PAGE)
            return html("ok")

        with MockServer(responder) as mock:
            client = self.make_client(mock)
            self.assertTrue(client.renew_key("M1NX-AAAA-BBBB", 5)["success"])
            self.assertTrue(client.reset_devices("M1NX-AAAA-BBBB")["success"])
            self.assertTrue(client.toggle_key("M1NX-AAAA-BBBB")["success"])
            self.assertTrue(client.delete_key("M1NX-AAAA-BBBB")["deleted"])
        actions = [
            r["fields"]
            for r in mock.requests
            if r["method"] == "POST" and r["fields"]
            and "admin_login" not in r["fields"]
        ]
        self.assertEqual(actions[0]["key_id"], "77")
        self.assertEqual(actions[0]["renew_hours"], "5")
        self.assertEqual(actions[0]["renew_key"], "1")
        self.assertEqual(actions[1]["reset_device"], "1")
        self.assertEqual(actions[2]["toggle_key"], "1")
        self.assertEqual(actions[3]["delete_key"], "1")

    def test_missing_key_is_idempotent_delete_and_error_for_actions(self):
        def responder(method, path, fields):
            if method == "GET":
                return html(PAGE)
            return html("ok")

        with MockServer(responder) as mock:
            client = self.make_client(mock)
            self.assertFalse(client.delete_key("M1NX-MISSING")["deleted"])
            with self.assertRaises(live.LiveError):
                client.renew_key("M1NX-MISSING", 1)

    def test_timeout_raises_without_leaking_password(self):
        def responder(method, path, fields):
            return 200, {"Content-Type": "text/html"}, b"late", 0.3

        with MockServer(responder) as mock:
            client = self.make_client(mock, timeout=0.05)
            with self.assertRaises(live.LiveTimeout) as raised:
                client.renew_key("M1NX-AAAA-BBBB", 1)
        self.assertNotIn(self.PASSWORD, str(raised.exception))

    def test_rejects_bad_url_and_missing_password(self):
        with self.assertRaises(live.LiveError):
            live_admin.LiveAdminClient("http://example.com/112244.php", "pw")
        with self.assertRaises(live.LiveError):
            live_admin.LiveAdminClient("https://example.com/other.php", "pw")
        with self.assertRaises(live.LiveError):
            live_admin.LiveAdminClient("https://example.com/112244.php", "")


if __name__ == "__main__":
    unittest.main()
