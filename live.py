from __future__ import annotations

import json
import socket
import urllib.error
import urllib.parse
import urllib.request


class LiveError(Exception):
    pass


class LiveTimeout(LiveError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)


class LiveClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        request_timeout: float = 20.0,
        allow_insecure_loopback: bool = False,
    ):
        parts = urllib.parse.urlsplit(base_url)
        hostname = parts.hostname or ""
        scheme_ok = parts.scheme == "https" or (
            parts.scheme == "http"
            and allow_insecure_loopback
            and hostname in ("127.0.0.1", "localhost")
        )
        query = urllib.parse.parse_qs(parts.query, keep_blank_values=True)
        if not scheme_ok or not hostname:
            raise LiveError("Live API URL must use https with a hostname")
        if parts.path != "/112244.php" or query.get("bot_api") != ["1"]:
            raise LiveError("Live API URL must point to /112244.php?bot_api=1")
        self.base_url = base_url
        self.api_key = api_key
        self.request_timeout = float(request_timeout)
        self._opener = urllib.request.build_opener(_NoRedirect())

    def _post(self, payload: dict) -> dict:
        body = dict(payload)
        body["api_key"] = self.api_key
        data = json.dumps(body).encode("utf-8")
        request = urllib.request.Request(
            self.base_url,
            data=data,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": USER_AGENT,
            },
            method="POST",
        )
        try:
            with self._opener.open(request, timeout=self.request_timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            try:
                exc.close()
            except OSError:
                pass
            raise LiveError("Live API HTTP request failed")
        except (socket.timeout, TimeoutError, urllib.error.URLError):
            raise LiveTimeout("Live API request timed out or connection failed")
        except OSError:
            raise LiveTimeout("Live API request timed out or connection failed")
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise LiveError("Live API returned invalid JSON")
        if not isinstance(parsed, dict):
            raise LiveError("Live API returned invalid JSON")
        return parsed

    def create_key(
        self, key_name: str, duration_hours: float, max_devices: int
    ) -> dict:
        data = self._post(
            {
                "action": "create",
                "key_name": str(key_name),
                "duration_hours": duration_hours,
                "max_devices": int(max_devices),
            }
        )
        returned_name = data.get("key_name")
        if data.get("success") is not True:
            raise LiveError("Live API rejected key creation")
        if not isinstance(returned_name, str) or not returned_name.strip():
            raise LiveError("Live API returned no key name")
        return {
            "key_name": returned_name,
            "expires_formatted": str(data.get("expires_formatted") or ""),
        }

    def delete_key(self, key_name: str) -> dict:
        data = self._post({"action": "delete", "key_name": str(key_name)})
        if data.get("success") is not True:
            raise LiveError("Live API rejected key deletion")
        return {
            "success": True,
            "deleted_key": str(data.get("deleted_key") or key_name),
        }
