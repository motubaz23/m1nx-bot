import json
import socket
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import telegram


class MockServer:
    def __init__(self, responder, keep_alive=False):
        self.requests = []
        self.responder = responder
        outer = self
        protocol = "HTTP/1.1" if keep_alive else "HTTP/1.0"

        class Handler(BaseHTTPRequestHandler):
            protocol_version = protocol

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length).decode("utf-8")
                outer.requests.append(
                    {
                        "path": self.path,
                        "body": json.loads(body) if body else None,
                        "content_type": self.headers.get("Content-Type"),
                        "client_address": self.client_address,
                    }
                )
                status, headers, response_body = outer.responder(self.path, body)
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(response_body)))
                self.end_headers()
                self.wfile.write(response_body)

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


def json_response(payload, status=200, headers=None):
    body = json.dumps(payload).encode("utf-8")
    all_headers = {"Content-Type": "application/json"}
    if headers:
        all_headers.update(headers)
    return status, all_headers, body


class TelegramClientTest(unittest.TestCase):
    TOKEN = "123456:super-secret-token"

    def test_get_updates_posts_expected_payload_and_returns_list(self):
        with MockServer(lambda path, body: json_response(
            {"ok": True, "result": [{"update_id": 7}]}
        )) as mock:
            client = telegram.TelegramClient(
                self.TOKEN,
                api_base=mock.base_url,
                allow_insecure_loopback=True,
            )
            result = client.get_updates(offset=5, poll_timeout=0)
        self.assertEqual(result, [{"update_id": 7}])
        self.assertEqual(len(mock.requests), 1)
        request = mock.requests[0]
        self.assertEqual(request["path"], "/bot{}/getUpdates".format(self.TOKEN))
        self.assertEqual(request["body"], {"timeout": 0, "offset": 5})
        self.assertEqual(request["content_type"], "application/json")

    def test_send_message_posts_expected_payload(self):
        with MockServer(lambda path, body: json_response(
            {"ok": True, "result": {"message_id": 11}}
        )) as mock:
            client = telegram.TelegramClient(
                self.TOKEN,
                api_base=mock.base_url,
                allow_insecure_loopback=True,
            )
            result = client.send_message(10, "hello")
        self.assertEqual(result, {"message_id": 11})
        request = mock.requests[0]
        self.assertEqual(request["path"], "/bot{}/sendMessage".format(self.TOKEN))
        self.assertEqual(
            request["body"],
            {"chat_id": 10, "text": "hello", "disable_web_page_preview": True},
        )

    def test_send_message_includes_copy_text_reply_markup(self):
        markup = {
            "inline_keyboard": [[
                {"text": "Copy key", "copy_text": {"text": "M1NX-LIVE-1"}}
            ]]
        }
        with MockServer(lambda path, body: json_response(
            {"ok": True, "result": {"message_id": 12}}
        )) as mock:
            client = telegram.TelegramClient(
                self.TOKEN,
                api_base=mock.base_url,
                allow_insecure_loopback=True,
            )
            result = client.send_message(10, "key ready", reply_markup=markup)
        self.assertEqual(result, {"message_id": 12})
        self.assertEqual(
            mock.requests[0]["body"],
            {
                "chat_id": 10,
                "text": "key ready",
                "disable_web_page_preview": True,
                "reply_markup": markup,
            },
        )

    def test_client_reuses_persistent_connection(self):
        with MockServer(
            lambda path, body: json_response(
                {"ok": True, "result": {"message_id": 1}}
            ),
            keep_alive=True,
        ) as mock:
            client = telegram.TelegramClient(
                self.TOKEN,
                api_base=mock.base_url,
                allow_insecure_loopback=True,
            )
            client.send_message(10, "one")
            client.send_message(10, "two")
            self.assertEqual(len(mock.requests), 2)
            self.assertEqual(
                mock.requests[0]["client_address"][1],
                mock.requests[1]["client_address"][1],
            )
            client.close()

    def test_telegram_rejection_raises_without_leaking_token(self):
        with MockServer(lambda path, body: json_response(
            {"ok": False, "description": "bad"}
        )) as mock:
            client = telegram.TelegramClient(
                self.TOKEN,
                api_base=mock.base_url,
                allow_insecure_loopback=True,
            )
            with self.assertRaises(telegram.TelegramError) as raised:
                client.get_updates()
        self.assertNotIn(self.TOKEN, str(raised.exception))

    def test_connection_failure_raises_without_leaking_token(self):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        client = telegram.TelegramClient(
            self.TOKEN,
            api_base="http://127.0.0.1:{}".format(port),
            request_timeout=0.5,
            allow_insecure_loopback=True,
        )
        with self.assertRaises(telegram.TelegramError) as raised:
            client.get_updates()
        self.assertNotIn(self.TOKEN, str(raised.exception))

    def test_rejects_non_https_unless_loopback_override(self):
        with self.assertRaises(telegram.TelegramError):
            telegram.TelegramClient(self.TOKEN, api_base="http://example.com")
        with self.assertRaises(telegram.TelegramError):
            telegram.TelegramClient(self.TOKEN, api_base="http://127.0.0.1:1")
        with self.assertRaises(telegram.TelegramError):
            telegram.TelegramClient(
                self.TOKEN,
                api_base="http://example.com",
                allow_insecure_loopback=True,
            )
        telegram.TelegramClient(
            self.TOKEN,
            api_base="http://127.0.0.1:1",
            allow_insecure_loopback=True,
        )
        telegram.TelegramClient(self.TOKEN, api_base="https://api.telegram.org")

    def test_edit_message_text_posts_expected_payload(self):
        markup = {
            "inline_keyboard": [[
                {"text": "Home", "callback_data": "home"}
            ]]
        }
        with MockServer(lambda path, body: json_response(
            {"ok": True, "result": {"message_id": 77}}
        )) as mock:
            client = telegram.TelegramClient(
                self.TOKEN,
                api_base=mock.base_url,
                allow_insecure_loopback=True,
            )
            result = client.edit_message_text(
                10, 77, "new text", reply_markup=markup
            )
        self.assertEqual(result, {"message_id": 77})
        request = mock.requests[0]
        self.assertEqual(
            request["path"], "/bot{}/editMessageText".format(self.TOKEN)
        )
        self.assertEqual(
            request["body"],
            {
                "chat_id": 10,
                "message_id": 77,
                "text": "new text",
                "disable_web_page_preview": True,
                "reply_markup": markup,
            },
        )

    def test_edit_message_not_modified_is_not_an_error(self):
        with MockServer(lambda path, body: json_response(
            {
                "ok": False,
                "description": "Bad Request: message is not modified",
            }
        )) as mock:
            client = telegram.TelegramClient(
                self.TOKEN,
                api_base=mock.base_url,
                allow_insecure_loopback=True,
            )
            result = client.edit_message_text(10, 77, "same")
        self.assertTrue(result.get("not_modified"))
        self.assertEqual(result.get("message_id"), 77)

    def test_delete_message_posts_expected_payload(self):
        with MockServer(lambda path, body: json_response(
            {"ok": True, "result": True}
        )) as mock:
            client = telegram.TelegramClient(
                self.TOKEN,
                api_base=mock.base_url,
                allow_insecure_loopback=True,
            )
            result = client.delete_message(10, 77)
        self.assertTrue(result)
        request = mock.requests[0]
        self.assertEqual(
            request["path"], "/bot{}/deleteMessage".format(self.TOKEN)
        )
        self.assertEqual(request["body"], {"chat_id": 10, "message_id": 77})

    def test_redirect_is_refused_without_contacting_target(self):
        with MockServer(lambda path, body: json_response(
            {"ok": True, "result": []}
        )) as target:
            with MockServer(lambda path, body: (
                302,
                {"Location": target.base_url + "/stolen"},
                b"",
            )) as redirector:
                client = telegram.TelegramClient(
                    self.TOKEN,
                    api_base=redirector.base_url,
                    allow_insecure_loopback=True,
                )
                with self.assertRaises(telegram.TelegramError) as raised:
                    client.get_updates()
            self.assertEqual(len(target.requests), 0)
        self.assertNotIn(self.TOKEN, str(raised.exception))


if __name__ == "__main__":
    unittest.main()
