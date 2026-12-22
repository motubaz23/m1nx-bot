from __future__ import annotations

import logging
import math
import re
import secrets
import time

from config import Config
from legacy import LegacyError, LegacyTimeout
from live import LiveError, LiveTimeout
from store import Store


LOGGER = logging.getLogger("m1nx_bot")
UNAUTHORIZED_REPLY = "Not authorized."

DURATION_PRESETS = (
    (1, "1h"),
    (2, "2h"),
    (6, "6h"),
    (12, "12h"),
    (24, "24h"),
    (72, "3d"),
    (168, "7d"),
    (720, "30d"),
)
DEVICE_PRESETS = (1, 2, 3, 5, 10, 25, 50, 100)
EXTEND_PRESETS = (1, 12, 24, 72, 168, 720)


class Reply(str):
    def __new__(cls, text: str, reply_markup: dict | None = None):
        obj = super().__new__(cls, text)
        obj.reply_markup = reply_markup
        return obj


def main_menu_markup() -> dict:
    return {
        "inline_keyboard": [
            [
                {"text": "New key", "callback_data": "new"},
                {"text": "My keys", "callback_data": "keys"},
            ],
            [{"text": "Help", "callback_data": "help"}],
        ]
    }


def copy_key_markup(key_name: str) -> dict:
    return key_action_markup(key_name)


def key_action_markup(key_name: str) -> dict:
    key = str(key_name)
    return {
        "inline_keyboard": [
            [{"text": "Copy key", "copy_text": {"text": key}}],
            [
                {"text": "Extend", "callback_data": "ext:" + key},
                {"text": "Devices", "callback_data": "dev:" + key},
            ],
            [
                {"text": "Reset devices", "callback_data": "reset:" + key},
                {"text": "Toggle on/off", "callback_data": "tog:" + key},
            ],
            [
                {"text": "Delete", "callback_data": "del:" + key},
                {"text": "New key", "callback_data": "new"},
            ],
            [{"text": "My keys", "callback_data": "keys"}],
        ]
    }


def duration_markup(max_hours: float) -> dict:
    buttons = [
        {"text": label, "callback_data": "newd:{}".format(hours)}
        for hours, label in DURATION_PRESETS
        if hours <= max_hours
    ]
    if not buttons:
        buttons = [
            {"text": "1h", "callback_data": "newd:1"}
        ]
    rows = [buttons[i:i + 4] for i in range(0, len(buttons), 4)]
    rows.append([{"text": "Cancel", "callback_data": "help"}])
    return {"inline_keyboard": rows}


def devices_markup(hours: float, max_devices: int) -> dict:
    buttons = [
        {
            "text": "{} device{}".format(devices, "" if devices == 1 else "s"),
            "callback_data": "newv:{}:{}".format(_format_number(hours), devices),
        }
        for devices in DEVICE_PRESETS
        if devices <= max_devices
    ]
    if not buttons:
        buttons = [
            {
                "text": "1 device",
                "callback_data": "newv:{}:1".format(_format_number(hours)),
            }
        ]
    rows = [buttons[i:i + 3] for i in range(0, len(buttons), 3)]
    rows.append([{"text": "Back", "callback_data": "new"}])
    return {"inline_keyboard": rows}


