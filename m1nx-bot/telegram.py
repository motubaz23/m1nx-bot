from __future__ import annotations

import http.client
import json
import urllib.parse

from pooled_http import PooledHTTPClient


class TelegramError(Exception):
    def __init__(self, message: str = "Telegram API request failed", description=None):
        super().__init__(message)
        self.description = description if isinstance(description, str) else None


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
        self._http = PooledHTTPClient()

    def close(self):
        self._http.close()

    def _post(self, method: str, payload: dict, timeout: float) -> dict:
        url = "{}/bot{}/{}".format(self.api_base, self.token, method)
        data = json.dumps(payload).encode("utf-8")
        try:
            status, _, raw = self._http.request(
                "POST",
                url,
                body=data,
                headers={"Content-Type": "application/json"},
                timeout=timeout,
            )
        except (OSError, http.client.HTTPException, ValueError):
            raise TelegramError("Telegram API request failed")
        if status < 200 or status >= 300:
            raise TelegramError("Telegram API request failed")
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise TelegramError("Telegram API request failed")
        if not isinstance(parsed, dict):
            raise TelegramError("Telegram API request failed")
        if parsed.get("ok") is not True:
            description = parsed.get("description")
            raise TelegramError(
                "Telegram API rejected request",
                description=description if isinstance(description, str) else None,
            )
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

    def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        reply_markup: dict | None = None,
    ) -> dict:
        payload = {
            "chat_id": int(chat_id),
            "message_id": int(message_id),
            "text": str(text),
            "disable_web_page_preview": True,
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        try:
            data = self._post("editMessageText", payload, self.request_timeout)
        except TelegramError as exc:
            description = (exc.description or "").lower()
            if "message is not modified" in description:
                return {"message_id": int(message_id), "not_modified": True}
            raise
        result = data.get("result")
        return result if isinstance(result, dict) else {}

    def delete_message(self, chat_id: int, message_id: int) -> bool:
        payload = {
            "chat_id": int(chat_id),
            "message_id": int(message_id),
        }
        self._post("deleteMessage", payload, self.request_timeout)
        return True
