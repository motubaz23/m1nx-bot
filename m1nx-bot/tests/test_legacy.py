import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import legacy


class MockLegacyServer:
    def __init__(self, responder):
        self.requests = []
        self.responder = responder
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _record(self, method):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode("utf-8") if length else ""
                fields = (
                    {k: v[-1] for k, v in urllib.parse.parse_qs(raw).items()}
                    if raw
                    else None
                )
                outer.requests.append(
                    {
                        "method": method,
                        "path": self.path,
                        "fields": fields,
                        "cookie": self.headers.get("Cookie"),
                        "user_agent": self.headers.get("User-Agent"),
                    }
                )
                return fields

            def do_GET(self):
                self._record("GET")
                self._respond("GET", None)

            def do_POST(self):
                fields = self._record("POST")
                self._respond("POST", fields)

            def _respond(self, method, fields):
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


def html_response(body, status=200):
    return (
        status,
        {"Content-Type": "text/html; charset=utf-8"},
        body.encode("utf-8"),
    )


PAGE = """
<form method="post">
<input name="csrf_token" value="csrf-123">
</form>
<table><tbody>
<tr>
<td>M1NX-AAAA-BBBB</td>
<td>
<form method="post">
<input name="form_type" value="row_action">
<input name="csrf_token" value="csrf-456">
<input name="id" value="99">
<input name="op" value="delete">
</form>
</td>
</tr>
</tbody></table>
"""