def extend_markup(key_name: str) -> dict:
    key = str(key_name)
    buttons = [
        {
            "text": "+{}h".format(hours) if hours < 24 else "+{}d".format(hours // 24),
            "callback_data": "extd:{}:{}".format(key, hours),
        }
        for hours in EXTEND_PRESETS
    ]
    rows = [buttons[i:i + 3] for i in range(0, len(buttons), 3)]
    rows.append([{"text": "Back", "callback_data": "key:" + key}])
    return {"inline_keyboard": rows}


def change_devices_markup(key_name: str, max_devices: int) -> dict:
    key = str(key_name)
    buttons = [
        {
            "text": str(devices),
            "callback_data": "devs:{}:{}".format(key, devices),
        }
        for devices in DEVICE_PRESETS
        if devices <= max_devices
    ]
    if not buttons:
        buttons = [{"text": "1", "callback_data": "devs:{}:1".format(key)}]
    rows = [buttons[i:i + 4] for i in range(0, len(buttons), 4)]
    rows.append([{"text": "Back", "callback_data": "key:" + key}])
    return {"inline_keyboard": rows}


def delete_confirm_markup(key_name: str) -> dict:
    key = str(key_name)
    return {
        "inline_keyboard": [
            [
                {"text": "Yes, delete", "callback_data": "delok:" + key},
                {"text": "Cancel", "callback_data": "key:" + key},
            ]
        ]
    }


def keys_markup(items: list[dict]) -> dict:
    rows = []
    for item in items:
        if item["deleted_at"] is not None:
            continue
        key = item["key_name"]
        rows.append(
            [
                {"text": "Copy " + key, "copy_text": {"text": key}},
                {"text": "Manage", "callback_data": "key:" + key},
            ]
        )
    rows.append(
        [
            {"text": "New key", "callback_data": "new"},
            {"text": "Help", "callback_data": "help"},
        ]
    )
    return {"inline_keyboard": rows}


def parse_duration_hours(raw: str, max_hours: float) -> float:
    if not isinstance(raw, str):
        raise ValueError("Duration must be a number, optionally with h or d")
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([hHdD]?)", raw.strip())
    if match is None:
        raise ValueError("Duration must be a number, optionally with h or d")
    value = float(match.group(1))
    unit = match.group(2).lower()
    if unit == "d":
        value *= 24.0
    if not math.isfinite(value) or value <= 0 or value > max_hours:
        raise ValueError(
            "Duration must be greater than 0 and at most {} hours".format(
                _format_number(max_hours)
            )
        )
    return value


def parse_max_devices(raw: str | None, max_devices: int) -> int:
    if raw is None:
        return 1
    text = str(raw).strip()
    if not re.fullmatch(r"\d+", text):
        raise ValueError("max_devices must be an integer")
    value = int(text)
    if value < 1 or value > max_devices:
        raise ValueError(
            "max_devices must be between 1 and {}".format(max_devices)
        )
    return value


def parse_command(text: str) -> tuple[str, list[str]] | None:
    if not isinstance(text, str):
        return None
    stripped = text.strip()
    if not stripped.startswith("/"):
        return None
    parts = stripped.split()
    if not parts:
        return None
    command = parts[0][1:].split("@", 1)[0].lower()
    if not command:
        return None
    return command, parts[1:]


def _format_number(value: float) -> str:
    if float(value).is_integer():
        return str(int(value))
    return str(value)


def _format_expiry(epoch: int) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(int(epoch)))


def help_text(config: Config) -> str:
    return (
        "M1NX owner bot\n"
        "Tap the buttons to create and manage keys without typing.\n"
        "Commands also work:\n"
        "/new <duration> [max_devices] - create a key\n"
        "  duration: hours like 24, 24h, or days like 7d\n"
        "  max_devices: default 1, max {max_devices}\n"
        "/keys [limit] - list recent keys created by this bot (1-30)\n"
        "/delete <key> - delete a key created by this bot\n"
        "/help - show this help\n"
        "Max duration: {max_duration} hours\n"
        "Max devices: {max_devices}\n"
    ).format(
        max_duration=_format_number(config.max_duration_hours),
        max_devices=config.max_devices,
    )


def generate_candidate_key() -> str:
    return "M1NX-{}-{}".format(
        secrets.token_hex(4).upper(),
        secrets.token_hex(4).upper(),
    )


