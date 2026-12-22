import os
import tempfile
import unittest

import config


BASE_ENV = {
    "TELEGRAM_BOT_TOKEN": "123456:telegram-secret-token",
    "TELEGRAM_ADMIN_IDS": "123, 456",
    "LIVE_BOT_API_KEY": "live-secret-api-key",
    "LEGACY_ADMIN_PASSWORD": "legacy-secret-password",
    "LIVE_ADMIN_PASSWORD": "live-admin-secret-password",
    "LIVE_API_URL": "https://api.example.test/bot?bot_api=1",
    "LEGACY_ADMIN_URL": "https://legacy.example.test/panel",
    "LIVE_ADMIN_URL": "https://live.example.test/panel",
    "BOT_MAX_DURATION_HOURS": "8760",
    "BOT_MAX_DEVICES": "100",
    "BOT_REQUEST_TIMEOUT": "20",
}


class ConfigTest(unittest.TestCase):
    def write_env(self, values=None, mode=0o600):
        directory = tempfile.mkdtemp()
        self.addCleanup(lambda: os.chmod(directory, 0o700))
        path = os.path.join(directory, "config.env")
        data = dict(BASE_ENV if values is None else values)
        with open(path, "w", encoding="utf-8") as handle:
            for key, value in data.items():
                handle.write("{}={}\n".format(key, value))
        os.chmod(path, mode)
        return path

    def test_loads_valid_config_and_defaults(self):
        path = self.write_env()
        loaded = config.load_config(path)
        self.assertEqual(loaded.telegram_bot_token, "123456:telegram-secret-token")
        self.assertEqual(loaded.telegram_admin_ids, frozenset({123, 456}))
        self.assertEqual(loaded.live_bot_api_key, "live-secret-api-key")
        self.assertEqual(loaded.legacy_admin_password, "legacy-secret-password")
        self.assertEqual(
            loaded.live_admin_password, "live-admin-secret-password"
        )
        self.assertEqual(
            loaded.live_api_url,
            "https://api.example.test/bot?bot_api=1",
        )
        self.assertEqual(
            loaded.legacy_admin_url,
            "https://legacy.example.test/panel",
        )
        self.assertEqual(
            loaded.live_admin_url,
            "https://live.example.test/panel",
        )
        self.assertEqual(loaded.max_duration_hours, 8760.0)
        self.assertEqual(loaded.max_devices, 100)
        self.assertEqual(loaded.request_timeout, 20.0)

    def test_missing_file_raises(self):
        with self.assertRaises(config.ConfigError):
            config.load_config("/nonexistent/m1nx-bot/config.env")

    def test_rejects_world_readable_mode_without_leaking_secrets(self):
        path = self.write_env(mode=0o644)
        with self.assertRaises(config.ConfigError) as raised:
            config.load_config(path)
        message = str(raised.exception)
        self.assertNotIn("telegram-secret-token", message)
        self.assertNotIn("live-secret-api-key", message)

    def test_requires_admin_ids_and_validates_numbers(self):
        values = dict(BASE_ENV)
        del values["TELEGRAM_ADMIN_IDS"]
        with self.assertRaises(config.ConfigError):
            config.load_config(self.write_env(values))
        values = dict(BASE_ENV)
        values["TELEGRAM_ADMIN_IDS"] = "abc"
        with self.assertRaises(config.ConfigError):
            config.load_config(self.write_env(values))
        values["TELEGRAM_ADMIN_IDS"] = "123,,456"
        with self.assertRaises(config.ConfigError):
            config.load_config(self.write_env(values))

    def test_requires_https_live_endpoint_with_bot_api_flag(self):
        for url in (
            "http://api.example.test/bot?bot_api=1",
            "https://api.example.test/bot",
            "https://api.example.test/bot?bot_api=0",
            "https://api.example.test/bot?bot_api=1&bot_api=2",
        ):
            values = dict(BASE_ENV)
            values["LIVE_API_URL"] = url
            with self.assertRaises(config.ConfigError):
                config.load_config(self.write_env(values))
        values = dict(BASE_ENV)
        values["LIVE_API_URL"] = "https://api.example.test/any/path?bot_api=1"
        loaded = config.load_config(self.write_env(values))
        self.assertEqual(
            loaded.live_api_url,
            "https://api.example.test/any/path?bot_api=1",
        )

    def test_requires_https_for_panel_endpoints_and_presence(self):
        for key in ("LIVE_API_URL", "LEGACY_ADMIN_URL", "LIVE_ADMIN_URL"):
            values = dict(BASE_ENV)
            del values[key]
            with self.assertRaises(config.ConfigError):
                config.load_config(self.write_env(values))
        for key in ("LEGACY_ADMIN_URL", "LIVE_ADMIN_URL"):
            values = dict(BASE_ENV)
            values[key] = "http://panel.example.test/panel"
            with self.assertRaises(config.ConfigError):
                config.load_config(self.write_env(values))

    def test_rejects_zero_limits(self):
        values = dict(BASE_ENV)
        values["BOT_MAX_DEVICES"] = "0"
        with self.assertRaises(config.ConfigError):
            config.load_config(self.write_env(values))
        values = dict(BASE_ENV)
        values["BOT_MAX_DURATION_HOURS"] = "0"
        with self.assertRaises(config.ConfigError):
            config.load_config(self.write_env(values))

    def test_rejects_unknown_and_duplicate_keys(self):
        values = dict(BASE_ENV)
        values["TYPO_KEY"] = "1"
        with self.assertRaises(config.ConfigError):
            config.load_config(self.write_env(values))
        directory = tempfile.mkdtemp()
        path = os.path.join(directory, "config.env")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("TELEGRAM_BOT_TOKEN=a\nTELEGRAM_BOT_TOKEN=b\n")
        os.chmod(path, 0o600)
        with self.assertRaises(config.ConfigError):
            config.load_config(path)


if __name__ == "__main__":
    unittest.main()
