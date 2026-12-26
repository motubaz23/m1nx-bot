import os
import sqlite3
import stat
import tempfile
import unittest

import store


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = os.path.join(self.tmp.name, "nested", "bot.sqlite")
        self.store = store.Store(self.db_path)
        self.addCleanup(self.store.close)

    def test_reserve_update_is_idempotent(self):
        self.assertTrue(self.store.reserve_update(1, 10, "new"))
        self.assertFalse(self.store.reserve_update(1, 10, "new"))

    def test_recover_pending_updates_only_pending_and_marks_unknown(self):
        self.store.reserve_update(1, 10, "new")
        self.store.reserve_update(2, 10, "new")
        self.store.mark_update_unknown(2, "timeout")
        recovered = self.store.recover_pending_updates()
        self.assertEqual([row["update_id"] for row in recovered], [1])
        self.assertEqual(recovered[0]["chat_id"], 10)
        self.assertEqual(recovered[0]["action"], "new")
        self.assertEqual(self.store.recover_pending_updates(), [])
        self.store.mark_update_unknown(2, "timeout")

    def test_issued_key_round_trip_and_ordering(self):
        self.store.record_issued_key(
            "M1NX-AAAA-BBBB", 24, 1, "2026-12-22 00:00:00", 99
        )
        self.store.record_issued_key(
            "M1NX-CCCC-DDDD", 48, 2, "2026-12-23 00:00:00", 99
        )
        key = self.store.get_issued_key("M1NX-AAAA-BBBB")
        self.assertIsNotNone(key)
        self.assertEqual(key["key_name"], "M1NX-AAAA-BBBB")
        self.assertEqual(key["duration_hours"], 24.0)
        self.assertEqual(key["max_devices"], 1)
        self.assertEqual(key["expires_formatted"], "2026-12-22 00:00:00")
        self.assertEqual(key["issued_by"], 99)
        self.assertIsNotNone(key["created_at"])
        self.assertIsNone(key["deleted_at"])
        keys = self.store.list_issued_keys(10)
        self.assertEqual(
            [item["key_name"] for item in keys],
            ["M1NX-CCCC-DDDD", "M1NX-AAAA-BBBB"],
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.record_issued_key(
                "M1NX-AAAA-BBBB", 24, 1, "", 99
            )

    def test_mark_key_deleted(self):
        self.store.record_issued_key("M1NX-AAAA-BBBB", 24, 1, "", 99)
        self.store.mark_key_deleted("M1NX-AAAA-BBBB")
        key = self.store.get_issued_key("M1NX-AAAA-BBBB")
        self.assertIsNotNone(key["deleted_at"])
        listed = self.store.list_issued_keys(10)
        self.assertIsNotNone(listed[0]["deleted_at"])

    def test_meta_round_trip_and_default(self):
        self.assertEqual(self.store.get_meta("missing", "fallback"), "fallback")
        self.store.set_meta("telegram_offset", "42")
        self.assertEqual(self.store.get_meta("telegram_offset"), "42")
        self.store.set_meta("telegram_offset", "43")
        self.assertEqual(self.store.get_meta("telegram_offset"), "43")

    def test_database_file_is_private(self):
        self.assertEqual(stat.S_IMODE(os.stat(self.db_path).st_mode), 0o600)

    def test_active_keys_pagination_and_expiring_count(self):
        import time

        now = int(time.time())
        self.store.record_issued_key(
            "M1NX-SOON", 24, 1, "", 99, expires_at=now + 600
        )
        self.store.record_issued_key(
            "M1NX-LATER", 24, 1, "", 99, expires_at=now + 7200
        )
        self.store.record_issued_key(
            "M1NX-FAR", 24, 1, "", 99, expires_at=now + 3 * 86400
        )
        first = self.store.list_active_keys(limit=2, offset=0)
        second = self.store.list_active_keys(limit=2, offset=2)
        self.assertEqual(
            [item["key_name"] for item in first], ["M1NX-SOON", "M1NX-LATER"]
        )
        self.assertEqual([item["key_name"] for item in second], ["M1NX-FAR"])
        self.assertEqual(self.store.count_expiring_within(3600), 1)
        self.assertEqual(self.store.count_expiring_within(86400), 2)

    def test_expired_keys_query_pagination_and_count(self):
        import time

        now = int(time.time())
        self.store.record_issued_key(
            "M1NX-OLD1", 24, 1, "", 99, expires_at=now - 3600
        )
        self.store.record_issued_key(
            "M1NX-OLD2", 24, 1, "", 99, expires_at=now - 60
        )
        self.store.record_issued_key(
            "M1NX-NEW", 24, 1, "", 99, expires_at=now + 7200
        )
        self.store.record_issued_key(
            "M1NX-DEL", 24, 1, "", 99, expires_at=now - 120
        )
        self.store.mark_key_deleted("M1NX-DEL")
        self.assertEqual(self.store.count_expired_keys(now=now), 2)
        first = self.store.list_expired_keys(limit=1, offset=0, now=now)
        second = self.store.list_expired_keys(limit=1, offset=1, now=now)
        self.assertEqual([item["key_name"] for item in first], ["M1NX-OLD2"])
        self.assertEqual([item["key_name"] for item in second], ["M1NX-OLD1"])

    def test_activity_log_persists_and_orders_newest_first(self):
        self.store.log_activity(111, "create", "M1NX-A", "24h")
        self.store.log_activity(222, "delete", "M1NX-A", "")
        self.assertEqual(self.store.count_activity(), 2)
        rows = self.store.list_activity(limit=10)
        self.assertEqual([row["actor_id"] for row in rows], [222, 111])
        self.assertEqual(rows[1]["target"], "M1NX-A")
        self.assertEqual(len(self.store.list_activity(limit=1, offset=1)), 1)


if __name__ == "__main__":
    unittest.main()