def _extract_update(update: dict):
    if not isinstance(update, dict):
        return None
    update_id = update.get("update_id")
    if isinstance(update_id, bool) or not isinstance(update_id, int):
        return None

    message = update.get("message")
    if isinstance(message, dict):
        text = message.get("text")
        chat = message.get("chat")
        sender = message.get("from")
        if not isinstance(text, str) or not text.strip():
            return None
        if not isinstance(chat, dict) or not isinstance(sender, dict):
            return None
        chat_id = chat.get("id")
        sender_id = sender.get("id")
        if (
            isinstance(chat_id, bool)
            or not isinstance(chat_id, int)
            or isinstance(sender_id, bool)
            or not isinstance(sender_id, int)
        ):
            return None
        return {
            "update_id": update_id,
            "chat_id": chat_id,
            "sender_id": sender_id,
            "text": text,
            "callback_id": None,
            "callback_data": None,
        }

    callback = update.get("callback_query")
    if isinstance(callback, dict):
        callback_id = callback.get("id")
        data = callback.get("data")
        sender = callback.get("from")
        callback_message = callback.get("message")
        if not isinstance(callback_id, str) or not isinstance(data, str):
            return None
        if not isinstance(sender, dict) or not isinstance(callback_message, dict):
            return None
        chat = callback_message.get("chat")
        if not isinstance(chat, dict):
            return None
        chat_id = chat.get("id")
        sender_id = sender.get("id")
        if (
            isinstance(chat_id, bool)
            or not isinstance(chat_id, int)
            or isinstance(sender_id, bool)
            or not isinstance(sender_id, int)
        ):
            return None
        return {
            "update_id": update_id,
            "chat_id": chat_id,
            "sender_id": sender_id,
            "text": None,
            "callback_id": callback_id,
            "callback_data": data,
        }
    return None


