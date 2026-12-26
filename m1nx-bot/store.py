from __future__ import annotations

import os
import sqlite3
import time


SCHEMA = """
CREATE TABLE IF NOT EXISTS updates (
    update_id INTEGER PRIMARY KEY,
    chat_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending', 'done', 'unknown')),
    error TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS issued_keys (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key_name TEXT NOT NULL UNIQUE,
    duration_hours REAL NOT NULL,
    max_devices INTEGER NOT NULL,
    expires_formatted TEXT NOT NULL DEFAULT '',
    expires_at INTEGER NOT NULL DEFAULT 0,
    issued_by INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    deleted_at INTEGER
);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS admins (
    user_id INTEGER PRIMARY KEY,
    added_by INTEGER NOT NULL,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS activity (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_activity_created
    ON activity(created_at DESC, id DESC);
"""


class Store:
    def __init__(self, path: str | os.PathLike):
        self.path = os.fspath(path)
        parent = os.path.dirname(os.path.abspath(self.path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        self.conn = sqlite3.connect(self.path, timeout=10)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA busy_timeout = 10000")
        self.conn.executescript(SCHEMA)
        columns = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(issued_keys)")
        }
        if "expires_at" not in columns:
            with self.conn:
                self.conn.execute(
                    "ALTER TABLE issued_keys ADD COLUMN expires_at "
                    "INTEGER NOT NULL DEFAULT 0"
                )
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def close(self) -> None:
        self.conn.close()

    def reserve_update(self, update_id: int, chat_id: int, action: str) -> bool:
        now = int(time.time())
        with self.conn:
            cursor = self.conn.execute(
                "INSERT OR IGNORE INTO updates("
                "update_id, chat_id, action, status, error, created_at, updated_at"
                ") VALUES (?, ?, ?, 'pending', '', ?, ?)",
                (int(update_id), int(chat_id), str(action), now, now),
            )
        if cursor.rowcount == 1:
            self._after_mutation()
            return True
        return False

    def _after_mutation(self) -> None:
        pass

    def flush(self) -> None:
        pass

    def mark_update_done(self, update_id: int) -> None:
        now = int(time.time())
        with self.conn:
            cursor = self.conn.execute(
                "UPDATE updates SET status = 'done', updated_at = ? "
                "WHERE update_id = ?",
                (now, int(update_id)),
            )
        if cursor.rowcount:
            self._after_mutation()

    def mark_update_unknown(self, update_id: int, error: str) -> None:
        now = int(time.time())
        with self.conn:
            cursor = self.conn.execute(
                "UPDATE updates SET status = 'unknown', error = ?, "
                "updated_at = ? WHERE update_id = ?",
                (str(error), now, int(update_id)),
            )
        if cursor.rowcount:
            self._after_mutation()

    def recover_pending_updates(self) -> list[dict]:
        rows = self.conn.execute(
            "SELECT update_id, chat_id, action FROM updates "
            "WHERE status = 'pending' ORDER BY update_id"
        ).fetchall()
        now = int(time.time())
        with self.conn:
            cursor = self.conn.execute(
                "UPDATE updates SET status = 'unknown', error = 'interrupted', "
                "updated_at = ? WHERE status = 'pending'",
                (now,),
            )
        if cursor.rowcount:
            self._after_mutation()
        return [dict(row) for row in rows]

    def record_issued_key(
        self,
        key_name: str,
        duration_hours: float,
        max_devices: int,
        expires_formatted: str,
        issued_by: int,
        expires_at: int = 0,
    ) -> None:
        now = int(time.time())
        if not expires_at:
            expires_at = now + int(float(duration_hours) * 3600)
        with self.conn:
            self.conn.execute(
                "INSERT INTO issued_keys("
                "key_name, duration_hours, max_devices, expires_formatted, "
                "expires_at, issued_by, created_at, deleted_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, NULL)",
                (
                    str(key_name),
                    float(duration_hours),
                    int(max_devices),
                    str(expires_formatted or ""),
                    int(expires_at),
                    int(issued_by),
                    now,
                ),
            )
        self._after_mutation()

    def _issued_row(self, row: sqlite3.Row) -> dict:
        return {
            "key_name": row["key_name"],
            "duration_hours": row["duration_hours"],
            "max_devices": row["max_devices"],
            "expires_formatted": row["expires_formatted"],
            "expires_at": row["expires_at"],
            "issued_by": row["issued_by"],
            "created_at": row["created_at"],
            "deleted_at": row["deleted_at"],
        }

    def list_issued_keys(self, limit: int = 10) -> list[dict]:
        rows = self.conn.execute(
            "SELECT key_name, duration_hours, max_devices, expires_formatted, "
            "expires_at, issued_by, created_at, deleted_at FROM issued_keys "
            "ORDER BY created_at DESC, id DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
        return [self._issued_row(row) for row in rows]

    def get_issued_key(self, key_name: str) -> dict | None:
        row = self.conn.execute(
            "SELECT key_name, duration_hours, max_devices, expires_formatted, "
            "expires_at, issued_by, created_at, deleted_at FROM issued_keys "
            "WHERE key_name = ?",
            (str(key_name),),
        ).fetchone()
        return self._issued_row(row) if row is not None else None

    def update_issued_key(
        self,
        key_name: str,
        *,
        duration_hours: float | None = None,
        max_devices: int | None = None,
        expires_formatted: str | None = None,
        expires_at: int | None = None,
    ) -> None:
        fields = []
        params = []
        if duration_hours is not None:
            fields.append("duration_hours = ?")
            params.append(float(duration_hours))
        if max_devices is not None:
            fields.append("max_devices = ?")
            params.append(int(max_devices))
        if expires_formatted is not None:
            fields.append("expires_formatted = ?")
            params.append(str(expires_formatted))
        if expires_at is not None:
            fields.append("expires_at = ?")
            params.append(int(expires_at))
        if not fields:
            return
        params.append(str(key_name))
        with self.conn:
            cursor = self.conn.execute(
                "UPDATE issued_keys SET {} WHERE key_name = ?".format(
                    ", ".join(fields)
                ),
                tuple(params),
            )
        if cursor.rowcount:
            self._after_mutation()

    def mark_key_deleted(self, key_name: str) -> None:
        now = int(time.time())
        with self.conn:
            cursor = self.conn.execute(
                "UPDATE issued_keys SET deleted_at = ? "
                "WHERE key_name = ? AND deleted_at IS NULL",
                (now, str(key_name)),
            )
        if cursor.rowcount:
            self._after_mutation()

    def list_active_keys(
        self, limit: int = 10, now: int | None = None, offset: int = 0
    ) -> list[dict]:
        moment = int(time.time()) if now is None else int(now)
        rows = self.conn.execute(
            "SELECT key_name, duration_hours, max_devices, expires_formatted, "
            "expires_at, issued_by, created_at, deleted_at FROM issued_keys "
            "WHERE deleted_at IS NULL AND ("
            "expires_at > ? OR (expires_at = 0 AND "
            "created_at + CAST(duration_hours * 3600 AS INTEGER) > ?)) "
            "ORDER BY (CASE WHEN expires_at = 0 "
            "THEN created_at + CAST(duration_hours * 3600 AS INTEGER) "
            "ELSE expires_at END) ASC, id ASC LIMIT ? OFFSET ?",
            (moment, moment, int(limit), max(0, int(offset))),
        ).fetchall()
        return [self._issued_row(row) for row in rows]

    def count_expiring_within(
        self, seconds: int, now: int | None = None
    ) -> int:
        moment = int(time.time()) if now is None else int(now)
        cutoff = moment + max(0, int(seconds))
        row = self.conn.execute(
            "SELECT COUNT(*) AS total FROM issued_keys "
            "WHERE deleted_at IS NULL AND ("
            "expires_at > 0 AND expires_at > ? AND expires_at <= ? OR "
            "expires_at = 0 AND "
            "created_at + CAST(duration_hours * 3600 AS INTEGER) > ? AND "
            "created_at + CAST(duration_hours * 3600 AS INTEGER) <= ?)",
            (moment, cutoff, moment, cutoff),
        ).fetchone()
        return int(row["total"])

    def list_inactive_keys(self, now: int | None = None) -> list[dict]:
        moment = int(time.time()) if now is None else int(now)
        rows = self.conn.execute(
            "SELECT key_name, duration_hours, max_devices, expires_formatted, "
            "expires_at, issued_by, created_at, deleted_at FROM issued_keys "
            "WHERE deleted_at IS NOT NULL OR ("
            "expires_at = 0 AND "
            "created_at + CAST(duration_hours * 3600 AS INTEGER) <= ?) OR ("
            "expires_at > 0 AND expires_at <= ?) "
            "ORDER BY created_at DESC, id DESC",
            (moment, moment),
        ).fetchall()
        return [self._issued_row(row) for row in rows]

    def count_active_keys(self, now: int | None = None) -> int:
        moment = int(time.time()) if now is None else int(now)
        row = self.conn.execute(
            "SELECT COUNT(*) AS total FROM issued_keys "
            "WHERE deleted_at IS NULL AND ("
            "expires_at > ? OR (expires_at = 0 AND "
            "created_at + CAST(duration_hours * 3600 AS INTEGER) > ?))",
            (moment, moment),
        ).fetchone()
        return int(row["total"])

    def list_expired_keys(
        self, limit: int = 10, now: int | None = None, offset: int = 0
    ) -> list[dict]:
        moment = int(time.time()) if now is None else int(now)
        rows = self.conn.execute(
            "SELECT key_name, duration_hours, max_devices, expires_formatted, "
            "expires_at, issued_by, created_at, deleted_at FROM issued_keys "
            "WHERE deleted_at IS NULL AND ("
            "expires_at > 0 AND expires_at <= ? OR "
            "expires_at = 0 AND "
            "created_at + CAST(duration_hours * 3600 AS INTEGER) <= ?) "
            "ORDER BY (CASE WHEN expires_at = 0 "
            "THEN created_at + CAST(duration_hours * 3600 AS INTEGER) "
            "ELSE expires_at END) DESC, id DESC LIMIT ? OFFSET ?",
            (moment, moment, int(limit), max(0, int(offset))),
        ).fetchall()
        return [self._issued_row(row) for row in rows]

    def count_expired_keys(self, now: int | None = None) -> int:
        moment = int(time.time()) if now is None else int(now)
        row = self.conn.execute(
            "SELECT COUNT(*) AS total FROM issued_keys "
            "WHERE deleted_at IS NULL AND ("
            "expires_at > 0 AND expires_at <= ? OR "
            "expires_at = 0 AND "
            "created_at + CAST(duration_hours * 3600 AS INTEGER) <= ?)",
            (moment, moment),
        ).fetchone()
        return int(row["total"])

    def purge_keys(self, key_names) -> int:
        names = [str(name) for name in key_names]
        if not names:
            return 0
        removed = 0
        with self.conn:
            for chunk_start in range(0, len(names), 400):
                chunk = names[chunk_start:chunk_start + 400]
                placeholders = ", ".join("?" for _ in chunk)
                cursor = self.conn.execute(
                    "DELETE FROM issued_keys WHERE key_name IN ({})".format(
                        placeholders
                    ),
                    tuple(chunk),
                )
                removed += cursor.rowcount
        if removed:
            self._after_mutation()
        return removed

    def purge_stale_keys(
        self, now: int | None = None, grace_seconds: int = 86400
    ) -> int:
        moment = int(time.time()) if now is None else int(now)
        cutoff = moment - int(grace_seconds)
        with self.conn:
            cursor = self.conn.execute(
                "DELETE FROM issued_keys WHERE ("
                "deleted_at IS NOT NULL AND deleted_at <= ?) OR ("
                "expires_at = 0 AND "
                "created_at + CAST(duration_hours * 3600 AS INTEGER) <= ?) OR ("
                "expires_at > 0 AND expires_at <= ?)",
                (cutoff, cutoff, cutoff),
            )
        if cursor.rowcount:
            self._after_mutation()
        return cursor.rowcount

    def add_admin(self, user_id: int, added_by: int) -> None:
        now = int(time.time())
        with self.conn:
            self.conn.execute(
                "INSERT INTO admins(user_id, added_by, created_at) "
                "VALUES (?, ?, ?) ON CONFLICT(user_id) DO UPDATE SET "
                "added_by = excluded.added_by",
                (int(user_id), int(added_by), now),
            )
        self._after_mutation()

    def remove_admin(self, user_id: int) -> bool:
        with self.conn:
            cursor = self.conn.execute(
                "DELETE FROM admins WHERE user_id = ?", (int(user_id),)
            )
        if cursor.rowcount:
            self._after_mutation()
            return True
        return False

    def is_admin(self, user_id: int) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM admins WHERE user_id = ?", (int(user_id),)
        ).fetchone()
        return row is not None

    def list_admins(self) -> list[dict]:
        rows = self.conn.execute(
            "SELECT user_id, added_by, created_at FROM admins "
            "ORDER BY created_at ASC, user_id ASC"
        ).fetchall()
        return [dict(row) for row in rows]

    def log_activity(
        self, actor_id: int, action: str, target: str = "", detail: str = ""
    ) -> None:
        now = int(time.time())
        with self.conn:
            self.conn.execute(
                "INSERT INTO activity(actor_id, action, target, detail, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    int(actor_id),
                    str(action),
                    str(target),
                    str(detail)[:200],
                    now,
                ),
            )
        self._after_mutation()

    def list_activity(
        self, limit: int = 10, offset: int = 0
    ) -> list[dict]:
        rows = self.conn.execute(
            "SELECT actor_id, action, target, detail, created_at FROM activity "
            "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            (int(limit), max(0, int(offset))),
        ).fetchall()
        return [dict(row) for row in rows]

    def count_activity(self) -> int:
        row = self.conn.execute(
            "SELECT COUNT(*) AS total FROM activity"
        ).fetchone()
        return int(row["total"])

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute(
            "SELECT value FROM meta WHERE key = ?", (str(key),)
        ).fetchone()
        return row["value"] if row is not None else default

    def set_meta(self, key: str, value: str) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO meta(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(key), str(value)),
            )
        self._after_mutation()
