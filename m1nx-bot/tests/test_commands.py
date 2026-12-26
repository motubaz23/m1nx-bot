import os
import re
import tempfile
import threading
import time
import unittest

import commands
import config
import legacy
import live
import store


class ConcurrencyProbe:
    def __init__(self, expected=2, timeout=0.5):
        self.expected = expected
        self.timeout = timeout
        self._lock = threading.Lock()
        self.active = 0
        self.max_active = 0
        self._ready = threading.Event()

    def __enter__(self):
        with self._lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            if self.active >= self.expected:
                self._ready.set()
        self._ready.wait(self.timeout)
        return self

    def __exit__(self, exc_type, exc, tb):
        with self._lock:
            self.active -= 1
        return False


def wrap_with_probe(probe, target, name):
    original = getattr(target, name)

    def wrapped(*args, **kwargs):
        with probe:
            return original(*args, **kwargs)

    setattr(target, name, wrapped)


class FakeLive:
    def __init__(self):
        self.create_calls = []
        self.delete_calls = []
        self.create_error = None
        self.delete_error = None
        self.returned_key = "M1NX-LIVE-1"
        self.expires_formatted = "2026-12-22 00:00:00"

    def create_key(self, key_name, duration_hours, max_devices):
        self.create_calls.append((key_name, duration_hours, max_devices))
        if self.create_error is not None:
            raise self.create_error
        return {
            "key_name": self.returned_key,
            "expires_formatted": self.expires_formatted,
        }

    def delete_key(self, key_name):
        self.delete_calls.append(key_name)
        if self.delete_error is not None:
            raise self.delete_error
        return {"success": True, "deleted_key": key_name}


class FakeLiveAdmin:
    def __init__(self):
        self.renew_calls = []
        self.reset_calls = []
        self.toggle_calls = []
        self.delete_calls = []
        self.renew_error = None
        self.reset_error = None
        self.toggle_error = None
        self.delete_error = None

    def renew_key(self, key_name, hours):
        self.renew_calls.append((key_name, hours))
        if self.renew_error is not None:
            raise self.renew_error
        return {"success": True, "key_name": key_name}

    def reset_devices(self, key_name):
        self.reset_calls.append(key_name)
        if self.reset_error is not None:
            raise self.reset_error
        return {"success": True, "key_name": key_name}

    def toggle_key(self, key_name):
        self.toggle_calls.append(key_name)
        if self.toggle_error is not None:
            raise self.toggle_error
        return {"success": True, "key_name": key_name}

    def delete_key(self, key_name):
        self.delete_calls.append(key_name)
        if self.delete_error is not None:
            raise self.delete_error
        return {"success": True, "deleted": True, "deleted_key": key_name}


class FakeLegacy:
    def __init__(self):
        self.create_calls = []
        self.delete_calls = []
        self.reset_calls = []
        self.toggle_calls = []
        self.create_error = None
        self.delete_error = None
        self.reset_error = None
        self.toggle_error = None

    def create_key(self, key_name, duration_hours, max_devices, note="Telegram bot"):
        self.create_calls.append((key_name, duration_hours, max_devices))
        if self.create_error is not None:
            raise self.create_error
        return {"success": True, "key_name": key_name}

    def delete_key(self, key_name):
        self.delete_calls.append(key_name)
        if self.delete_error is not None:
            raise self.delete_error
        return {"success": True, "deleted_key": key_name}

    def reset_devices(self, key_name):
        self.reset_calls.append(key_name)
        if self.reset_error is not None:
            raise self.reset_error
        return {"success": True, "key_name": key_name}

    def toggle_active(self, key_name):
        self.toggle_calls.append(key_name)
        if self.toggle_error is not None:
            raise self.toggle_error
        return {"success": True, "key_name": key_name, "active": True}


def make_config(**overrides):
    values = {
        "telegram_bot_token": "tok",
        "telegram_admin_ids": frozenset({123}),
        "live_bot_api_key": "live-secret",
        "live_api_url": "https://api.example.test/bot?bot_api=1",
        "max_duration_hours": 8760.0,
        "max_devices": 100,
        "request_timeout": 20.0,
    }
    values.update(overrides)
    return config.Config(**values)


def make_update(update_id, text, sender=123, chat=55):
    return {
        "update_id": update_id,
        "message": {
            "text": text,
            "chat": {"id": chat},
            "from": {"id": sender},
        },
    }


def make_callback(update_id, data, sender=123, chat=55):
    return {
        "update_id": update_id,
        "callback_query": {
            "id": "cb-" + str(update_id),
            "data": data,
            "from": {"id": sender},
            "message": {"chat": {"id": chat}},
        },
    }


