from __future__ import annotations

import http.cookiejar
import re
import socket
import urllib.error
import urllib.parse
import urllib.request

from live import LiveError, LiveTimeout, USER_AGENT


class LiveAdminClient:
    def __init__(
        self,
        base_url: str,
        password: str,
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
        if not scheme_ok or not hostname:
            raise LiveError("Live admin URL must use https with a hostname")
        if not isinstance(password, str) or not password:
            raise LiveError("Live admin password is required")
        self.base_url = base_url
        self._password = password
        self.request_timeout = float(request_timeout)
        self._jar = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self._jar)
        )
        self._logged_in = False
        self._page_html: str | None = None

    def _request(self, method: str, fields: dict | None = None) -> str:
        data = None
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "text/html",
        }
        if fields is not None:
            data = urllib.parse.urlencode(fields).encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        request = urllib.request.Request(
            self.base_url,
            data=data,
            headers=headers,
            method=method,
        )
        try:
            with self._opener.open(request, timeout=self.request_timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            try:
                exc.close()
            except OSError:
                pass
            raise LiveError("Live admin HTTP request failed")
        except (socket.timeout, TimeoutError, urllib.error.URLError):
            raise LiveTimeout("Live admin request timed out or connection failed")
        except OSError:
            raise LiveTimeout("Live admin request timed out or connection failed")
        return raw.decode("utf-8", "replace")

    def _login_response(self) -> str:
        return self._request(
            "POST",
            {"password": self._password, "admin_login": "1"},
        )

    def _page(self, force: bool = False) -> str:
        if self._page_html is not None and not force:
            return self._page_html
        if not self._logged_in:
            html = self._login_response()
            if "key_id" not in html:
                html = self._request("GET")
        else:
            html = self._request("GET")
        if "key_id" not in html:
            html = self._login_response()
            if "key_id" not in html:
                html = self._request("GET")
        self._logged_in = True
        self._page_html = html
        return html

    def _login_and_page(self) -> str:
        return self._page(force=True)

    @staticmethod
    def _find_key_id(html: str, key_name: str) -> str | None:
        needle = str(key_name)
        for row_match in re.finditer(r"<tr\b[^>]*>.*?</tr>", html, re.S | re.I):
            row = row_match.group(0)
            if needle not in row:
                continue
            match = re.search(
                r'<input[^>]*name="key_id"[^>]*value="([^"]+)"', row, re.I
            )
            if match is not None:
                return match.group(1)
        return None

    def _post_key_action(self, key_name: str, fields: dict) -> bool:
        cached = self._page_html is not None
        html = self._page()
        key_id = self._find_key_id(html, key_name)
        if key_id is None and cached:
            html = self._page(force=True)
            key_id = self._find_key_id(html, key_name)
        if key_id is None:
            return False
        payload = {"key_id": key_id}
        payload.update(fields)
        response = self._request("POST", payload)
        self._page_html = response if "key_id" in response else None
        return True

    def renew_key(self, key_name: str, hours: float) -> dict:
        hours_text = str(int(hours)) if float(hours).is_integer() else str(hours)
        if not self._post_key_action(
            key_name, {"renew_hours": hours_text, "renew_key": "1"}
        ):
            raise LiveError("Live admin key not found")
        return {"success": True, "key_name": key_name}

    def reset_devices(self, key_name: str) -> dict:
        if not self._post_key_action(key_name, {"reset_device": "1"}):
            raise LiveError("Live admin key not found")
        return {"success": True, "key_name": key_name}

    def toggle_key(self, key_name: str) -> dict:
        if not self._post_key_action(key_name, {"toggle_key": "1"}):
            raise LiveError("Live admin key not found")
        return {"success": True, "key_name": key_name}

    def delete_key(self, key_name: str) -> dict:
        if not self._post_key_action(key_name, {"delete_key": "1"}):
            return {"success": True, "deleted": False, "deleted_key": key_name}
        return {"success": True, "deleted": True, "deleted_key": key_name}
