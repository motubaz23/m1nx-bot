from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import re
import sqlite3
import tempfile
import urllib.error
import urllib.parse
import urllib.request

from store import Store


MAGIC = b"M1NXST01"
NONCE_SIZE = 16
TAG_SIZE = 32
MIN_SECRET_LENGTH = 32
PBKDF2_ITERATIONS = 200000
STATE_PATH = "state/bot-state.enc"
REPO_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class StateSyncError(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _derive_keys(secret: str) -> tuple[bytes, bytes]:
    if not isinstance(secret, str) or len(secret) < MIN_SECRET_LENGTH:
        raise StateSyncError(
            "STATE_ENCRYPTION_KEY must be at least {} characters".format(
                MIN_SECRET_LENGTH
            )
        )
    master = hashlib.pbkdf2_hmac(
        "sha256",
        secret.encode("utf-8"),
        b"m1nx-state-key-salt-v1",
        PBKDF2_ITERATIONS,
        dklen=32,
    )
    enc_key = hmac.new(master, b"encrypt", hashlib.sha256).digest()
    mac_key = hmac.new(master, b"authenticate", hashlib.sha256).digest()
    return enc_key, mac_key


def _xor_keystream(data: bytes, enc_key: bytes, nonce: bytes) -> bytes:
    output = bytearray(len(data))
    counter = 0
    offset = 0
    while offset < len(data):
        block = hmac.new(
            enc_key,
            b"m1nx-keystream-v1" + nonce + counter.to_bytes(8, "big"),
            hashlib.sha256,
        ).digest()
        chunk = min(len(block), len(data) - offset)
        for index in range(chunk):
            output[offset + index] = data[offset + index] ^ block[index]
        offset += chunk
        counter += 1
    return bytes(output)


def encrypt_state(data: bytes, secret: str) -> bytes:
    if not isinstance(data, (bytes, bytearray)):
        raise StateSyncError("State data must be bytes")
    enc_key, mac_key = _derive_keys(secret)
    nonce = os.urandom(NONCE_SIZE)
    ciphertext = _xor_keystream(bytes(data), enc_key, nonce)
    body = MAGIC + nonce + ciphertext
    tag = hmac.new(
        mac_key, b"m1nx-state-tag-v1" + body, hashlib.sha256
    ).digest()
    return body + tag


def decrypt_state(blob: bytes, secret: str) -> bytes:
    enc_key, mac_key = _derive_keys(secret)
    if not isinstance(blob, (bytes, bytearray)):
        raise StateSyncError("Encrypted state is invalid")
    raw = bytes(blob)
    minimum = len(MAGIC) + NONCE_SIZE + TAG_SIZE
    if len(raw) < minimum or raw[: len(MAGIC)] != MAGIC:
        raise StateSyncError("Encrypted state is invalid")
    body = raw[:-TAG_SIZE]
    tag = raw[-TAG_SIZE:]
    expected = hmac.new(
        mac_key, b"m1nx-state-tag-v1" + body, hashlib.sha256
    ).digest()
    if not hmac.compare_digest(tag, expected):
        raise StateSyncError("Encrypted state authentication failed")
    nonce_start = len(MAGIC)
    nonce = body[nonce_start : nonce_start + NONCE_SIZE]
    ciphertext = body[nonce_start + NONCE_SIZE :]
    return _xor_keystream(ciphertext, enc_key, nonce)


class GitHubContentsClient:
    def __init__(
        self,
        repo: str,
        branch: str,
        path: str,
        token: str,
        api_base: str = "https://api.github.com",
        allow_insecure_loopback: bool = False,
    ):
        if not REPO_PATTERN.fullmatch(repo or ""):
            raise StateSyncError("GITHUB_REPOSITORY is invalid")
        if not branch or not isinstance(branch, str):
            raise StateSyncError("GITHUB_BRANCH is invalid")
        clean_path = (path or "").lstrip("/")
        if not clean_path or ".." in clean_path.split("/"):
            raise StateSyncError("State path is invalid")
        if not token:
            raise StateSyncError("GITHUB_TOKEN is missing")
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
            raise StateSyncError("GitHub api_base must use https")
        self.repo = repo
        self.branch = branch
        self.path = clean_path
        self.token = token
        self.api_base = api_base.rstrip("/")
        self._sha: str | None = None
        self._sha_checked = False
        self._opener = urllib.request.build_opener(_NoRedirect)

    def _request(
        self, method: str, url: str, payload: dict | None = None
    ) -> tuple[int, bytes]:
        data = None
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + self.token,
            "User-Agent": "m1nx-bot",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            url, data=data, headers=headers, method=method
        )
        try:
            with self._opener.open(request, timeout=30) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read(65536)
            finally:
                exc.close()
            return exc.code, body
        except (urllib.error.URLError, OSError):
            raise StateSyncError("GitHub state sync request failed")

    def _contents_url(self) -> str:
        quoted_path = urllib.parse.quote(self.path, safe="/")
        return "{}/repos/{}/contents/{}".format(
            self.api_base, self.repo, quoted_path
        )

    def _refresh_sha(self) -> None:
        quoted_branch = urllib.parse.quote(self.branch, safe="")
        url = self._contents_url() + "?ref=" + quoted_branch
        status, body = self._request("GET", url)
        if status == 404:
            self._sha = None
            return
        if status != 200:
            raise StateSyncError(
                "GitHub state sync failed with HTTP {}".format(status)
            )
        try:
            parsed = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise StateSyncError("GitHub state sync returned invalid JSON")
        sha = parsed.get("sha") if isinstance(parsed, dict) else None
        if not isinstance(sha, str) or not sha:
            raise StateSyncError("GitHub state sync response missing sha")
        self._sha = sha

    def get_blob(self) -> bytes | None:
        quoted_branch = urllib.parse.quote(self.branch, safe="")
        url = self._contents_url() + "?ref=" + quoted_branch
        status, body = self._request("GET", url)
        if status == 404:
            self._sha = None
            self._sha_checked = True
            return None
        if status != 200:
            raise StateSyncError(
                "GitHub state sync failed with HTTP {}".format(status)
            )
        try:
            parsed = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise StateSyncError("GitHub state sync returned invalid JSON")
        if not isinstance(parsed, dict):
            raise StateSyncError("GitHub state sync response is invalid")
        content = parsed.get("content")
        encoding = parsed.get("encoding")
        if encoding != "base64" or not isinstance(content, str):
            raise StateSyncError("GitHub state file content is invalid")
        compact = "".join(content.split())
        try:
            blob = base64.b64decode(compact, validate=True)
        except (ValueError, binascii.Error):
            raise StateSyncError("GitHub state file content is invalid")
        sha = parsed.get("sha")
        if isinstance(sha, str) and sha:
            self._sha = sha
            self._sha_checked = True
        else:
            self._sha = None
            self._sha_checked = False
        return blob

    def put_blob(self, blob: bytes) -> None:
        if not isinstance(blob, (bytes, bytearray)):
            raise StateSyncError("State data must be bytes")
        if not self._sha_checked:
            self._refresh_sha()
            self._sha_checked = True
        encoded = base64.b64encode(bytes(blob)).decode("ascii")
        payload = {
            "message": "chore: update encrypted bot state",
            "content": encoded,
            "branch": self.branch,
        }
        if self._sha is not None:
            payload["sha"] = self._sha
        status, body = self._request("PUT", self._contents_url(), payload)
        if status == 409:
            raise StateSyncError("GitHub state sync conflict")
        if status not in (200, 201):
            raise StateSyncError(
                "GitHub state sync failed with HTTP {}".format(status)
            )
        try:
            parsed = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise StateSyncError("GitHub state sync returned invalid JSON")
        content = parsed.get("content") if isinstance(parsed, dict) else None
        sha = content.get("sha") if isinstance(content, dict) else None
        if isinstance(sha, str) and sha:
            self._sha = sha
            self._sha_checked = True
        else:
            self._sha = None
            self._sha_checked = False


