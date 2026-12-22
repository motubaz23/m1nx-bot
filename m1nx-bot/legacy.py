from __future__ import annotations

import http.cookiejar
import math
import re
import socket
import urllib.error
import urllib.parse
import urllib.request


class LegacyError(Exception):
    pass


class LegacyTimeout(LegacyError):
    pass


USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)


class LegacyAdminClient:
    def __init__(
        self,
        base_url: str,
        password: str,
        request_timeout: float = 20.0,
        game: str = "MAFIA",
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
            raise LegacyError("Legacy admin URL must use https with a hostname")
        if not isinstance(password, str) or not password:
            raise LegacyError("Legacy admin password is required")
        self.base_url = base_url
        self._password = password
        self.request_timeout = float(request_timeout)
        self.game = str(game or "MAFIA")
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
            raise LegacyError("Legacy admin HTTP request failed")
        except (socket.timeout, TimeoutError, urllib.error.URLError):
            raise LegacyTimeout("Legacy admin request timed out or connection failed")
        except OSError:
            raise LegacyTimeout("Legacy admin request timed out or connection failed")
        return raw.decode("utf-8", "replace")

    @staticmethod
    def _csrf(html: str) -> str:
        match = re.search(
            r'<input[^>]*name="csrf_token"[^>]*value="([^"]+)"',
            html,
            re.I,
        )
        if match is None:
            raise LegacyError("Legacy admin session unavailable")
        return match.group(1)

    def _login_response(self) -> str:
        return self._request(
            "POST",
            {"form_type": "login", "password": self._password},
        )

    def _page(self, force: bool = False) -> str:
        if self._page_html is not None and not force:
            return self._page_html
        if not self._logged_in:
            html = self._login_response()
            if "csrf_token" not in html:
                html = self._request("GET")
        else:
            html = self._request("GET")
        if "csrf_token" not in html:
            html = self._login_response()
            if "csrf_token" not in html:
                html = self._request("GET")
        self._logged_in = True
        self._page_html = html
        return html

    def _login_and_page(self) -> tuple[str, str]:
        html = self._page(force=True)
        return html, self._csrf(html)

    def create_key(
        self,
        key_name: str,
        duration_hours: float,
        max_devices: int,
        note: str = "Telegram bot",
    ) -> dict:
        if not isinstance(key_name, str) or not key_name.strip():
            raise LegacyError("Legacy key name is required")
        legacy_hours = max(1, int(math.ceil(float(duration_hours))))
        csrf = self._csrf(self._page())
        html = self._request(
            "POST",
            {
                "form_type": "create_key",
                "current_tab": "generate",
                "csrf_token": csrf,
                "custom_key": key_name,
                "hours": str(legacy_hours),
                "device_mode": "limited",
                "max_devices": str(int(max_devices)),
                "game": self.game,
                "note": str(note or "")[:200],
            },
        )
        if key_name not in html:
            raise LegacyError("Legacy admin rejected key creation")
        self._page_html = html if "<tr" in html else None
        return {
            "success": True,
            "key_name": key_name,
            "legacy_hours": legacy_hours,
        }

    @staticmethod
    def _find_row(html: str, key_name: str) -> str | None:
        for row_match in re.finditer(r"<tr\b[^>]*>.*?</tr>", html, re.S | re.I):
            row = row_match.group(0)
            if key_name in row:
                return row
        return None

    @staticmethod
    def _row_actions(row: str) -> dict[str, tuple[str, str]]:
        actions = {}
        for form_match in re.finditer(
            r"<form\b[^>]*>.*?</form>", row, re.S | re.I
        ):
            form = form_match.group(0)
            if not re.search(
                r'<input[^>]*name="form_type"[^>]*value="row_action"',
                form,
                re.I,
            ):
                continue
            op = re.search(r'<input[^>]*name="op"[^>]*value="([^"]+)"', form, re.I)
            csrf = re.search(
                r'<input[^>]*name="csrf_token"[^>]*value="([^"]+)"',
                form,
                re.I,
            )
            ident = re.search(
                r'<input[^>]*name="id"[^>]*value="([^"]+)"', form, re.I
            )
            if op is not None and csrf is not None and ident is not None:
                actions[op.group(1)] = (csrf.group(1), ident.group(1))
        return actions

    def _row_action(self, key_name: str, ops: tuple[str, ...]) -> str | None:
        cached = self._page_html is not None
        html = self._page()
        row = self._find_row(html, key_name)
        if row is None and cached:
            html = self._page(force=True)
            row = self._find_row(html, key_name)
        if row is None:
            return None
        actions = self._row_actions(row)
        for op in ops:
            found = actions.get(op)
            if found is None:
                continue
            csrf, ident = found
            response = self._request(
                "POST",
                {
                    "form_type": "row_action",
                    "current_tab": "check",
                    "csrf_token": csrf,
                    "id": ident,
                    "op": op,
                },
            )
            self._page_html = response if "<tr" in response else None
            return op
        return None

    def delete_key(self, key_name: str) -> dict:
        if not isinstance(key_name, str) or not key_name.strip():
            raise LegacyError("Legacy key name is required")
        op = self._row_action(key_name, ("delete",))
        if op is None:
            return {"success": True, "deleted": False, "deleted_key": key_name}
        return {"success": True, "deleted": True, "deleted_key": key_name}

    def reset_devices(self, key_name: str) -> dict:
        if not isinstance(key_name, str) or not key_name.strip():
            raise LegacyError("Legacy key name is required")
        if self._row_action(key_name, ("reset",)) is None:
            raise LegacyError("Legacy admin key not found")
        return {"success": True, "key_name": key_name}

    def toggle_active(self, key_name: str) -> dict:
        if not isinstance(key_name, str) or not key_name.strip():
            raise LegacyError("Legacy key name is required")
        op = self._row_action(key_name, ("ban", "unban"))
        if op is None:
            raise LegacyError("Legacy admin key not found")
        return {"success": True, "key_name": key_name, "active": op == "unban"}