class BotService:
    def __init__(
        self, config: Config, store: Store, live, legacy=None, live_admin=None
    ):
        self.config = config
        self.store = store
        self.live = live
        self.legacy = legacy
        self.live_admin = live_admin

    def recover_pending(self) -> list[tuple[int, str]]:
        rows = self.store.recover_pending_updates()
        notices = []
        warning = (
            "A previous request was interrupted and may have created a key "
            "on live. Check live admin before retrying. Use /keys to see "
            "recorded keys."
        )
        for row in rows:
            update_id = int(row["update_id"])
            chat_id = int(row["chat_id"])
            self.store.mark_update_done(update_id)
            notices.append((chat_id, warning))
        return notices

    def handle_update(self, update: dict) -> str | None:
        extracted = _extract_update(update)
        if extracted is None:
            return None
        update_id = extracted["update_id"]
        chat_id = extracted["chat_id"]
        sender_id = extracted["sender_id"]
        callback_data = extracted["callback_data"]

        if sender_id not in self.config.telegram_admin_ids:
            action = "button" if callback_data is not None else "message"
            LOGGER.info("update=%s action=%s outcome=unauthorized", update_id, action)
            return UNAUTHORIZED_REPLY

        if callback_data is not None:
            reserved = self.store.reserve_update(update_id, chat_id, "button")
            if not reserved:
                return None
            return self._handle_callback(
                update_id, chat_id, sender_id, callback_data
            )

        text = extracted["text"]
        menu = text.strip().lower()
        if menu in ("new key", "my keys", "help"):
            reserved = self.store.reserve_update(update_id, chat_id, "button")
            if not reserved:
                return None
            mapped = {"new key": "new", "my keys": "keys", "help": "help"}[menu]
            return self._handle_callback(update_id, chat_id, sender_id, mapped)

        parsed = parse_command(text)
        if parsed is None:
            return None
        command, args = parsed
        reserved = self.store.reserve_update(update_id, chat_id, command)
        if not reserved:
            return None

        if command in ("start", "help"):
            self.store.mark_update_done(update_id)
            return Reply(help_text(self.config), main_menu_markup())

        if command == "new":
            return self._handle_new(update_id, sender_id, args)

        if command == "keys":
            return self._handle_keys(update_id, args)

        if command == "delete":
            return self._handle_delete(update_id, args)

        self.store.mark_update_done(update_id)
        return Reply(help_text(self.config), main_menu_markup())

    def _handle_callback(
        self, update_id: int, chat_id: int, sender_id: int, data: str
    ) -> str:
        parts = str(data).split(":")
        action = parts[0]
        try:
            if action == "new":
                self.store.mark_update_done(update_id)
                return Reply(
                    "Choose duration:",
                    duration_markup(self.config.max_duration_hours),
                )

            if action == "newd" and len(parts) == 2:
                hours = parse_duration_hours(
                    parts[1], self.config.max_duration_hours
                )
                self.store.mark_update_done(update_id)
                return Reply(
                    "Choose max devices for {}:".format(
                        _format_duration(hours)
                    ),
                    devices_markup(hours, self.config.max_devices),
                )

            if action == "newv" and len(parts) == 3:
                hours = parse_duration_hours(
                    parts[1], self.config.max_duration_hours
                )
                devices = parse_max_devices(parts[2], self.config.max_devices)
                return self._create_key(update_id, sender_id, hours, devices)

            if action == "keys":
                self.store.mark_update_done(update_id)
                return self._keys_reply(10)

            if action == "help":
                self.store.mark_update_done(update_id)
                return Reply(help_text(self.config), main_menu_markup())

            if action == "key" and len(parts) == 2:
                self.store.mark_update_done(update_id)
                return self._key_menu_reply(parts[1])

            if action == "ext" and len(parts) == 2:
                key = parts[1]
                record = self.store.get_issued_key(key)
                if record is None or record["deleted_at"] is not None:
                    self.store.mark_update_done(update_id)
                    return self._missing_key_reply(record)
                self.store.mark_update_done(update_id)
                return Reply(
                    "Extend {} by:".format(key),
                    extend_markup(key),
                )

            if action == "extd" and len(parts) == 3:
                hours = float(parts[2])
                if not math.isfinite(hours) or hours <= 0:
                    self.store.mark_update_done(update_id)
                    return "Invalid duration."
                return self._extend_key(update_id, parts[1], hours)

            if action == "dev" and len(parts) == 2:
                key = parts[1]
                record = self.store.get_issued_key(key)
                if record is None or record["deleted_at"] is not None:
                    self.store.mark_update_done(update_id)
                    return self._missing_key_reply(record)
                self.store.mark_update_done(update_id)
                return Reply(
                    "Choose max devices for {}:".format(key),
                    change_devices_markup(key, self.config.max_devices),
                )

            if action == "devs" and len(parts) == 3:
                devices = parse_max_devices(parts[2], self.config.max_devices)
                return self._change_devices(update_id, parts[1], devices)

            if action == "reset" and len(parts) == 2:
                return self._reset_devices(update_id, parts[1])

            if action == "tog" and len(parts) == 2:
                return self._toggle_key(update_id, parts[1])

            if action == "del" and len(parts) == 2:
                key = parts[1]
                record = self.store.get_issued_key(key)
                if record is None or record["deleted_at"] is not None:
                    self.store.mark_update_done(update_id)
                    return self._missing_key_reply(record)
                self.store.mark_update_done(update_id)
                return Reply(
                    "Delete key {} from both systems?".format(key),
                    delete_confirm_markup(key),
                )

            if action == "delok" and len(parts) == 2:
                return self._delete_key(update_id, parts[1])

        except (ValueError, TypeError):
            self.store.mark_update_done(update_id)
            return Reply("Invalid button data.", main_menu_markup())

        self.store.mark_update_done(update_id)
        return Reply(help_text(self.config), main_menu_markup())

    def _missing_key_reply(self, record: dict | None) -> str:
        if record is None:
            return "Key was not issued by this bot."
        return "Key already deleted."

    def _handle_new(self, update_id: int, sender_id: int, args: list[str]) -> str:
        if len(args) not in (1, 2):
            self.store.mark_update_done(update_id)
            return "Usage: /new <duration> [max_devices]"
        try:
            hours = parse_duration_hours(args[0], self.config.max_duration_hours)
            devices = parse_max_devices(
                args[1] if len(args) == 2 else None, self.config.max_devices
            )
        except ValueError as exc:
            self.store.mark_update_done(update_id)
            return "Usage: /new <duration> [max_devices]\n{}".format(exc)
        return self._create_key(update_id, sender_id, hours, devices)

    def _create_key(
        self, update_id: int, sender_id: int, hours: float, devices: int
    ) -> str:
        candidate = generate_candidate_key()
        if self.legacy is not None:
            try:
                self.legacy.create_key(candidate, hours, devices, note="Telegram bot")
            except LegacyTimeout:
                self.store.mark_update_unknown(update_id, "legacy timeout")
                LOGGER.warning("update=%s action=new outcome=legacy_timeout", update_id)
                return (
                    "Legacy admin request timed out; a key may have been created "
                    "there. Check legacy admin before retrying."
                )
            except LegacyError:
                self.store.mark_update_done(update_id)
                LOGGER.warning("update=%s action=new outcome=legacy_error", update_id)
                return "Legacy admin error. No key recorded."

        try:
            result = self.live.create_key(candidate, hours, devices)
        except LiveTimeout:
            self.store.mark_update_unknown(update_id, "live timeout")
            LOGGER.warning("update=%s action=new outcome=timeout", update_id)
            return (
                "Live request timed out; a key may have been created on live. "
                "Check live admin before retrying. Use /keys to see recorded keys."
            )
        except LiveError:
            if self.legacy is not None:
                try:
                    self.legacy.delete_key(candidate)
                except (LegacyError, LegacyTimeout):
                    LOGGER.warning(
                        "update=%s action=new outcome=legacy_rollback_failed",
                        update_id,
                    )
            self.store.mark_update_done(update_id)
            LOGGER.warning("update=%s action=new outcome=live_error", update_id)
            return "Live API error. No key recorded."

        key_name = str(result["key_name"])
        expires = str(result.get("expires_formatted") or "")
        expires_at = int(time.time() + hours * 3600)
        self.store.record_issued_key(
            key_name, hours, devices, expires, sender_id, expires_at=expires_at
        )
        self.store.mark_update_done(update_id)
        LOGGER.info("update=%s action=new outcome=created", update_id)
        lines = [
            "Key created on live. Works in existing apps.",
            "Key: {}".format(key_name),
            "Duration: {} hours".format(_format_number(hours)),
            "Max devices: {}".format(devices),
        ]
        if expires:
            lines.append("Expires: {}".format(expires))
        return Reply("\n".join(lines), key_action_markup(key_name))

    def _handle_keys(self, update_id: int, args: list[str]) -> str:
        if len(args) > 1:
            self.store.mark_update_done(update_id)
            return "Usage: /keys [limit 1-30]"
        limit = 10
        if args:
            if not re.fullmatch(r"\d+", args[0]) or not (1 <= int(args[0]) <= 30):
                self.store.mark_update_done(update_id)
                return "Usage: /keys [limit 1-30]"
            limit = int(args[0])
        self.store.mark_update_done(update_id)
        return self._keys_reply(limit)

    def _keys_reply(self, limit: int) -> str:
        items = self.store.list_issued_keys(limit)
        if not items:
            return Reply("No keys issued by this bot.", main_menu_markup())
        lines = ["Recent keys:"]
        for item in items:
            line = "{} | {}h | devices {} | {}".format(
                item["key_name"],
                _format_number(item["duration_hours"]),
                item["max_devices"],
                "deleted" if item["deleted_at"] is not None else "active",
            )
            if item["expires_formatted"]:
                line += " | expires {}".format(item["expires_formatted"])
            lines.append(line)
        return Reply("\n".join(lines), keys_markup(items))

    def _key_menu_reply(self, key_name: str) -> str:
        record = self.store.get_issued_key(key_name)
        if record is None:
            return Reply("Key was not issued by this bot.", main_menu_markup())
        if record["deleted_at"] is not None:
            return Reply("Key already deleted.", main_menu_markup())
        lines = [
            "Key: {}".format(record["key_name"]),
            "Duration: {} hours".format(_format_number(record["duration_hours"])),
            "Max devices: {}".format(record["max_devices"]),
        ]
        if record["expires_formatted"]:
            lines.append("Expires: {}".format(record["expires_formatted"]))
        return Reply("\n".join(lines), key_action_markup(record["key_name"]))

    def _expiry_epoch(self, record: dict) -> int:
        expires_at = int(record.get("expires_at") or 0)
        if expires_at:
            return expires_at
        return int(record["created_at"]) + int(float(record["duration_hours"]) * 3600)

    def _handle_delete(self, update_id: int, args: list[str]) -> str:
        if len(args) != 1:
            self.store.mark_update_done(update_id)
            return "Usage: /delete <key>"
        return self._delete_key(update_id, args[0])

    def _delete_key(self, update_id: int, key_name: str) -> str:
        record = self.store.get_issued_key(key_name)
        if record is None:
            self.store.mark_update_done(update_id)
            return "Key was not issued by this bot."
        if record["deleted_at"] is not None:
            self.store.mark_update_done(update_id)
            return "Key already deleted."
        if self.legacy is not None:
            try:
                self.legacy.delete_key(key_name)
            except LegacyTimeout:
                self.store.mark_update_unknown(update_id, "legacy timeout")
                LOGGER.warning(
                    "update=%s action=delete outcome=legacy_timeout", update_id
                )
                return (
                    "Legacy admin request timed out; deletion may have completed "
                    "there. Check legacy admin before retrying."
                )
            except LegacyError:
                self.store.mark_update_done(update_id)
                LOGGER.warning(
                    "update=%s action=delete outcome=legacy_error", update_id
                )
                return "Legacy admin error. Key not deleted."
        try:
            self.live.delete_key(key_name)
        except LiveTimeout:
            self.store.mark_update_unknown(update_id, "live timeout")
            LOGGER.warning("update=%s action=delete outcome=timeout", update_id)
            return (
                "Live request timed out; deletion may have completed on live. "
                "Check live admin before retrying."
            )
        except LiveError:
            self.store.mark_update_done(update_id)
            LOGGER.warning("update=%s action=delete outcome=live_error", update_id)
            return "Live API error. Key not marked deleted."
        self.store.mark_key_deleted(key_name)
        self.store.mark_update_done(update_id)
        LOGGER.info("update=%s action=delete outcome=deleted", update_id)
        return Reply("Key deleted.", main_menu_markup())

    def _extend_key(
        self, update_id: int, key_name: str, add_hours: float
    ) -> str:
        record = self.store.get_issued_key(key_name)
        if record is None or record["deleted_at"] is not None:
            self.store.mark_update_done(update_id)
            return self._missing_key_reply(record)
        if self.legacy is None or self.live_admin is None:
            self.store.mark_update_done(update_id)
            return "Admin action unavailable."
        now = int(time.time())
        old_expiry = self._expiry_epoch(record)
        new_expiry = max(old_expiry, now) + int(add_hours * 3600)
        max_devices = int(record["max_devices"])
        legacy_hours = max(1, math.ceil((new_expiry - now) / 3600.0))

        try:
            self.legacy.delete_key(key_name)
            self.legacy.create_key(
                key_name, legacy_hours, max_devices, note="Telegram bot"
            )
        except LegacyTimeout:
            self.store.mark_update_unknown(update_id, "legacy timeout")
            LOGGER.warning("update=%s action=extend outcome=legacy_timeout", update_id)
            return (
                "Legacy admin request timed out; key state may have changed. "
                "Check legacy admin before retrying."
            )
        except LegacyError:
            self.store.mark_update_done(update_id)
            LOGGER.warning("update=%s action=extend outcome=legacy_error", update_id)
            return "Legacy admin error. Key not extended. Check legacy admin."

        try:
            self.live_admin.renew_key(key_name, add_hours)
        except LiveTimeout:
            self.store.mark_update_unknown(update_id, "live admin timeout")
            LOGGER.warning("update=%s action=extend outcome=live_timeout", update_id)
            return (
                "Live admin request timed out; legacy was extended, live may "
                "have been extended too. Check live admin before retrying."
            )
        except LiveError:
            self.store.mark_update_done(update_id)
            LOGGER.warning("update=%s action=extend outcome=live_error", update_id)
            return (
                "Legacy was extended, but live admin failed. Check live admin."
            )

        new_duration = float(record["duration_hours"]) + add_hours
        self.store.update_issued_key(
            key_name,
            duration_hours=new_duration,
            expires_at=new_expiry,
            expires_formatted=_format_expiry(new_expiry),
        )
        self.store.mark_update_done(update_id)
        LOGGER.info("update=%s action=extend outcome=extended", update_id)
        return Reply(
            "Key extended by {} hours. Legacy devices may need to re-activate.\n"
            "Key: {}\nMax devices: {}".format(
                _format_number(add_hours), key_name, max_devices
            ),
            key_action_markup(key_name),
        )

    def _change_devices(
        self, update_id: int, key_name: str, devices: int
    ) -> str:
        record = self.store.get_issued_key(key_name)
        if record is None or record["deleted_at"] is not None:
            self.store.mark_update_done(update_id)
            return self._missing_key_reply(record)
        if self.legacy is None:
            self.store.mark_update_done(update_id)
            return "Admin action unavailable."
        now = int(time.time())
        expiry = self._expiry_epoch(record)
        if expiry <= now:
            self.store.mark_update_done(update_id)
            return Reply(
                "Key expired. Extend it first.",
                key_action_markup(key_name),
            )
        remaining_hours = max(1, math.ceil((expiry - now) / 3600.0))

        try:
            self.legacy.delete_key(key_name)
            self.legacy.create_key(
                key_name, remaining_hours, devices, note="Telegram bot"
            )
        except LegacyTimeout:
            self.store.mark_update_unknown(update_id, "legacy timeout")
            LOGGER.warning("update=%s action=devices outcome=legacy_timeout", update_id)
            return (
                "Legacy admin request timed out; key state may have changed. "
                "Check legacy admin before retrying."
            )
        except LegacyError:
            self.store.mark_update_done(update_id)
            LOGGER.warning("update=%s action=devices outcome=legacy_error", update_id)
            return "Legacy admin error. Devices not changed."

        try:
            self.live.delete_key(key_name)
            result = self.live.create_key(key_name, remaining_hours, devices)
        except LiveTimeout:
            self.store.mark_update_unknown(update_id, "live timeout")
            LOGGER.warning("update=%s action=devices outcome=live_timeout", update_id)
            return (
                "Live request timed out; key state may have changed. "
                "Check live admin before retrying."
            )
        except LiveError:
            self.store.mark_update_done(update_id)
            LOGGER.warning("update=%s action=devices outcome=live_error", update_id)
            return (
                "Legacy updated, but live API failed. Check live admin."
            )

        new_expiry = now + int(remaining_hours * 3600)
        expires = str(result.get("expires_formatted") or "")
        self.store.update_issued_key(
            key_name,
            max_devices=devices,
            expires_at=new_expiry,
            expires_formatted=expires or _format_expiry(new_expiry),
        )
        self.store.mark_update_done(update_id)
        LOGGER.info("update=%s action=devices outcome=updated", update_id)
        return Reply(
            "Devices updated. Devices were reset.\n"
            "Key: {}\nMax devices: {}".format(key_name, devices),
            key_action_markup(key_name),
        )

    def _reset_devices(self, update_id: int, key_name: str) -> str:
        record = self.store.get_issued_key(key_name)
        if record is None or record["deleted_at"] is not None:
            self.store.mark_update_done(update_id)
            return self._missing_key_reply(record)
        if self.legacy is None or self.live_admin is None:
            self.store.mark_update_done(update_id)
            return "Admin action unavailable."
        try:
            self.live_admin.reset_devices(key_name)
        except LiveTimeout:
            self.store.mark_update_unknown(update_id, "live admin timeout")
            LOGGER.warning("update=%s action=reset outcome=live_timeout", update_id)
            return (
                "Live admin request timed out; reset may have completed. "
                "Check live admin before retrying."
            )
        except LiveError:
            self.store.mark_update_done(update_id)
            LOGGER.warning("update=%s action=reset outcome=live_error", update_id)
            return "Live admin error. Devices not reset."
        try:
            self.legacy.reset_devices(key_name)
        except LegacyTimeout:
            self.store.mark_update_unknown(update_id, "legacy timeout")
            LOGGER.warning("update=%s action=reset outcome=legacy_timeout", update_id)
            return (
                "Legacy admin request timed out; live was reset, legacy may "
                "have been reset too. Check legacy admin."
            )
        except LegacyError:
            self.store.mark_update_done(update_id)
            LOGGER.warning("update=%s action=reset outcome=legacy_error", update_id)
            return "Live reset done, but legacy admin failed. Check legacy admin."
        self.store.mark_update_done(update_id)
        LOGGER.info("update=%s action=reset outcome=reset", update_id)
        return Reply(
            "Devices reset in both systems.\nKey: {}".format(key_name),
            key_action_markup(key_name),
        )

    def _toggle_key(self, update_id: int, key_name: str) -> str:
        record = self.store.get_issued_key(key_name)
        if record is None or record["deleted_at"] is not None:
            self.store.mark_update_done(update_id)
            return self._missing_key_reply(record)
        if self.legacy is None or self.live_admin is None:
            self.store.mark_update_done(update_id)
            return "Admin action unavailable."
        try:
            self.live_admin.toggle_key(key_name)
        except LiveTimeout:
            self.store.mark_update_unknown(update_id, "live admin timeout")
            LOGGER.warning("update=%s action=toggle outcome=live_timeout", update_id)
            return (
                "Live admin request timed out; toggle may have completed. "
                "Check live admin before retrying."
            )
        except LiveError:
            self.store.mark_update_done(update_id)
            LOGGER.warning("update=%s action=toggle outcome=live_error", update_id)
            return "Live admin error. Key state not changed."
        try:
            self.legacy.toggle_active(key_name)
        except LegacyTimeout:
            self.store.mark_update_unknown(update_id, "legacy timeout")
            LOGGER.warning("update=%s action=toggle outcome=legacy_timeout", update_id)
            return (
                "Legacy admin request timed out; live was toggled, legacy may "
                "have changed too. Check legacy admin."
            )
        except LegacyError:
            self.store.mark_update_done(update_id)
            LOGGER.warning("update=%s action=toggle outcome=legacy_error", update_id)
            return "Live toggled, but legacy admin failed. Check legacy admin."
        self.store.mark_update_done(update_id)
        LOGGER.info("update=%s action=toggle outcome=toggled", update_id)
        return Reply(
            "Key toggled in both systems.\nKey: {}".format(key_name),
            key_action_markup(key_name),
        )


def _format_duration(hours: float) -> str:
    if hours >= 24 and hours % 24 == 0:
        days = int(hours // 24)
        return "{} day{} ({}h)".format(days, "" if days == 1 else "s", _format_number(hours))
    return "{}h".format(_format_number(hours))