def _write_atomic(path: str, data: bytes, error_message: str) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(
        dir=parent, prefix=".bot-state-", suffix=".tmp"
    )
    try:
        os.chmod(temp_path, 0o600)
        handle = os.fdopen(fd, "wb")
        fd = -1
        with handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
        os.chmod(path, 0o600)
    except OSError:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.remove(temp_path)
        except OSError:
            pass
        raise StateSyncError(error_message)


class EncryptedSyncingStore(Store):
    def __init__(
        self,
        db_path: str | os.PathLike,
        enc_path: str | os.PathLike,
        secret: str,
        client,
    ):
        self.enc_path = os.fspath(enc_path)
        self.secret = secret
        self.client = client
        self._dirty = False
        super().__init__(db_path)

    def _snapshot(self) -> bytes:
        serialize = getattr(self.conn, "serialize", None)
        if serialize is not None:
            try:
                return bytes(serialize())
            except sqlite3.Error:
                raise StateSyncError("Cannot snapshot bot state")
        parent = os.path.dirname(os.path.abspath(self.path))
        fd, snapshot_path = tempfile.mkstemp(
            dir=parent, prefix=".snapshot-", suffix=".sqlite"
        )
        os.close(fd)
        try:
            destination = sqlite3.connect(snapshot_path)
            try:
                self.conn.backup(destination)
            finally:
                destination.close()
            with open(snapshot_path, "rb") as handle:
                return handle.read()
        except (OSError, sqlite3.Error):
            raise StateSyncError("Cannot snapshot bot state")
        finally:
            try:
                os.remove(snapshot_path)
            except OSError:
                pass

    def _write_local(self, blob: bytes) -> None:
        _write_atomic(
            self.enc_path, blob, "Cannot write encrypted state"
        )

    def _sync_state(self) -> None:
        blob = encrypt_state(self._snapshot(), self.secret)
        self.client.put_blob(blob)
        self._write_local(blob)
        self._dirty = False

    def _after_mutation(self) -> None:
        self._dirty = True

    def flush(self) -> None:
        if self._dirty:
            self._sync_state()

    def close(self) -> None:
        try:
            self.flush()
        finally:
            super().close()