class LegacyAdminClientTest(unittest.TestCase):
    PASSWORD = "legacy-secret-password"

    def make_client(self, mock, timeout=20.0):
        return legacy.LegacyAdminClient(
            mock.base_url + "/1122.php",
            self.PASSWORD,
            request_timeout=timeout,
            allow_insecure_loopback=True,
        )

    def test_create_key_logs_in_and_posts_legacy_form(self):
        def responder(method, path, fields):
            if method == "POST" and fields and fields.get("form_type") == "login":
                return (
                    200,
                    {
                        "Content-Type": "text/html; charset=utf-8",
                        "Set-Cookie": "PHPSESSID=abc; Path=/",
                    },
                    b"logged in",
                )
            if method == "GET":
                return html_response(PAGE)
            if method == "POST" and fields.get("form_type") == "create_key":
                return html_response(PAGE + "<td>M1NX-NEW-KEY</td>")
            return html_response("unexpected", status=400)

        with MockLegacyServer(responder) as mock:
            client = self.make_client(mock)
            result = client.create_key("M1NX-NEW-KEY", 1.2, 3)
        self.assertEqual(result["key_name"], "M1NX-NEW-KEY")
        self.assertEqual(result["legacy_hours"], 2)
        self.assertEqual(len(mock.requests), 3)
        login, page, create = mock.requests
        self.assertEqual(login["method"], "POST")
        self.assertEqual(login["fields"]["form_type"], "login")
        self.assertEqual(login["fields"]["password"], self.PASSWORD)
        self.assertEqual(page["method"], "GET")
        self.assertEqual(create["method"], "POST")
        self.assertEqual(
            create["fields"],
            {
                "form_type": "create_key",
                "current_tab": "generate",
                "csrf_token": "csrf-123",
                "custom_key": "M1NX-NEW-KEY",
                "hours": "2",
                "device_mode": "limited",
                "max_devices": "3",
                "game": "MAFIA",
                "note": "Telegram bot",
            },
        )
        self.assertIn("Mozilla/5.0", create["user_agent"])
        self.assertIsNotNone(create["cookie"])

    def test_create_key_rejects_missing_key_in_response(self):
        def responder(method, path, fields):
            if method == "GET":
                return html_response(PAGE)
            if fields and fields.get("form_type") == "create_key":
                return html_response(PAGE)
            return html_response("ok")

        with MockLegacyServer(responder) as mock:
            client = self.make_client(mock)
            with self.assertRaises(legacy.LegacyError):
                client.create_key("M1NX-MISSING", 24, 1)

    def test_delete_key_finds_row_form_and_posts_delete(self):
        def responder(method, path, fields):
            if method == "POST" and fields and fields.get("form_type") == "row_action":
                return html_response("deleted")
            if method == "GET":
                return html_response(PAGE)
            return html_response("logged in")

        with MockLegacyServer(responder) as mock:
            client = self.make_client(mock)
            result = client.delete_key("M1NX-AAAA-BBBB")
        self.assertEqual(result["deleted"], True)
        delete = mock.requests[-1]
        self.assertEqual(delete["method"], "POST")
        self.assertEqual(
            delete["fields"],
            {
                "form_type": "row_action",
                "current_tab": "check",
                "csrf_token": "csrf-456",
                "id": "99",
                "op": "delete",
            },
        )

    def test_delete_key_missing_row_is_idempotent(self):
        def responder(method, path, fields):
            if method == "GET":
                return html_response(PAGE)
            return html_response("ok")

        with MockLegacyServer(responder) as mock:
            client = self.make_client(mock)
            result = client.delete_key("M1NX-NOPE")
        self.assertEqual(result["deleted"], False)
        self.assertEqual(len(mock.requests), 2)

    def test_reset_and_toggle_use_row_action_ops(self):
        page = """
<table><tbody><tr><td>M1NX-AAAA-BBBB</td><td>
<form method="post">
<input name="form_type" value="row_action">
<input name="csrf_token" value="csrf-1">
<input name="id" value="42">
<input name="op" value="ban">
</form>
<form method="post">
<input name="form_type" value="row_action">
<input name="csrf_token" value="csrf-2">
<input name="id" value="42">
<input name="op" value="reset">
</form>
<form method="post">
<input name="form_type" value="row_action">
<input name="csrf_token" value="csrf-3">
<input name="id" value="42">
<input name="op" value="delete">
</form>
</td></tr></tbody></table>
"""

        def responder(method, path, fields):
            if method == "POST" and fields and fields.get("form_type") == "row_action":
                return html_response("ok")
            if method == "GET":
                return html_response(page)
            return html_response("ok")

        with MockLegacyServer(responder) as mock:
            client = self.make_client(mock)
            self.assertTrue(client.reset_devices("M1NX-AAAA-BBBB")["success"])
            self.assertTrue(client.toggle_active("M1NX-AAAA-BBBB")["success"])
        row_actions = [
            r["fields"]
            for r in mock.requests
            if r["method"] == "POST" and r["fields"]
            and r["fields"].get("form_type") == "row_action"
        ]
        self.assertEqual(row_actions[0]["op"], "reset")
        self.assertEqual(row_actions[0]["id"], "42")
        self.assertEqual(row_actions[1]["op"], "ban")

    def test_timeout_raises_without_leaking_password(self):
        def responder(method, path, fields):
            return (
                200,
                {"Content-Type": "text/html"},
                b"late",
                0.3,
            )

        with MockLegacyServer(responder) as mock:
            client = self.make_client(mock, timeout=0.05)
            with self.assertRaises(legacy.LegacyTimeout) as raised:
                client.create_key("M1NX-LATE", 24, 1)
        self.assertNotIn(self.PASSWORD, str(raised.exception))

    def test_http_error_does_not_leak_password(self):
        def responder(method, path, fields):
            return html_response("error", status=500)

        with MockLegacyServer(responder) as mock:
            client = self.make_client(mock)
            with self.assertRaises(legacy.LegacyError) as raised:
                client.create_key("M1NX-ERR", 24, 1)
        self.assertNotIn(self.PASSWORD, str(raised.exception))

    def test_rejects_insecure_non_loopback_url_and_missing_password(self):
        with self.assertRaises(legacy.LegacyError):
            legacy.LegacyAdminClient("http://example.com/1122.php", "pw")
        with self.assertRaises(legacy.LegacyError):
            legacy.LegacyAdminClient("https://example.com/other.php", "pw")
        with self.assertRaises(legacy.LegacyError):
            legacy.LegacyAdminClient("https://example.com/1122.php", "")


if __name__ == "__main__":
    unittest.main()
