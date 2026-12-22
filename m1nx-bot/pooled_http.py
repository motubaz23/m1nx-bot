from __future__ import annotations

import http.client
import select
import ssl
import threading
import urllib.parse


class PooledHTTPClient:
    def __init__(self):
        self._lock = threading.Lock()
        self._connection = None
        self._origin = None
        self._ssl_context = None

    def _make_connection(self, scheme, host, port, timeout):
        if scheme == "https":
            if self._ssl_context is None:
                self._ssl_context = ssl.create_default_context()
            return http.client.HTTPSConnection(
                host, port, timeout=timeout, context=self._ssl_context
            )
        return http.client.HTTPConnection(host, port, timeout=timeout)

    def _close_locked(self):
        connection = self._connection
        self._connection = None
        self._origin = None
        if connection is not None:
            try:
                connection.close()
            except OSError:
                pass

    def _is_alive(self, connection):
        sock = getattr(connection, "sock", None)
        if sock is None:
            return False
        try:
            pending = getattr(sock, "pending", None)
            if pending is not None and pending() > 0:
                return False
            readable, _, _ = select.select([sock], [], [], 0)
        except (OSError, ValueError):
            return False
        return not readable

    def close(self):
        with self._lock:
            self._close_locked()

    def request(
        self,
        method: str,
        url: str,
        *,
        body: bytes | None = None,
        headers: dict | None = None,
        timeout: float = 30.0,
    ):
        parts = urllib.parse.urlsplit(url)
        scheme = parts.scheme.lower()
        host = parts.hostname
        if scheme not in ("http", "https") or not host:
            raise OSError("Unsupported URL")
        try:
            port = parts.port or (443 if scheme == "https" else 80)
        except ValueError:
            raise OSError("Invalid URL port")
        target = parts.path or "/"
        if parts.query:
            target += "?" + parts.query
        origin = (scheme, host.lower(), port)

        with self._lock:
            if self._connection is not None and (
                self._origin != origin or not self._is_alive(self._connection)
            ):
                self._close_locked()
            if self._connection is None:
                self._connection = self._make_connection(
                    scheme, host, port, timeout
                )
                self._origin = origin
            connection = self._connection
            connection.timeout = timeout
            try:
                if connection.sock is not None:
                    connection.sock.settimeout(timeout)
                connection.request(
                    method, target, body=body, headers=headers or {}
                )
                response = connection.getresponse()
                status = response.status
                response_headers = response.headers
                raw = response.read()
                will_close = response.will_close
            except BaseException:
                self._close_locked()
                raise
            if will_close:
                self._close_locked()
            return status, response_headers, raw