def _restore_decrypted_state(
    db_path: str, enc_path: str, secret: str, blob: bytes
) -> None:
    plaintext = decrypt_state(blob, secret)
    if not plaintext.startswith(b"SQLite format 3\x00"):
        raise StateSyncError("Decrypted state is not a SQLite database")
    parent = os.path.dirname(os.path.abspath(db_path))
    os.makedirs(parent, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(
        dir=parent, prefix=".restore-", suffix=".sqlite"
    )
    try:
        os.chmod(temp_path, 0o600)
        handle = os.fdopen(fd, "wb")
        fd = -1
        with handle:
            handle.write(plaintext)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            check = sqlite3.connect(temp_path)
            try:
                check.execute("SELECT name FROM sqlite_master LIMIT 1").fetchone()
            finally:
                check.close()
        except sqlite3.Error:
            raise StateSyncError("Decrypted state is not a valid database")
        os.replace(temp_path, db_path)
        try:
            os.chmod(db_path, 0o600)
        except OSError:
            pass
    except StateSyncError:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.remove(temp_path)
        except OSError:
            pass
        raise
    except (OSError, sqlite3.Error):
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.remove(temp_path)
        except OSError:
            pass
        raise StateSyncError("Cannot restore bot state")
    _write_atomic(enc_path, blob, "Cannot write encrypted state")


def open_github_store(
    db_path: str | os.PathLike,
    enc_path: str | os.PathLike,
    secret: str,
    client,
) -> EncryptedSyncingStore:
    _derive_keys(secret)
    db_text = os.fspath(db_path)
    enc_text = os.fspath(enc_path)
    remote_blob = client.get_blob()
    if remote_blob is None:
        if os.path.exists(enc_text):
            raise StateSyncError(
                "Remote state is missing while local state exists"
            )
        store = EncryptedSyncingStore(db_text, enc_text, secret, client)
        try:
            store._sync_state()
        except Exception:
            store.close()
            for suffix in ("", "-journal", "-wal", "-shm"):
                try:
                    os.remove(db_text + suffix)
                except OSError:
                    pass
            raise
        return store
    _restore_decrypted_state(db_text, enc_text, secret, remote_blob)
    return EncryptedSyncingStore(db_text, enc_text, secret, client)


def open_github_store_from_env(
    db_path: str | os.PathLike, workspace: str | os.PathLike
) -> EncryptedSyncingStore:
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    branch = os.environ.get("GITHUB_BRANCH", "main").strip() or "main"
    secret = os.environ.get("STATE_ENCRYPTION_KEY", "")
    if not repo or not token or not secret:
        raise StateSyncError("GitHub state sync settings are missing")
    client = GitHubContentsClient(repo, branch, STATE_PATH, token)
    enc_path = os.path.join(os.fspath(workspace), STATE_PATH)
    return open_github_store(db_path, enc_path, secret, client)