class ParsingTest(unittest.TestCase):
    def test_parse_duration_hours(self):
        self.assertEqual(commands.parse_duration_hours("24", 100), 24.0)
        self.assertEqual(commands.parse_duration_hours("24H", 100), 24.0)
        self.assertEqual(commands.parse_duration_hours("7d", 200), 168.0)
        self.assertEqual(commands.parse_duration_hours("1.5h", 100), 1.5)
        for bad in ("0", "-5", "nan", "inf", "100000000000d", "abc", "", "101"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    commands.parse_duration_hours(bad, 100)

    def test_parse_max_devices(self):
        self.assertEqual(commands.parse_max_devices(None, 100), 1)
        self.assertEqual(commands.parse_max_devices("1", 100), 1)
        self.assertEqual(commands.parse_max_devices("100", 100), 100)
        for bad in ("0", "-1", "101", "abc", "1.5"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    commands.parse_max_devices(bad, 100)

    def test_parse_command(self):
        self.assertEqual(commands.parse_command("/new 24 2"), ("new", ["24", "2"]))
        self.assertEqual(
            commands.parse_command("/new@MyBot 24"), ("new", ["24"])
        )
        self.assertIsNone(commands.parse_command("plain text"))
        self.assertIsNone(commands.parse_command(""))
        self.assertIsNone(commands.parse_command("   "))


class BotServiceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = store.Store(os.path.join(self.tmp.name, "bot.sqlite"))
        self.addCleanup(self.store.close)
        self.live = FakeLive()
        self.legacy = FakeLegacy()
        self.live_admin = FakeLiveAdmin()
        self.config = make_config()
        self.service = commands.BotService(
            self.config, self.store, self.live, self.legacy, self.live_admin
        )

    def test_unauthorized_sender_is_ignored_silently(self):
        reply = self.service.handle_update(make_update(1, "/new 24", sender=999))
        self.assertIsNone(reply)
        self.assertEqual(self.live.create_calls, [])
        self.assertEqual(self.legacy.create_calls, [])

    def test_new_creates_key_with_generated_name_and_records_it(self):
        reply = self.service.handle_update(make_update(1, "/new 24"))
        self.assertEqual(len(self.live.create_calls), 1)
        candidate, hours, devices = self.live.create_calls[0]
        self.assertRegex(candidate, r"^M1NX-[0-9A-F]{8}-[0-9A-F]{8}$")
        self.assertEqual(hours, 24.0)
        self.assertEqual(devices, 1)
        self.assertEqual(self.legacy.create_calls, [(candidate, 24.0, 1)])
        self.assertIn("M1NX-LIVE-1", reply)
        self.assertIn("2026-12-22 00:00:00", reply)
        recorded = self.store.get_issued_key("M1NX-LIVE-1")
        self.assertIsNotNone(recorded)
        self.assertEqual(recorded["duration_hours"], 24.0)
        self.assertEqual(recorded["max_devices"], 1)
        self.assertEqual(recorded["issued_by"], 123)
        markup = reply.reply_markup
        buttons = markup["inline_keyboard"]
        self.assertEqual(
            buttons[0][0],
            {
                "text": "Copy key",
                "copy_text": {"text": "M1NX-LIVE-1"},
            },
        )
        callbacks = [
            button.get("callback_data")
            for row in buttons
            for button in row
            if "callback_data" in button
        ]
        self.assertIn("ext:M1NX-LIVE-1", callbacks)
        self.assertIn("dev:M1NX-LIVE-1", callbacks)
        self.assertIn("reset:M1NX-LIVE-1", callbacks)
        self.assertIn("tog:M1NX-LIVE-1", callbacks)
        self.assertIn("del:M1NX-LIVE-1", callbacks)
        self.assertIn("new", callbacks)

    def test_new_parses_days_and_device_limit(self):
        reply = self.service.handle_update(make_update(1, "/new 7d 3"))
        self.assertIn("M1NX-LIVE-1", reply)
        _, hours, devices = self.live.create_calls[0]
        self.assertEqual(hours, 168.0)
        self.assertEqual(devices, 3)

    def test_new_accepts_custom_prefix_argument(self):
        reply = self.service.handle_update(make_update(1, "/new 24 3 vip"))
        candidate, hours, devices = self.live.create_calls[0]
        self.assertRegex(candidate, r"^VIP-[0-9A-F]{8}-[0-9A-F]{8}$")
        self.assertEqual(hours, 24.0)
        self.assertEqual(devices, 3)
        self.assertEqual(self.legacy.create_calls[0][0], candidate)
        self.assertIn("M1NX-LIVE-1", reply)

    def test_normalize_key_prefix_rejects_bad_values(self):
        self.assertEqual(commands.normalize_key_prefix(" vip "), "VIP")
        for raw in ("", "   ", "BAD!", "A-B", "A" * 17):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    commands.normalize_key_prefix(raw)

    def test_new_rejects_bad_arguments_before_live_call(self):
        cases = [
            (1, "/new 0"),
            (2, "/new 24 0"),
            (3, "/new 24 101"),
            (4, "/new abc"),
            (5, "/new"),
            (6, "/new 24 1 BAD!"),
            (7, "/new 24 1 TOOLONGNAME1234567"),
        ]
        for update_id, text in cases:
            with self.subTest(text=text):
                reply = self.service.handle_update(make_update(update_id, text))
                self.assertIsNotNone(reply)
                self.assertIn("Usage:", reply)
        self.assertEqual(self.live.create_calls, [])

    def test_help_lists_commands_and_limits(self):
        reply = self.service.handle_update(make_update(1, "/help"))
        self.assertIn("/new <duration> [max_devices]", reply)
        self.assertIn("/keys [limit]", reply)
        self.assertIn("/delete <key>", reply)
        self.assertIn("8760", reply)
        self.assertIn("100", reply)

    def test_new_timeout_warns_and_never_retries_same_update(self):
        self.live.create_error = live.LiveTimeout("timeout")
        reply = self.service.handle_update(make_update(1, "/new 24"))
        self.assertIn("may have been created", reply)
        self.assertIn("live admin", reply)
        self.assertEqual(self.store.list_issued_keys(10), [])
        self.assertEqual(len(self.live.create_calls), 1)
        second = self.service.handle_update(make_update(1, "/new 24"))
        self.assertIsNone(second)
        self.assertEqual(len(self.live.create_calls), 1)

    def test_new_live_error_reports_failure_without_record(self):
        self.live.create_error = live.LiveError("rejected")
        reply = self.service.handle_update(make_update(1, "/new 24"))
        self.assertEqual(reply, "Live API error. No key recorded.")
        self.assertEqual(self.store.list_issued_keys(10), [])
        candidate = self.legacy.create_calls[0][0]
        self.assertEqual(self.legacy.delete_calls, [candidate])

    def test_new_legacy_error_rolls_back_live_and_reports_failure(self):
        self.legacy.create_error = legacy.LegacyError("rejected")
        reply = self.service.handle_update(make_update(1, "/new 24"))
        self.assertEqual(reply, "Legacy admin error. No key recorded.")
        self.assertEqual(len(self.live.create_calls), 1)
        candidate = self.legacy.create_calls[0][0]
        self.assertEqual(self.live.delete_calls, [candidate])
        self.assertEqual(self.store.list_issued_keys(10), [])

    def test_new_legacy_error_live_rollback_failure_warns_unknown(self):
        self.legacy.create_error = legacy.LegacyError("rejected")
        self.live.delete_error = live.LiveTimeout("timeout")
        reply = self.service.handle_update(make_update(1, "/new 24"))
        self.assertIn("live admin", reply.lower())
        self.assertIn("may exist", reply.lower())
        self.assertEqual(self.store.list_issued_keys(10), [])
        second = self.service.handle_update(make_update(1, "/new 24"))
        self.assertIsNone(second)
        self.assertEqual(len(self.live.create_calls), 1)

    def test_new_legacy_timeout_warns_and_never_retries_same_update(self):
        self.legacy.create_error = legacy.LegacyTimeout("timeout")
        reply = self.service.handle_update(make_update(1, "/new 24"))
        self.assertIn("may have been created", reply)
        self.assertIn("legacy admin", reply.lower())
        self.assertIn("live admin", reply.lower())
        self.assertEqual(len(self.live.create_calls), 1)
        self.assertEqual(self.store.list_issued_keys(10), [])
        second = self.service.handle_update(make_update(1, "/new 24"))
        self.assertIsNone(second)
        self.assertEqual(len(self.legacy.create_calls), 1)
        self.assertEqual(len(self.live.create_calls), 1)

    def test_new_runs_legacy_and_live_concurrently(self):
        probe = ConcurrencyProbe()
        wrap_with_probe(probe, self.legacy, "create_key")
        wrap_with_probe(probe, self.live, "create_key")
        reply = self.service.handle_update(make_update(1, "/new 24"))
        self.assertIn("Key created on live", reply)
        self.assertEqual(probe.max_active, 2)

    def test_keys_lists_issued_and_rejects_bad_limit(self):
        self.service.handle_update(make_update(1, "/new 24"))
        listed = self.service.handle_update(make_update(2, "/keys"))
        self.assertIn("M1NX-LIVE-1", listed)
        for update_id, text in ((3, "/keys 0"), (4, "/keys 31"), (5, "/keys abc")):
            with self.subTest(text=text):
                reply = self.service.handle_update(make_update(update_id, text))
                self.assertIn("limit", reply.lower())

    def test_keys_when_empty(self):
        reply = self.service.handle_update(make_update(1, "/keys"))
        self.assertEqual(reply, "No active keys.")

    def test_delete_refuses_unknown_and_deletes_issued_once(self):
        unknown = self.service.handle_update(make_update(1, "/delete M1NX-NOPE"))
        self.assertIn("not issued", unknown.lower())
        self.assertEqual(self.live.delete_calls, [])

        self.service.handle_update(make_update(2, "/new 24"))
        deleted = self.service.handle_update(make_update(3, "/delete M1NX-LIVE-1"))
        self.assertIn("deleted", deleted.lower())
        self.assertEqual(self.legacy.delete_calls, ["M1NX-LIVE-1"])
        self.assertEqual(self.live.delete_calls, ["M1NX-LIVE-1"])
        self.assertIsNotNone(self.store.get_issued_key("M1NX-LIVE-1")["deleted_at"])
        again = self.service.handle_update(make_update(4, "/delete M1NX-LIVE-1"))
        self.assertEqual(again, "Key already deleted.")
        self.assertEqual(len(self.live.delete_calls), 1)

    def test_delete_timeout_returns_unknown_warning(self):
        self.service.handle_update(make_update(1, "/new 24"))
        self.live.delete_error = live.LiveTimeout("timeout")
        reply = self.service.handle_update(make_update(2, "/delete M1NX-LIVE-1"))
        self.assertIn("may have", reply.lower())
        self.assertIn("live admin", reply.lower())
        self.assertIsNone(self.store.get_issued_key("M1NX-LIVE-1")["deleted_at"])
        self.assertEqual(self.legacy.delete_calls, ["M1NX-LIVE-1"])

    def test_delete_legacy_error_skips_live_delete(self):
        self.service.handle_update(make_update(1, "/new 24"))
        self.legacy.delete_error = legacy.LegacyError("rejected")
        reply = self.service.handle_update(make_update(2, "/delete M1NX-LIVE-1"))
        self.assertEqual(reply, "Legacy admin error. Key not deleted.")
        self.assertEqual(self.live.delete_calls, [])
        self.assertIsNone(self.store.get_issued_key("M1NX-LIVE-1")["deleted_at"])

    def test_delete_legacy_timeout_skips_live_delete(self):
        self.service.handle_update(make_update(1, "/new 24"))
        self.legacy.delete_error = legacy.LegacyTimeout("timeout")
        reply = self.service.handle_update(make_update(2, "/delete M1NX-LIVE-1"))
        self.assertIn("may have completed", reply.lower())
        self.assertIn("legacy admin", reply.lower())
        self.assertEqual(self.live.delete_calls, [])
        self.assertIsNone(self.store.get_issued_key("M1NX-LIVE-1")["deleted_at"])

    def test_callback_new_wizard_creates_key_without_typing(self):
        menu = self.service.handle_update(make_callback(1, "new"))
        self.assertIn("Choose duration", menu)
        duration_callbacks = [
            b["callback_data"]
            for row in menu.reply_markup["inline_keyboard"]
            for b in row
            if "callback_data" in b
        ]
        self.assertIn("newd:24", duration_callbacks)
        devices = self.service.handle_update(make_callback(2, "newd:24"))
        self.assertIn("Choose max devices", devices)
        name_menu = self.service.handle_update(make_callback(3, "newv:24:3"))
        self.assertIn("Choose key name", name_menu)
        name_callbacks = [
            b["callback_data"]
            for row in name_menu.reply_markup["inline_keyboard"]
            for b in row
            if "callback_data" in b
        ]
        self.assertIn("newgo:24:3", name_callbacks)
        self.assertIn("newpx:24:3", name_callbacks)
        created = self.service.handle_update(make_callback(4, "newgo:24:3"))
        self.assertIn("M1NX-LIVE-1", created)
        self.assertEqual(self.live.create_calls[0][1:], (24.0, 3))
        self.assertEqual(self.legacy.create_calls[0][1:], (24.0, 3))

    def test_callback_custom_name_wizard_creates_prefixed_key(self):
        self.live.returned_key = "VIP-LIVE-1"
        self.service.handle_update(make_callback(1, "new"))
        self.service.handle_update(make_callback(2, "newd:12"))
        self.service.handle_update(make_callback(3, "newv:12:5"))
        prompt = self.service.handle_update(make_callback(4, "newpx:12:5"))
        self.assertIn("Send custom key name", prompt)
        self.assertEqual(self.live.create_calls, [])
        reply = self.service.handle_update(make_update(5, "vip"))
        candidate, hours, devices = self.live.create_calls[0]
        self.assertRegex(candidate, r"^VIP-[0-9A-F]{8}-[0-9A-F]{8}$")
        self.assertEqual(hours, 12.0)
        self.assertEqual(devices, 5)
        self.assertEqual(self.legacy.create_calls[0][0], candidate)
        self.assertIn("VIP-LIVE-1", reply)
        self.assertIsNotNone(self.store.get_issued_key("VIP-LIVE-1"))
        activity = self.store.list_activity(1)
        self.assertEqual(activity[0]["action"], "create")
        self.assertEqual(activity[0]["target"], "VIP-LIVE-1")

    def test_custom_name_invalid_keeps_prompt_and_cancel_clears_it(self):
        self.service.handle_update(make_callback(1, "new"))
        self.service.handle_update(make_callback(2, "newd:12"))
        self.service.handle_update(make_callback(3, "newv:12:5"))
        self.service.handle_update(make_callback(4, "newpx:12:5"))
        bad = self.service.handle_update(make_update(5, "BAD!"))
        self.assertIn("Invalid key name", bad)
        self.assertEqual(self.live.create_calls, [])
        cancelled = self.service.handle_update(make_update(6, "/cancel"))
        self.assertIn("cancelled", cancelled)
        after = self.service.handle_update(make_update(7, "VIP"))
        self.assertIsNone(after)
        self.assertEqual(self.live.create_calls, [])

    def test_callback_extend_updates_both_systems_and_store(self):
        self.service.handle_update(make_update(1, "/new 24"))
        reply = self.service.handle_update(
            make_callback(2, "extd:M1NX-LIVE-1:24")
        )
        self.assertIn("extended", reply.lower())
        self.assertEqual(
            self.live_admin.renew_calls, [("M1NX-LIVE-1", 24.0)]
        )
        self.assertEqual(self.legacy.delete_calls, ["M1NX-LIVE-1"])
        last_create = self.legacy.create_calls[-1]
        self.assertEqual(last_create[0], "M1NX-LIVE-1")
        self.assertEqual(last_create[2], 1)
        record = self.store.get_issued_key("M1NX-LIVE-1")
        self.assertEqual(record["duration_hours"], 48.0)

    def test_extend_runs_legacy_and_live_admin_concurrently(self):
        self.service.handle_update(make_update(1, "/new 24"))
        probe = ConcurrencyProbe()
        wrap_with_probe(probe, self.legacy, "delete_key")
        wrap_with_probe(probe, self.live_admin, "renew_key")
        reply = self.service.handle_update(
            make_callback(2, "extd:M1NX-LIVE-1:24")
        )
        self.assertIn("extended", reply.lower())
        self.assertEqual(probe.max_active, 2)

    def test_extend_legacy_error_with_live_success_warns_partial(self):
        self.service.handle_update(make_update(1, "/new 24"))
        self.legacy.delete_error = legacy.LegacyError("rejected")
        reply = self.service.handle_update(
            make_callback(2, "extd:M1NX-LIVE-1:24")
        )
        self.assertIn("live was extended", reply.lower())
        self.assertIn("legacy admin", reply.lower())
        self.assertEqual(
            self.live_admin.renew_calls, [("M1NX-LIVE-1", 24.0)]
        )
        record = self.store.get_issued_key("M1NX-LIVE-1")
        self.assertEqual(record["duration_hours"], 24.0)

    def test_callback_change_devices_recreates_both_systems(self):
        self.service.handle_update(make_update(1, "/new 24"))
        reply = self.service.handle_update(
            make_callback(2, "devs:M1NX-LIVE-1:3")
        )
        self.assertIn("Devices updated", reply)
        self.assertEqual(self.legacy.delete_calls, ["M1NX-LIVE-1"])
        self.assertEqual(self.legacy.create_calls[-1][2], 3)
        self.assertEqual(self.live.delete_calls, ["M1NX-LIVE-1"])
        self.assertEqual(self.live.create_calls[-1][2], 3)
        record = self.store.get_issued_key("M1NX-LIVE-1")
        self.assertEqual(record["max_devices"], 3)

    def test_change_devices_runs_legacy_and_live_concurrently(self):
        self.service.handle_update(make_update(1, "/new 24"))
        probe = ConcurrencyProbe()
        wrap_with_probe(probe, self.legacy, "delete_key")
        wrap_with_probe(probe, self.live, "delete_key")
        reply = self.service.handle_update(
            make_callback(2, "devs:M1NX-LIVE-1:3")
        )
        self.assertIn("Devices updated", reply)
        self.assertEqual(probe.max_active, 2)

    def test_change_devices_legacy_error_with_live_success_warns_partial(self):
        self.service.handle_update(make_update(1, "/new 24"))
        self.legacy.delete_error = legacy.LegacyError("rejected")
        reply = self.service.handle_update(
            make_callback(2, "devs:M1NX-LIVE-1:3")
        )
        self.assertIn("live was updated", reply.lower())
        self.assertIn("legacy admin", reply.lower())
        self.assertEqual(self.live.create_calls[-1][2], 3)
        record = self.store.get_issued_key("M1NX-LIVE-1")
        self.assertEqual(record["max_devices"], 1)

    def test_callback_reset_and_toggle_call_both_admins(self):
        self.service.handle_update(make_update(1, "/new 24"))
        reset = self.service.handle_update(
            make_callback(2, "reset:M1NX-LIVE-1")
        )
        self.assertIn("reset", reset.lower())
        self.assertEqual(self.live_admin.reset_calls, ["M1NX-LIVE-1"])
        self.assertEqual(self.legacy.reset_calls, ["M1NX-LIVE-1"])
        toggle = self.service.handle_update(
            make_callback(3, "tog:M1NX-LIVE-1")
        )
        self.assertIn("toggled", toggle.lower())
        self.assertEqual(self.live_admin.toggle_calls, ["M1NX-LIVE-1"])
        self.assertEqual(self.legacy.toggle_calls, ["M1NX-LIVE-1"])

    def test_callback_delete_requires_confirmation_then_deletes(self):
        self.service.handle_update(make_update(1, "/new 24"))
        confirm = self.service.handle_update(
            make_callback(2, "del:M1NX-LIVE-1")
        )
        self.assertIn("Delete key", confirm)
        callbacks = [
            b["callback_data"]
            for row in confirm.reply_markup["inline_keyboard"]
            for b in row
        ]
        self.assertIn("delok:M1NX-LIVE-1", callbacks)
        self.assertEqual(self.live.delete_calls, [])
        deleted = self.service.handle_update(
            make_callback(3, "delok:M1NX-LIVE-1")
        )
        self.assertIn("deleted", deleted.lower())
        self.assertEqual(self.live.delete_calls, ["M1NX-LIVE-1"])
        self.assertEqual(self.legacy.delete_calls, ["M1NX-LIVE-1"])

    def test_callback_unauthorized_is_ignored_without_action(self):
        reply = self.service.handle_update(
            make_callback(1, "newv:24:1", sender=999)
        )
        self.assertIsNone(reply)
        self.assertEqual(self.live.create_calls, [])

    def test_keys_reply_has_manage_buttons(self):
        self.service.handle_update(make_update(1, "/new 24"))
        listed = self.service.handle_update(make_update(2, "/keys"))
        callbacks = [
            b.get("callback_data")
            for row in listed.reply_markup["inline_keyboard"]
            for b in row
            if "callback_data" in b
        ]
        self.assertIn("key:M1NX-LIVE-1", callbacks)
        self.assertIn("new", callbacks)

    def test_non_text_and_malformed_updates_are_ignored(self):
        self.assertIsNone(
            self.service.handle_update(
                {
                    "update_id": 1,
                    "message": {
                        "chat": {"id": 55},
                        "from": {"id": 123},
                    },
                }
            )
        )
        self.assertIsNone(
            self.service.handle_update(
                {
                    "update_id": 2,
                    "message": {
                        "text": "/new 24",
                        "chat": {"id": 55},
                        "from": {},
                    },
                }
            )
        )
        self.assertEqual(self.live.create_calls, [])

    def test_recover_pending_marks_unknown_and_warns(self):
        self.store.reserve_update(7, 55, "new")
        warnings = self.service.recover_pending()
        self.assertEqual(len(warnings), 1)
        chat_id, text = warnings[0]
        self.assertEqual(chat_id, 55)
        self.assertIn("may have created a key", text)
        self.assertEqual(self.service.recover_pending(), [])
        self.assertEqual(self.store.recover_pending_updates(), [])


    def test_db_admin_can_use_bot_and_owner_can_remove(self):
        self.assertIsNone(
            self.service.handle_update(make_update(1, "/new 24", sender=888))
        )
        added = self.service.handle_update(
            make_update(2, "/addadmin 888", sender=123)
        )
        self.assertIn("now a bot admin", added)
        self.service.handle_update(make_update(3, "/new 24", sender=888))
        self.assertEqual(len(self.live.create_calls), 1)
        not_owner = self.service.handle_update(
            make_update(4, "/addadmin 777", sender=888)
        )
        self.assertEqual(not_owner, "Owner only.")
        removed = self.service.handle_update(
            make_update(5, "/removeadmin 888", sender=123)
        )
        self.assertIn("removed", removed.lower())
        self.assertIsNone(
            self.service.handle_update(make_update(6, "/new 24", sender=888))
        )

    def test_forwarded_message_offers_admin_add(self):
        update = make_update(1, "hello")
        update["message"]["forward_from"] = {"id": 888}
        reply = self.service.handle_update(update)
        self.assertIn("Add user 888", reply)
        added = self.service.handle_update(make_callback(2, "admok:888"))
        self.assertIn("now a bot admin", added)
        self.assertTrue(self.store.is_admin(888))

    def test_keys_hide_expired_and_deleted(self):
        now = int(time.time())
        self.store.record_issued_key(
            "M1NX-ACTIVE", 24, 1, "", 123, expires_at=now + 3600
        )
        self.store.record_issued_key(
            "M1NX-OLD", 24, 1, "", 123, expires_at=now - 10
        )
        self.store.record_issued_key(
            "M1NX-GONE", 24, 1, "", 123, expires_at=now + 3600
        )
        self.store.mark_key_deleted("M1NX-GONE")
        reply = self.service.handle_update(make_update(1, "/keys"))
        self.assertIn("M1NX-ACTIVE", reply)
        self.assertNotIn("M1NX-OLD", reply)
        self.assertNotIn("M1NX-GONE", reply)

    def test_expired_keys_page_lists_expired_and_offers_extend(self):
        now = int(time.time())
        self.store.record_issued_key(
            "M1NX-ACTIVE", 24, 1, "", 123, expires_at=now + 3600
        )
        self.store.record_issued_key(
            "M1NX-OLD", 24, 2, "", 123, expires_at=now - 120
        )
        self.store.record_issued_key(
            "M1NX-GONE", 24, 1, "", 123, expires_at=now - 60
        )
        self.store.mark_key_deleted("M1NX-GONE")
        page = self.service.handle_update(make_callback(1, "expired"))
        self.assertIn("Expired Keys (1)", page)
        self.assertIn("M1NX-OLD", page)
        self.assertNotIn("M1NX-ACTIVE", page)
        self.assertNotIn("M1NX-GONE", page)
        callbacks = [
            b["callback_data"]
            for row in page.reply_markup["inline_keyboard"]
            for b in row
            if "callback_data" in b
        ]
        self.assertIn("ext:M1NX-OLD", callbacks)
        self.assertIn("key:M1NX-OLD", callbacks)
        text = self.service.handle_update(make_update(2, "/expired"))
        self.assertIn("M1NX-OLD", text)

    def test_extend_expired_key_reactivates_it(self):
        now = int(time.time())
        self.store.record_issued_key(
            "M1NX-OLD", 24, 2, "", 123, expires_at=now - 7200
        )
        menu = self.service.handle_update(make_callback(1, "ext:M1NX-OLD"))
        self.assertIn("Extend M1NX-OLD", menu)
        reply = self.service.handle_update(
            make_callback(2, "extd:M1NX-OLD:24")
        )
        self.assertIn("extended", reply.lower())
        self.assertEqual(self.live_admin.renew_calls, [("M1NX-OLD", 24.0)])
        self.assertEqual(self.legacy.delete_calls, ["M1NX-OLD"])
        self.assertEqual(self.legacy.create_calls[-1][0], "M1NX-OLD")
        self.assertEqual(self.legacy.create_calls[-1][2], 2)
        record = self.store.get_issued_key("M1NX-OLD")
        self.assertGreater(record["expires_at"], now)
        self.assertEqual(record["duration_hours"], 48.0)
        active = self.store.list_active_keys(limit=10, now=now)
        self.assertEqual([item["key_name"] for item in active], ["M1NX-OLD"])
        self.assertEqual(self.store.count_expired_keys(now=now), 0)

    def test_expired_keys_page_empty(self):
        reply = self.service.handle_update(make_callback(1, "expired"))
        self.assertEqual(reply, "No expired keys.")

    def test_bulk_delete_requires_confirm_and_deletes_all_active(self):
        now = int(time.time())
        self.store.record_issued_key(
            "M1NX-A", 24, 1, "", 123, expires_at=now + 3600
        )
        self.store.record_issued_key(
            "M1NX-B", 24, 1, "", 123, expires_at=now + 3600
        )
        confirm = self.service.handle_update(make_callback(1, "alldel"))
        self.assertIn("Delete all active keys", confirm)
        self.assertEqual(self.live.delete_calls, [])
        done = self.service.handle_update(make_callback(2, "allok:del"))
        self.assertIn("2 ok", done)
        self.assertEqual(sorted(self.live.delete_calls), ["M1NX-A", "M1NX-B"])
        self.assertIsNotNone(self.store.get_issued_key("M1NX-A")["deleted_at"])

    def test_bulk_reset_via_allok(self):
        now = int(time.time())
        self.store.record_issued_key(
            "M1NX-A", 24, 1, "", 123, expires_at=now + 3600
        )
        done = self.service.handle_update(make_callback(1, "allok:reset"))
        self.assertIn("1 ok", done)
        self.assertEqual(self.live_admin.reset_calls, ["M1NX-A"])
        self.assertEqual(self.legacy.reset_calls, ["M1NX-A"])

    def test_bulk_extend_applies_to_all_active(self):
        now = int(time.time())
        self.store.record_issued_key(
            "M1NX-A", 24, 1, "", 123, expires_at=now + 3600
        )
        self.store.record_issued_key(
            "M1NX-B", 24, 1, "", 123, expires_at=now + 3600
        )
        done = self.service.handle_update(make_callback(1, "allextd:24"))
        self.assertIn("2 ok", done)
        self.assertEqual(
            sorted(self.live_admin.renew_calls),
            [("M1NX-A", 24.0), ("M1NX-B", 24.0)],
        )

    def test_cleanup_removes_expired_and_deleted_keys(self):
        now = int(time.time())
        self.store.record_issued_key(
            "M1NX-OLD", 24, 1, "", 123, expires_at=now - 10
        )
        self.store.record_issued_key(
            "M1NX-ACTIVE", 24, 1, "", 123, expires_at=now + 3600
        )
        self.store.record_issued_key(
            "M1NX-GONE", 24, 1, "", 123, expires_at=now + 3600
        )
        self.store.mark_key_deleted("M1NX-GONE")
        confirm = self.service.handle_update(make_callback(1, "clean"))
        self.assertIn("Clean up 2 key(s)", confirm)
        done = self.service.handle_update(make_callback(2, "cleanok"))
        self.assertIn("Removed 2 key(s)", done)
        self.assertIsNone(self.store.get_issued_key("M1NX-OLD"))
        self.assertIsNone(self.store.get_issued_key("M1NX-GONE"))
        self.assertIsNotNone(self.store.get_issued_key("M1NX-ACTIVE"))
        self.assertEqual(self.live.delete_calls, ["M1NX-OLD"])
        self.assertEqual(self.legacy.delete_calls, ["M1NX-OLD"])

    def test_maintenance_purges_stale_keys(self):
        now = int(time.time())
        self.store.record_issued_key(
            "M1NX-OLD", 24, 1, "", 123, expires_at=now - 3 * 86400
        )
        self.store.record_issued_key(
            "M1NX-RECENT", 24, 1, "", 123, expires_at=now - 10
        )
        self.assertEqual(self.service.maintenance(), 1)
        self.assertIsNone(self.store.get_issued_key("M1NX-OLD"))
        self.assertIsNotNone(self.store.get_issued_key("M1NX-RECENT"))

    def test_home_panel_shows_owner_stats_and_all_buttons(self):
        self.service.handle_update(make_update(1, "/new 24"))
        reply = self.service.handle_update(make_update(2, "/start"))
        self.assertIn("Admin Control Panel", reply)
        self.assertIn("Role: Owner", reply)
        self.assertIn("Active keys: 1", reply)
        callbacks = [
            button.get("callback_data")
            for row in reply.reply_markup["inline_keyboard"]
            for button in row
            if "callback_data" in button
        ]
        for expected in (
            "new",
            "keys",
            "all",
            "clean",
            "admins",
            "settings",
            "home",
            "help",
        ):
            self.assertIn(expected, callbacks)

    def test_every_main_menu_button_returns_a_keyboard(self):
        for index, data in enumerate(
            ("home", "new", "keys", "all", "admins", "settings", "help", "clean")
        ):
            with self.subTest(data=data):
                reply = self.service.handle_update(make_callback(index + 1, data))
                self.assertIsNotNone(reply)
                self.assertIsNotNone(getattr(reply, "reply_markup", None))

    def test_callback_error_keeps_navigation_keyboard(self):
        reply = self.service.handle_update(
            make_callback(1, "del:M1NX-NOT-ISSUED")
        )
        self.assertIn("not issued", reply.lower())
        self.assertIsNotNone(reply.reply_markup)

    def test_settings_panel_shows_limits_and_navigation(self):
        reply = self.service.handle_update(make_callback(1, "settings"))
        self.assertIn("Settings", reply)
        self.assertIn("Max key duration: 8760", reply)
        self.assertIn("Max devices: 100", reply)
        self.assertIn("Bulk limit: 25", reply)
        callbacks = [
            button.get("callback_data")
            for row in reply.reply_markup["inline_keyboard"]
            for button in row
        ]
        self.assertIn("home", callbacks)
        self.assertIn("help", callbacks)

    def test_admin_panel_is_read_only_for_non_owner_admin(self):
        self.store.add_admin(888, 123)
        home = self.service.handle_update(make_update(1, "/start", sender=888))
        self.assertIn("Admin Control Panel", home)
        self.assertIn("Role: Admin", home)
        admins = self.service.handle_update(
            make_update(2, "/admins", sender=888)
        )
        self.assertIn("Only owners can add or remove admins.", admins)
        callbacks = [
            button.get("callback_data")
            for row in admins.reply_markup["inline_keyboard"]
            for button in row
            if "callback_data" in button
        ]
        self.assertNotIn("admadd", callbacks)
        self.assertFalse(any(cb.startswith("admrm") for cb in callbacks))

    def test_keys_pagination_callbacks(self):
        now = int(time.time())
        for index in range(7):
            self.store.record_issued_key(
                "M1NX-PAGE-{:04d}".format(index),
                24,
                1,
                "",
                123,
                expires_at=now + 3600 + index,
            )
        page0 = self.service.handle_update(make_callback(1, "keys"))
        self.assertIn("Page 1/2", page0)
        callbacks0 = [
            button.get("callback_data")
            for row in page0.reply_markup["inline_keyboard"]
            for button in row
            if "callback_data" in button
        ]
        self.assertIn("keysp:1", callbacks0)
        self.assertNotIn("M1NX-PAGE-0006", page0)
        page1 = self.service.handle_update(make_callback(2, "keysp:1"))
        self.assertIn("Page 2/2", page1)
        self.assertIn("M1NX-PAGE-0006", page1)
        callbacks1 = [
            button.get("callback_data")
            for row in page1.reply_markup["inline_keyboard"]
            for button in row
            if "callback_data" in button
        ]
        self.assertIn("keysp:0", callbacks1)

    def test_key_detail_shows_status_and_metadata(self):
        self.service.handle_update(make_update(1, "/new 24 3"))
        reply = self.service.handle_update(
            make_callback(2, "key:M1NX-LIVE-1")
        )
        self.assertIn("Key Details", reply)
        self.assertIn("M1NX-LIVE-1", reply)
        self.assertIn("Status: Active", reply)
        self.assertIn("Max devices: 3", reply)
        self.assertIn("Issued by: 123", reply)

    def test_activity_log_records_who_did_which_action(self):
        self.store.add_admin(888, 123)
        self.service.handle_update(make_update(1, "/new 24", sender=888))
        self.service.handle_update(
            make_callback(2, "extd:M1NX-LIVE-1:24", sender=888)
        )
        self.service.handle_update(
            make_callback(3, "delok:M1NX-LIVE-1", sender=888)
        )
        rows = self.store.list_activity()
        self.assertEqual(
            [(row["action"], row["actor_id"], row["target"]) for row in rows],
            [
                ("delete", 888, "M1NX-LIVE-1"),
                ("extend", 888, "M1NX-LIVE-1"),
                ("create", 888, "M1NX-LIVE-1"),
            ],
        )

    def test_activity_panel_is_owner_only_and_paginates(self):
        self.store.add_admin(888, 123)
        self.service.handle_update(make_update(1, "/new 24", sender=888))
        denied = self.service.handle_update(
            make_callback(2, "act", sender=888)
        )
        self.assertIn("Owner only.", denied)
        home = self.service.handle_update(make_update(3, "/start", sender=123))
        callbacks = [
            button.get("callback_data")
            for row in home.reply_markup["inline_keyboard"]
            for button in row
            if "callback_data" in button
        ]
        self.assertIn("act", callbacks)
        for index in range(9):
            self.store.log_activity(888, "extend", "M1NX-LIVE-1", "+24h")
        page0 = self.service.handle_update(make_callback(4, "act", sender=123))
        self.assertIn("Activity Log", page0)
        self.assertIn("Page 1/2", page0)
        self.assertNotIn("create", page0)
        self.assertNotIn("Page 2/2", page0)
        page1 = self.service.handle_update(
            make_callback(5, "actp:1", sender=123)
        )
        self.assertIn("Page 2/2", page1)
        self.assertIn("admin 888", page1)
        self.assertIn("create", page1)

    def test_admin_add_and_remove_are_logged(self):
        self.service.handle_update(make_update(1, "/addadmin 777"))
        self.service.handle_update(make_update(2, "/removeadmin 777"))
        actions = [row["action"] for row in self.store.list_activity()]
        self.assertIn("admin_add", actions)
        self.assertIn("admin_remove", actions)


if __name__ == "__main__":
    unittest.main()
