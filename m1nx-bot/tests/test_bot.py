import logging
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import bot
import commands
import config
import live
import store
import telegram


PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BOT_PY = os.path.join(PROJECT_DIR, "bot.py")

BASE_ENV = {
    "TELEGRAM_BOT_TOKEN": "123456:telegram-secret-token",
    "TELEGRAM_ADMIN_IDS": "123",
    "LIVE_BOT_API_KEY": "live-secret-api-key-123",
    "LEGACY_ADMIN_PASSWORD": "legacy-secret-password-123",
    "LIVE_ADMIN_PASSWORD": "live-admin-secret-password-123",
    "LIVE_API_URL": "https://api.example.test/bot?bot_api=1",
    "LEGACY_ADMIN_URL": "https://legacy.example.test/panel",
    "LIVE_ADMIN_URL": "https://live.example.test/panel",
    "BOT_MAX_DURATION_HOURS": "8760",
    "BOT_MAX_DEVICES": "100",
    "BOT_REQUEST_TIMEOUT": "20",
}


class FakeTelegram:
    def __init__(self):
        self.updates = []
        self.sent = []
        self.reply_markups = []
        self.offset_calls = []
        self.fail_chat_ids = set()
        self.answered_callbacks = []
        self.edited = []
        self.fail_edit = False

    def get_updates(self, offset=None, poll_timeout=25):
        self.offset_calls.append((offset, poll_timeout))
        return list(self.updates)

    def answer_callback_query(self, callback_query_id, text=None):
        self.answered_callbacks.append((callback_query_id, text))
        return True

    def send_message(self, chat_id, text, reply_markup=None):
        if chat_id in self.fail_chat_ids:
            raise telegram.TelegramError("send failed")
        self.sent.append((chat_id, text))
        self.reply_markups.append(reply_markup)
        return {"message_id": len(self.sent)}

    def edit_message_text(
        self, chat_id, message_id, text, reply_markup=None
    ):
        if self.fail_edit:
            raise telegram.TelegramError("edit failed")
        self.edited.append((chat_id, message_id, text, reply_markup))
        return {"message_id": message_id}


class FakeLive:
    def __init__(self):
        self.create_calls = []
        self.delete_calls = []
        self.returned_key = "M1NX-LIVE-1"

    def create_key(self, key_name, duration_hours, max_devices):
        self.create_calls.append((key_name, duration_hours, max_devices))
        return {
            "key_name": self.returned_key,
            "expires_formatted": "2026-12-22 00:00:00",
        }

    def delete_key(self, key_name):
        self.delete_calls.append(key_name)
        return {"success": True, "deleted_key": key_name}


def make_config(**overrides):
    values = {
        "telegram_bot_token": "123456:telegram-secret-token",
        "telegram_admin_ids": frozenset({123}),
        "live_bot_api_key": "live-secret-api-key-123",
        "live_api_url": "https://api.example.test/bot?bot_api=1",
        "legacy_admin_url": "https://legacy.example.test/panel",
        "live_admin_url": "https://live.example.test/panel",
        "max_duration_hours": 8760.0,
        "max_devices": 100,
        "request_timeout": 20.0,
    }
    values.update(overrides)
    return config.Config(**values)


def make_update(update_id, text, sender=123, chat=5):
    return {
        "update_id": update_id,
        "message": {
            "text": text,
            "chat": {"id": chat},
            "from": {"id": sender},
        },
    }


def write_env(directory, values=None, mode=0o600):
    path = os.path.join(directory, "config.env")
    data = dict(BASE_ENV if values is None else values)
    with open(path, "w", encoding="utf-8") as handle:
        for key, value in data.items():
            handle.write("{}={}\n".format(key, value))
    os.chmod(path, mode)
    return path


class BotLoopTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = store.Store(os.path.join(self.tmp.name, "bot.sqlite"))
        self.addCleanup(self.store.close)
        self.telegram = FakeTelegram()
        self.live = FakeLive()
        self.service = commands.BotService(make_config(), self.store, self.live)

    def test_process_help_update_sends_reply_and_stores_offset(self):
        self.telegram.updates = [make_update(10, "/help")]
        count = bot.process_available_updates(
            self.service, self.telegram, self.store
        )
        self.assertEqual(count, 1)
        self.assertEqual(len(self.telegram.sent), 1)
        chat_id, reply = self.telegram.sent[0]
        self.assertEqual(chat_id, 5)
        self.assertIn("/new <duration> [max_devices]", reply)
        self.assertEqual(self.store.get_meta("telegram_offset"), "11")

    def test_unauthorized_update_is_ignored_and_advances_offset(self):
        self.telegram.updates = [make_update(10, "/new 24", sender=999)]
        runtime_offset = {}
        count = bot.process_available_updates(
            self.service,
            self.telegram,
            self.store,
            runtime_offset=runtime_offset,
        )
        self.assertEqual(count, 1)
        self.assertEqual(self.telegram.sent, [])
        self.assertEqual(self.store.get_meta("telegram_offset"), "11")
        self.assertEqual(runtime_offset.get("offset"), 11)
        self.assertEqual(self.live.create_calls, [])
        self.assertEqual(self.store.recover_pending_updates(), [])

    def test_process_new_update_sends_copy_key_button(self):
        self.telegram.updates = [make_update(10, "/new 24")]
        bot.process_available_updates(self.service, self.telegram, self.store)
        self.assertEqual(len(self.telegram.sent), 1)
        markup = self.telegram.reply_markups[0]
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

    def test_callback_update_answers_and_sends_menu(self):
        self.telegram.updates = [
            {
                "update_id": 20,
                "callback_query": {
                    "id": "cb-20",
                    "data": "new",
                    "from": {"id": 123},
                    "message": {"chat": {"id": 5}},
                },
            }
        ]
        count = bot.process_available_updates(
            self.service, self.telegram, self.store
        )
        self.assertEqual(count, 1)
        self.assertEqual(self.telegram.answered_callbacks, [("cb-20", None)])
        self.assertEqual(len(self.telegram.sent), 1)
        self.assertEqual(self.telegram.sent[0][0], 5)
        self.assertIn("Choose duration", self.telegram.sent[0][1])
        self.assertEqual(self.store.get_meta("telegram_offset"), "21")

    def test_callback_update_edits_same_message_in_place(self):
        self.telegram.updates = [
            {
                "update_id": 21,
                "callback_query": {
                    "id": "cb-21",
                    "data": "new",
                    "from": {"id": 123},
                    "message": {"chat": {"id": 5}, "message_id": 77},
                },
            }
        ]
        count = bot.process_available_updates(
            self.service, self.telegram, self.store
        )
        self.assertEqual(count, 1)
        self.assertEqual(self.telegram.answered_callbacks, [("cb-21", None)])
        self.assertEqual(self.telegram.sent, [])
        self.assertEqual(len(self.telegram.edited), 1)
        chat_id, message_id, text, markup = self.telegram.edited[0]
        self.assertEqual(chat_id, 5)
        self.assertEqual(message_id, 77)
        self.assertIn("Choose duration", text)
        self.assertIn("New Key", text)
        self.assertIsNotNone(markup)
        self.assertEqual(self.telegram.reply_markups, [])
        self.assertEqual(self.store.get_meta("telegram_offset"), "22")

    def test_callback_edit_failure_falls_back_to_send(self):
        self.telegram.fail_edit = True
        self.telegram.updates = [
            {
                "update_id": 22,
                "callback_query": {
                    "id": "cb-22",
                    "data": "new",
                    "from": {"id": 123},
                    "message": {"chat": {"id": 5}, "message_id": 78},
                },
            }
        ]
        bot.process_available_updates(self.service, self.telegram, self.store)
        self.assertEqual(self.telegram.edited, [])
        self.assertEqual(len(self.telegram.sent), 1)
        self.assertIn("Choose duration", self.telegram.sent[0][1])

    def test_start_opens_admin_panel_with_live_counts(self):
        self.telegram.updates = [
            make_update(30, "/new 24"),
            make_update(31, "/start"),
            make_update(32, "/admin"),
        ]
        bot.process_available_updates(self.service, self.telegram, self.store)
        self.assertEqual(len(self.telegram.sent), 3)
        panel = self.telegram.sent[1][1]
        self.assertIn("Admin Control Panel", panel)
        self.assertIn("Role: Owner", panel)
        self.assertIn("Active keys: 1", panel)
        markup = self.telegram.reply_markups[1]
        callbacks = [
            button.get("callback_data")
            for row in markup["inline_keyboard"]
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
        self.assertIn("Admin Control Panel", self.telegram.sent[2][1])

    def test_duplicate_update_is_not_sent_or_created_twice(self):
        update = make_update(10, "/new 24")
        self.telegram.updates = [update]
        bot.process_available_updates(self.service, self.telegram, self.store)
        self.assertEqual(len(self.telegram.sent), 1)
        self.assertEqual(len(self.live.create_calls), 1)

        bot.process_available_updates(self.service, self.telegram, self.store)
        self.assertEqual(len(self.telegram.sent), 1)
        self.assertEqual(len(self.live.create_calls), 1)

    def test_run_once_recovers_pending_update_even_with_empty_updates(self):
        self.store.reserve_update(7, 5, "new")
        self.telegram.updates = []
        count = bot.run_once(make_config(), self.store, self.telegram, self.service)
        self.assertEqual(count, 0)
        self.assertEqual(len(self.telegram.sent), 1)
        chat_id, text = self.telegram.sent[0]
        self.assertEqual(chat_id, 5)
        self.assertIn("may have created a key", text)

    def test_send_failure_does_not_stop_next_update(self):
        self.telegram.fail_chat_ids.add(5)
        self.telegram.updates = [
            make_update(10, "/help", chat=5),
            make_update(11, "/help", chat=6),
        ]
        count = bot.process_available_updates(
            self.service, self.telegram, self.store
        )
        self.assertEqual(count, 2)
        self.assertEqual(len(self.telegram.sent), 1)
        self.assertEqual(self.telegram.sent[0][0], 6)
        self.assertEqual(self.store.get_meta("telegram_offset"), "12")

    def test_logger_mode_and_no_secrets_logged(self):
        log_path = os.path.join(self.tmp.name, "logs", "bot.log")
        logger = bot.setup_logger(log_path)
        self.addCleanup(self._clear_logger, logger)
        setup_logger_called = logger
        self.assertEqual(
            stat.S_IMODE(os.stat(log_path).st_mode),
            0o600,
        )
        self.assertIsNotNone(setup_logger_called)
        service = commands.BotService(
            make_config(),
            self.store,
            FakeLiveWithKey("M1NX-SECRET-ISSUED"),
        )
        service.handle_update(make_update(100, "/new 24"))
        for handler in logger.handlers:
            handler.flush()
        with open(log_path, "r", encoding="utf-8") as handle:
            contents = handle.read()
        self.assertNotIn("123456:telegram-secret-token", contents)
        self.assertNotIn("live-secret-api-key-123", contents)
        self.assertNotIn("M1NX-SECRET-ISSUED", contents)
        self.assertIn("outcome=created", contents)

    def _clear_logger(self, logger):
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()


class FakeLiveWithKey(FakeLive):
    def __init__(self, key_name):
        super().__init__()
        self.returned_key = key_name


class BotCliTest(unittest.TestCase):
    def run_cli(self, *args, env=None):
        return subprocess.run(
            [sys.executable, BOT_PY, *args],
            cwd=PROJECT_DIR,
            capture_output=True,
            text=True,
            timeout=30,
            env=env,
        )

    def test_init_only_creates_db_and_private_log_without_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_path = write_env(tmp)
            data_dir = os.path.join(tmp, "data")
            result = self.run_cli(
                "--init-only", "--config", config_path, "--data-dir", data_dir
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("M1NX Telegram bot configuration valid.", result.stdout)
            self.assertNotIn("123456:telegram-secret-token", result.stdout)
            self.assertNotIn("live-secret-api-key-123", result.stdout)
            self.assertTrue(os.path.exists(os.path.join(data_dir, "bot.sqlite")))
            log_path = os.path.join(data_dir, "bot.log")
            self.assertTrue(os.path.exists(log_path))
            self.assertEqual(stat.S_IMODE(os.stat(log_path).st_mode), 0o600)
            self.assertFalse(os.path.exists(os.path.join(data_dir, "bot.pid")))

    def test_init_only_rejects_bad_config_mode_without_leaking_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_path = write_env(tmp, mode=0o644)
            data_dir = os.path.join(tmp, "data")
            result = self.run_cli(
                "--init-only", "--config", config_path, "--data-dir", data_dir
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("123456:telegram-secret-token", result.stderr)
            self.assertNotIn("live-secret-api-key-123", result.stderr)
            self.assertNotIn("123456:telegram-secret-token", result.stdout)
            self.assertFalse(os.path.exists(os.path.join(data_dir, "bot.sqlite")))

    def test_github_state_flag_wires_encrypted_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_path = write_env(tmp)
            data_dir = os.path.join(tmp, "data")
            workspace = os.path.join(tmp, "workspace")

            class FakeStore:
                def __init__(self):
                    self.closed = False

                def close(self):
                    self.closed = True

            fake_store = FakeStore()
            with mock.patch.object(
                bot.github_state,
                "open_github_store_from_env",
                return_value=fake_store,
            ) as open_fn:
                with mock.patch.dict(
                    os.environ, {"GITHUB_WORKSPACE": workspace}, clear=False
                ):
                    result = bot.main(
                        [
                            "--init-only",
                            "--github-state",
                            "--config",
                            config_path,
                            "--data-dir",
                            data_dir,
                        ]
                    )
            self.assertEqual(result, 0)
            self.assertTrue(fake_store.closed)
            open_fn.assert_called_once_with(
                os.path.join(data_dir, "bot.sqlite"), workspace
            )

    def test_github_state_flag_refuses_missing_env_without_creating_db(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_path = write_env(tmp)
            data_dir = os.path.join(tmp, "data")
            env = {
                key: value
                for key, value in os.environ.items()
                if key
                not in {
                    "GITHUB_REPOSITORY",
                    "GITHUB_TOKEN",
                    "GITHUB_BRANCH",
                    "STATE_ENCRYPTION_KEY",
                    "GITHUB_WORKSPACE",
                }
            }
            result = self.run_cli(
                "--github-state",
                "--init-only",
                "--config",
                config_path,
                "--data-dir",
                data_dir,
                env=env,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("123456:telegram-secret-token", result.stderr)
            self.assertNotIn("live-secret-api-key-123", result.stderr)
            self.assertFalse(os.path.exists(os.path.join(data_dir, "bot.sqlite")))

    def test_init_only_missing_required_setting_creates_no_db(self):
        with tempfile.TemporaryDirectory() as tmp:
            values = dict(BASE_ENV)
            del values["TELEGRAM_ADMIN_IDS"]
            config_path = write_env(tmp, values=values)
            data_dir = os.path.join(tmp, "data")
            result = self.run_cli(
                "--init-only", "--config", config_path, "--data-dir", data_dir
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("123456:telegram-secret-token", result.stderr)
            self.assertNotIn("live-secret-api-key-123", result.stderr)
            self.assertFalse(os.path.exists(os.path.join(data_dir, "bot.sqlite")))


if __name__ == "__main__":
    unittest.main()
