from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request


class TelegramError(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class TelegramClient:
    def __init__(
        self,
        token: str,
        api_base: str = "https://api.telegram.org",
        request_timeout: float = 30.0,
        allow_insecure_loopback: bool = False,
    ):
        parts = urllib.parse.urlsplit(api_base)
        hostname = parts.hostname or ""
        if parts.scheme == "https" and hostname:
            pass
        elif (
            parts.scheme == "http"
            and allow_insecure_loopback
            and hostname in ("127.0.0.1", "localhost")
        ):
            pass
        else:
            raise TelegramError("Telegram api_base must use https")
        self.token = token
        self.api_base = api_base.rstrip("/")
        self.request_timeout = float(request_timeout)
        self._opener = urllib.request.build_opener(_NoRedirect())

    def _post(self, method: str, payload: dict, timeout: float) -> dict:
        url = "{}/bot{}/{}".format(self.api_base, self.token, method)
        data = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with self._opener.open(request, timeout=timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            try:
                exc.close()
            except OSError:
                pass
            raise TelegramError("Telegram API request failed")
        except (urllib.error.URLError, TimeoutError, OSError):
            raise TelegramError("Telegram API request failed")
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise TelegramError("Telegram API request failed")
        if not isinstance(parsed, dict):
            raise TelegramError("Telegram API request failed")
        if parsed.get("ok") is not True:
            raise TelegramError("Telegram API rejected request")
        return parsed

    def get_updates(
        self, offset: int | None = None, poll_timeout: int = 25
    ) -> list[dict]:
        payload: dict = {"timeout": int(poll_timeout)}
        if offset is not None:
            payload["offset"] = int(offset)
        timeout = max(self.request_timeout, float(poll_timeout) + 5.0)
        data = self._post("getUpdates", payload, timeout)
        result = data.get("result")
        if not isinstance(result, list):
            raise TelegramError("Telegram API request failed")
        return [item for item in result if isinstance(item, dict)]

    def answer_callback_query(
        self, callback_query_id: str, text: str | None = None
    ) -> None:
        payload: dict = {"callback_query_id": str(callback_query_id)}
        if text:
            payload["text"] = str(text)
        self._post("answerCallbackQuery", payload, self.request_timeout)

    def send_message(
        self, chat_id: int, text: str, reply_markup: dict | None = None
    ) -> dict:
        payload = {
            "chat_id": int(chat_id),
            "text": str(text),
            "disable_web_page_preview": True,
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        data = self._post("sendMessage", payload, self.request_timeout)
        result = data.get("result")
        return result if isinstance(result, dict) else {}
