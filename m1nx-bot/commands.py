from __future__ import annotations

import logging
import math
import re
import secrets
import time
from concurrent.futures import ThreadPoolExecutor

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
BULK_LIMIT = 25
DEFAULT_KEY_PREFIX = "M1NX"
MAX_KEY_PREFIX_LEN = 16


class Reply(str):
    def __new__(cls, text: str, reply_markup: dict | None = None):
        obj = super().__new__(cls, text)
        obj.reply_markup = reply_markup
        return obj


def main_menu_markup(owner: bool = False) -> dict:
    rows = [
        [
            {"text": "Create Key", "callback_data": "new"},
            {"text": "Active Keys", "callback_data": "keys"},
        ],
        [
            {"text": "Expired Keys", "callback_data": "expired"},
            {"text": "Bulk Actions", "callback_data": "all"},
        ],
        [
            {"text": "Cleanup", "callback_data": "clean"},
            {"text": "Admin Manager", "callback_data": "admins"},
        ],
        [
            {"text": "Settings", "callback_data": "settings"},
            {"text": "Help", "callback_data": "help"},
        ],
    ]
    if owner:
        rows.append(
            [
                {"text": "Activity Log", "callback_data": "act"},
                {"text": "Refresh", "callback_data": "home"},
            ]
        )
    else:
        rows.append([{"text": "Refresh", "callback_data": "home"}])
    return {"inline_keyboard": rows}


def _short_key(key_name: str) -> str:
    text = str(key_name)
    return text[-8:] if len(text) > 8 else text


def settings_markup() -> dict:
    return {
        "inline_keyboard": [
            [
                {"text": "Home", "callback_data": "home"},
                {"text": "Help", "callback_data": "help"},
            ]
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
            [
                {"text": "My keys", "callback_data": "keys"},
                {"text": "Home", "callback_data": "home"},
            ],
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
    rows.append([{"text": "Cancel", "callback_data": "home"}])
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


def key_name_markup(hours: float, devices: int) -> dict:
    hours_text = _format_number(hours)
    return {
        "inline_keyboard": [
            [
                {
                    "text": "M1NX (default)",
                    "callback_data": "newgo:{}:{}".format(hours_text, devices),
                }
            ],
            [
                {
                    "text": "Custom name",
                    "callback_data": "newpx:{}:{}".format(hours_text, devices),
                }
            ],
            [{"text": "Back", "callback_data": "newd:{}".format(hours_text)}],
        ]
    }


def custom_name_markup() -> dict:
    return {
        "inline_keyboard": [
            [{"text": "Cancel", "callback_data": "home"}]
        ]
    }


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


def keys_markup(items: list[dict], page: int = 0, total_pages: int = 1) -> dict:
    rows = []
    for item in items:
        if item["deleted_at"] is not None:
            continue
        key = item["key_name"]
        short = _short_key(key)
        rows.append(
            [
                {"text": "Copy " + short, "copy_text": {"text": key}},
                {"text": "Manage " + short, "callback_data": "key:" + key},
            ]
        )
    if total_pages > 1:
        nav = []
        if page > 0:
            nav.append(
                {"text": "Prev", "callback_data": "keysp:{}".format(page - 1)}
            )
        nav.append(
            {
                "text": "Page {}/{}".format(page + 1, total_pages),
                "callback_data": "keysp:{}".format(page),
            }
        )
        if page < total_pages - 1:
            nav.append(
                {"text": "Next", "callback_data": "keysp:{}".format(page + 1)}
            )
        rows.append(nav)
    rows.append(
        [
            {"text": "Expired keys", "callback_data": "expired"},
            {"text": "Bulk Actions", "callback_data": "all"},
        ]
    )
    rows.append(
        [
            {"text": "New key", "callback_data": "new"},
            {"text": "Home", "callback_data": "home"},
        ]
    )
    rows.append([{"text": "Help", "callback_data": "help"}])
    return {"inline_keyboard": rows}


def expired_markup(items: list[dict], page: int = 0, total_pages: int = 1) -> dict:
    rows = []
    for item in items:
        key = item["key_name"]
        rows.append(
            [
                {"text": "Copy", "copy_text": {"text": key}},
                {"text": "Extend", "callback_data": "ext:" + key},
                {"text": "Manage", "callback_data": "key:" + key},
            ]
        )
    if total_pages > 1:
        nav = []
        if page > 0:
            nav.append(
                {"text": "Prev", "callback_data": "expp:{}".format(page - 1)}
            )
        nav.append(
            {
                "text": "Page {}/{}".format(page + 1, total_pages),
                "callback_data": "expp:{}".format(page),
            }
        )
        if page < total_pages - 1:
            nav.append(
                {"text": "Next", "callback_data": "expp:{}".format(page + 1)}
            )
        rows.append(nav)
    rows.append(
        [
            {"text": "Active keys", "callback_data": "keys"},
            {"text": "New key", "callback_data": "new"},
        ]
    )
    rows.append(
        [
            {"text": "Refresh", "callback_data": "expired"},
            {"text": "Home", "callback_data": "home"},
        ]
    )
    return {"inline_keyboard": rows}


def bulk_markup() -> dict:
    return {
        "inline_keyboard": [
            [
                {"text": "Extend all", "callback_data": "allext"},
                {"text": "Devices all", "callback_data": "alldev"},
            ],
            [
                {"text": "Reset all devices", "callback_data": "allreset"},
                {"text": "Toggle all", "callback_data": "alltog"},
            ],
            [{"text": "Delete all", "callback_data": "alldel"}],
            [
                {"text": "Active keys", "callback_data": "keys"},
                {"text": "Home", "callback_data": "home"},
            ],
        ]
    }


def bulk_extend_markup() -> dict:
    buttons = [
        {
            "text": "+{}h".format(hours) if hours < 24 else "+{}d".format(hours // 24),
            "callback_data": "allextd:{}".format(hours),
        }
        for hours in EXTEND_PRESETS
    ]
    rows = [buttons[i:i + 3] for i in range(0, len(buttons), 3)]
    rows.append([{"text": "Back", "callback_data": "all"}])
    return {"inline_keyboard": rows}


def bulk_devices_markup(max_devices: int) -> dict:
    buttons = [
        {"text": str(devices), "callback_data": "alldevs:{}".format(devices)}
        for devices in DEVICE_PRESETS
        if devices <= max_devices
    ]
    if not buttons:
        buttons = [{"text": "1", "callback_data": "alldevs:1"}]
    rows = [buttons[i:i + 4] for i in range(0, len(buttons), 4)]
    rows.append([{"text": "Back", "callback_data": "all"}])
    return {"inline_keyboard": rows}


def bulk_confirm_markup(action: str, label: str) -> dict:
    return {
        "inline_keyboard": [
            [
                {"text": label, "callback_data": "allok:" + action},
                {"text": "Cancel", "callback_data": "all"},
            ]
        ]
    }


def cleanup_confirm_markup() -> dict:
    return {
        "inline_keyboard": [
            [
                {"text": "Yes, clean up", "callback_data": "cleanok"},
                {"text": "Cancel", "callback_data": "home"},
            ]
        ]
    }


def admins_markup(admins: list[dict], owner_ids, owner: bool) -> dict:
    rows = []
    for admin in admins:
        user_id = int(admin["user_id"])
        label = "Admin {}".format(user_id)
        if owner:
            rows.append(
                [
                    {"text": label, "callback_data": "admins"},
                    {"text": "Remove", "callback_data": "admrm:{}".format(user_id)},
                ]
            )
        else:
            rows.append([{"text": label, "callback_data": "admins"}])
    if owner:
        rows.append([{"text": "Add admin", "callback_data": "admadd"}])
    rows.append(
        [
            {"text": "Home", "callback_data": "home"},
            {"text": "Refresh", "callback_data": "admins"},
        ]
    )
    return {"inline_keyboard": rows}


def admin_add_confirm_markup(user_id: int) -> dict:
    return {
        "inline_keyboard": [
            [
                {"text": "Add as admin", "callback_data": "admok:{}".format(user_id)},
                {"text": "Cancel", "callback_data": "admins"},
            ]
        ]
    }


def admin_remove_confirm_markup(user_id: int) -> dict:
    return {
        "inline_keyboard": [
            [
                {
                    "text": "Yes, remove",
                    "callback_data": "admrmok:{}".format(user_id),
                },
                {"text": "Cancel", "callback_data": "admins"},
            ]
        ]
    }


def activity_markup(page: int = 0, total_pages: int = 1) -> dict:
    nav = []
    if page > 0:
        nav.append({"text": "Prev", "callback_data": "actp:{}".format(page - 1)})
    nav.append(
        {
            "text": "Page {}/{}".format(page + 1, max(1, total_pages)),
            "callback_data": "actp:{}".format(page),
        }
    )
    if page < total_pages - 1:
        nav.append({"text": "Next", "callback_data": "actp:{}".format(page + 1)})
    rows = [nav]
    rows.append(
        [
            {"text": "Refresh", "callback_data": "act"},
            {"text": "Home", "callback_data": "home"},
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


def normalize_key_prefix(raw: str) -> str:
    if not isinstance(raw, str):
        raise ValueError("Key name must be letters and numbers")
    value = raw.strip().upper()
    if not value:
        raise ValueError("Key name cannot be empty")
    if len(value) > MAX_KEY_PREFIX_LEN:
        raise ValueError(
            "Key name must be at most {} characters".format(MAX_KEY_PREFIX_LEN)
        )
    if not re.fullmatch(r"[A-Z0-9]+", value):
        raise ValueError("Key name must use only letters A-Z and digits 0-9")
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
        "M1NX Control Panel - Help\n\n"
        "Tap the buttons to create and manage keys without typing.\n"
        "Commands also work:\n"
        "/new <duration> [max_devices] [name] - create a key\n"
        "  duration: hours like 24, 24h, or days like 7d\n"
        "  max_devices: default 1, max {max_devices}\n"
        "  name: custom key name 1-16 letters or digits (default M1NX)\n"
        "  example: /new 24 1 VIP\n"
        "/cancel - cancel a pending custom key name\n"
        "/keys [limit] - list active keys created by this bot (1-30)\n"
        "/expired - list expired keys that can be extended\n"
        "/delete <key> - delete a key created by this bot\n"
        "/cleanup - remove deleted and expired keys\n"
        "/admins - list bot admins\n"
        "/activity - audit log of key and admin actions (owner only)\n"
        "/addadmin <user_id> - allow another user (owner only)\n"
        "/removeadmin <user_id> - remove a bot admin (owner only)\n"
        "/help - show this help\n\n"
        "Max duration: {max_duration} hours\n"
        "Max devices: {max_devices}\n"
    ).format(
        max_duration=_format_number(config.max_duration_hours),
        max_devices=config.max_devices,
    )


def generate_candidate_key(prefix: str = DEFAULT_KEY_PREFIX) -> str:
    normalized = normalize_key_prefix(prefix)
    return "{}-{}-{}".format(
        normalized,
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
        forward = message.get("forward_from")
        forward_id = None
        if isinstance(forward, dict):
            candidate_forward = forward.get("id")
            if (
                not isinstance(candidate_forward, bool)
                and isinstance(candidate_forward, int)
                and candidate_forward > 0
            ):
                forward_id = candidate_forward
        return {
            "update_id": update_id,
            "chat_id": chat_id,
            "sender_id": sender_id,
            "text": text,
            "callback_id": None,
            "callback_data": None,
            "forward_from_id": forward_id,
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
            "forward_from_id": None,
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
        self._pending_prefixes: dict[tuple[int, int], dict] = {}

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

    def _is_owner(self, sender_id: int) -> bool:
        return sender_id in self.config.telegram_admin_ids

    def _is_admin(self, sender_id: int) -> bool:
        return self._is_owner(sender_id) or self.store.is_admin(sender_id)

    def maintenance(self, grace_seconds: int = 86400) -> int:
        return self.store.purge_stale_keys(grace_seconds=grace_seconds)

    def handle_update(self, update: dict) -> str | None:
        extracted = _extract_update(update)
        if extracted is None:
            return None
        update_id = extracted["update_id"]
        chat_id = extracted["chat_id"]
        sender_id = extracted["sender_id"]
        callback_data = extracted["callback_data"]

        if not self._is_admin(sender_id):
            action = "button" if callback_data is not None else "message"
            LOGGER.info("update=%s action=%s outcome=ignored", update_id, action)
            return None

        forward_from_id = extracted.get("forward_from_id")
        if forward_from_id and self._is_owner(sender_id):
            reserved = self.store.reserve_update(update_id, chat_id, "admadd")
            if not reserved:
                return None
            self.store.mark_update_done(update_id)
            if self.store.is_admin(forward_from_id):
                return Reply(
                    "User {} is already an admin.".format(forward_from_id),
                    admins_markup(
                        self.store.list_admins(),
                        self.config.telegram_admin_ids,
                        True,
                    ),
                )
            return Reply(
                "Add user {} as bot admin?".format(forward_from_id),
                admin_add_confirm_markup(forward_from_id),
            )

        if callback_data is not None:
            reserved = self.store.reserve_update(update_id, chat_id, "button")
            if not reserved:
                return None
            reply = self._handle_callback(
                update_id, chat_id, sender_id, callback_data
            )
            if reply is None:
                return None
            if getattr(reply, "reply_markup", None) is not None:
                return reply
            return Reply(str(reply), self._menu(sender_id))

        text = extracted["text"]
        parsed = parse_command(text)
        pending_key = (int(chat_id), int(sender_id))
        if parsed is None and pending_key in self._pending_prefixes:
            reserved = self.store.reserve_update(update_id, chat_id, "new")
            if not reserved:
                return None
            return self._handle_pending_prefix(
                update_id, pending_key, sender_id, text
            )

        menu = text.strip().lower()
        if menu in (
            "new key",
            "my keys",
            "help",
            "home",
            "menu",
            "admin panel",
            "control panel",
            "dashboard",
        ):
            reserved = self.store.reserve_update(update_id, chat_id, "button")
            if not reserved:
                return None
            mapped = {
                "new key": "new",
                "my keys": "keys",
                "help": "help",
            }.get(menu, "home")
            reply = self._handle_callback(
                update_id, chat_id, sender_id, mapped
            )
            if reply is not None and getattr(reply, "reply_markup", None) is None:
                return Reply(str(reply), self._menu(sender_id))
            return reply

        if parsed is None:
            return None
        command, args = parsed
        reserved = self.store.reserve_update(update_id, chat_id, command)
        if not reserved:
            return None
        if command == "cancel":
            self.store.mark_update_done(update_id)
            had_pending = self._pending_prefixes.pop(pending_key, None) is not None
            return Reply(
                "Key creation cancelled." if had_pending else "Nothing to cancel.",
                self._menu(sender_id),
            )
        self._pending_prefixes.pop(pending_key, None)

        if command in ("start", "admin", "panel", "home", "menu"):
            self.store.mark_update_done(update_id)
            return self._home_reply(sender_id)

        if command == "help":
            self.store.mark_update_done(update_id)
            return Reply(
                help_text(self.config), main_menu_markup(self._is_owner(sender_id))
            )

        if command == "settings":
            self.store.mark_update_done(update_id)
            return self._settings_reply(sender_id)

        if command == "new":
            return self._handle_new(update_id, sender_id, args)

        if command == "keys":
            return self._handle_keys(update_id, args)

        if command == "expired":
            self.store.mark_update_done(update_id)
            return self._expired_page(0)

        if command == "delete":
            return self._handle_delete(update_id, sender_id, args)

        if command == "activity":
            self.store.mark_update_done(update_id)
            if not self._is_owner(sender_id):
                return Reply("Owner only.", self._menu(sender_id))
            return self._activity_page(0)

        if command == "cleanup":
            self.store.mark_update_done(update_id)
            return self._cleanup_reply()

        if command == "admins":
            self.store.mark_update_done(update_id)
            return self._admins_reply(sender_id)

        if command == "addadmin":
            return self._handle_add_admin(update_id, sender_id, args)

        if command == "removeadmin":
            return self._handle_remove_admin(update_id, sender_id, args)

        self.store.mark_update_done(update_id)
        return Reply(
            help_text(self.config), main_menu_markup(self._is_owner(sender_id))
        )

    def _handle_callback(
        self, update_id: int, chat_id: int, sender_id: int, data: str
    ) -> str:
        parts = str(data).split(":")
        action = parts[0]
        pending_key = (int(chat_id), int(sender_id))
        if action != "newpx":
            self._pending_prefixes.pop(pending_key, None)
        try:
            if action == "home":
                self.store.mark_update_done(update_id)
                return self._home_reply(sender_id)

            if action == "settings":
                self.store.mark_update_done(update_id)
                return self._settings_reply(sender_id)

            if action == "new":
                self.store.mark_update_done(update_id)
                return Reply(
                    "M1NX BOT\nNew Key — Step 1 of 3\n\nChoose duration:",
                    duration_markup(self.config.max_duration_hours),
                )

            if action == "newd" and len(parts) == 2:
                hours = parse_duration_hours(
                    parts[1], self.config.max_duration_hours
                )
                self.store.mark_update_done(update_id)
                return Reply(
                    "M1NX BOT\nNew Key — Step 2 of 3\n\n"
                    "Choose max devices for {}:".format(_format_duration(hours)),
                    devices_markup(hours, self.config.max_devices),
                )

            if action == "newv" and len(parts) == 3:
                hours = parse_duration_hours(
                    parts[1], self.config.max_duration_hours
                )
                devices = parse_max_devices(parts[2], self.config.max_devices)
                self.store.mark_update_done(update_id)
                return Reply(
                    "M1NX BOT\nNew Key — Step 3 of 3\n\nChoose key name:",
                    key_name_markup(hours, devices),
                )

            if action == "newgo" and len(parts) == 3:
                hours = parse_duration_hours(
                    parts[1], self.config.max_duration_hours
                )
                devices = parse_max_devices(parts[2], self.config.max_devices)
                return self._create_key(
                    update_id, sender_id, hours, devices, DEFAULT_KEY_PREFIX
                )

            if action == "newpx" and len(parts) == 3:
                hours = parse_duration_hours(
                    parts[1], self.config.max_duration_hours
                )
                devices = parse_max_devices(parts[2], self.config.max_devices)
                self.store.mark_update_done(update_id)
                self._pending_prefixes[pending_key] = {
                    "hours": hours,
                    "devices": devices,
                }
                return Reply(
                    "M1NX BOT\nNew Key — Step 3 of 3\n\n"
                    "Send custom key name (1-16 letters or digits, A-Z 0-9).\n"
                    "Example: VIP\n\nSend /cancel to cancel.",
                    custom_name_markup(),
                )

            if action == "keys":
                self.store.mark_update_done(update_id)
                return self._keys_page(0)

            if action == "expired":
                self.store.mark_update_done(update_id)
                return self._expired_page(0)

            if action == "expp" and len(parts) == 2:
                page = int(parts[1])
                if page < 0:
                    raise ValueError("bad page")
                self.store.mark_update_done(update_id)
                return self._expired_page(page)

            if action == "act":
                self.store.mark_update_done(update_id)
                if not self._is_owner(sender_id):
                    return Reply("Owner only.", self._menu(sender_id))
                return self._activity_page(0)

            if action == "actp" and len(parts) == 2:
                page = int(parts[1])
                if page < 0:
                    raise ValueError("bad page")
                self.store.mark_update_done(update_id)
                if not self._is_owner(sender_id):
                    return Reply("Owner only.", self._menu(sender_id))
                return self._activity_page(page)

            if action == "keysp" and len(parts) == 2:
                page = int(parts[1])
                if page < 0:
                    raise ValueError("bad page")
                self.store.mark_update_done(update_id)
                return self._keys_page(page)

            if action == "help":
                self.store.mark_update_done(update_id)
                return Reply(
                    help_text(self.config),
                    main_menu_markup(self._is_owner(sender_id)),
                )

            if action == "all":
                self.store.mark_update_done(update_id)
                return self._bulk_reply()

            if action == "allext":
                self.store.mark_update_done(update_id)
                return Reply(
                    "Extend all active keys by:",
                    bulk_extend_markup(),
                )

            if action == "allextd" and len(parts) == 2:
                hours = float(parts[1])
                if not math.isfinite(hours) or hours <= 0:
                    self.store.mark_update_done(update_id)
                    return "Invalid duration."
                return self._bulk_extend(update_id, hours, sender_id)

            if action == "alldev":
                self.store.mark_update_done(update_id)
                return Reply(
                    "Set max devices for all active keys:",
                    bulk_devices_markup(self.config.max_devices),
                )

            if action == "alldevs" and len(parts) == 2:
                devices = parse_max_devices(parts[1], self.config.max_devices)
                return self._bulk_devices(update_id, devices, sender_id)

            if action == "allreset":
                self.store.mark_update_done(update_id)
                return self._bulk_confirm(
                    "reset", "Reset devices on all active keys?", sender_id
                )

            if action == "alltog":
                self.store.mark_update_done(update_id)
                return self._bulk_confirm(
                    "tog", "Toggle every active key on/off?", sender_id
                )

            if action == "alldel":
                self.store.mark_update_done(update_id)
                return self._bulk_confirm(
                    "del",
                    "Delete all active keys from both systems? This cannot be undone.",
                    sender_id,
                )

            if action == "allok" and len(parts) == 2:
                return self._bulk_execute(update_id, parts[1], sender_id)

            if action == "clean":
                self.store.mark_update_done(update_id)
                return self._cleanup_confirm_reply()

            if action == "cleanok":
                return self._run_cleanup(update_id, sender_id)

            if action == "admins":
                self.store.mark_update_done(update_id)
                return self._admins_reply(sender_id)

            if action == "admadd":
                self.store.mark_update_done(update_id)
                if not self._is_owner(sender_id):
                    return Reply("Owner only.", self._menu(sender_id))
                return Reply(
                    "Send /addadmin <user_id> or forward a message from that "
                    "user to this bot.",
                    self._menu(sender_id),
                )

            if action == "admok" and len(parts) == 2:
                user_id = int(parts[1])
                if not self._is_owner(sender_id):
                    self.store.mark_update_done(update_id)
                    return Reply("Owner only.", self._menu(sender_id))
                self.store.add_admin(user_id, sender_id)
                self.store.log_activity(sender_id, "admin_add", str(user_id), "")
                self.store.mark_update_done(update_id)
                return Reply(
                    "User {} is now a bot admin.".format(user_id),
                    admins_markup(
                        self.store.list_admins(),
                        self.config.telegram_admin_ids,
                        True,
                    ),
                )

            if action == "admrm" and len(parts) == 2:
                user_id = int(parts[1])
                if not self._is_owner(sender_id):
                    self.store.mark_update_done(update_id)
                    return Reply("Owner only.", self._menu(sender_id))
                if not self.store.is_admin(user_id):
                    self.store.mark_update_done(update_id)
                    return Reply(
                        "That user is not a bot admin.",
                        admins_markup(
                            self.store.list_admins(),
                            self.config.telegram_admin_ids,
                            True,
                        ),
                    )
                self.store.mark_update_done(update_id)
                return Reply(
                    "Remove user {} from bot admins?".format(user_id),
                    admin_remove_confirm_markup(user_id),
                )

            if action == "admrmok" and len(parts) == 2:
                user_id = int(parts[1])
                if not self._is_owner(sender_id):
                    self.store.mark_update_done(update_id)
                    return Reply("Owner only.", self._menu(sender_id))
                removed = self.store.remove_admin(user_id)
                if removed:
                    self.store.log_activity(
                        sender_id, "admin_remove", str(user_id), ""
                    )
                self.store.mark_update_done(update_id)
                text = (
                    "Admin removed."
                    if removed
                    else "That user is not a bot admin."
                )
                return Reply(
                    text,
                    admins_markup(
                        self.store.list_admins(),
                        self.config.telegram_admin_ids,
                        True,
                    ),
                )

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
                return self._extend_key(update_id, parts[1], hours, sender_id)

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
                return self._change_devices(update_id, parts[1], devices, sender_id)

            if action == "reset" and len(parts) == 2:
                return self._reset_devices(update_id, parts[1], sender_id)

            if action == "tog" and len(parts) == 2:
                return self._toggle_key(update_id, parts[1], sender_id)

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
                return self._delete_key(update_id, parts[1], sender_id)

        except (ValueError, TypeError):
            self.store.mark_update_done(update_id)
            return Reply("Invalid button data.", self._menu(sender_id))

        self.store.mark_update_done(update_id)
        return Reply(help_text(self.config), self._menu(sender_id))

    def _menu(self, sender_id: int) -> dict:
        return main_menu_markup(self._is_owner(sender_id))

    def _activity_page(self, page: int, page_size: int = 8) -> str:
        total = self.store.count_activity()
        if not total:
            lines = [
                "M1NX BOT",
                "Activity Log",
                "",
                "No activity recorded yet.",
            ]
            return Reply("\n".join(lines), activity_markup(0, 1))
        total_pages = max(1, (total + page_size - 1) // page_size)
        page = max(0, min(int(page), total_pages - 1))
        items = self.store.list_activity(
            limit=page_size, offset=page * page_size
        )
        lines = [
            "M1NX BOT",
            "Activity Log",
            "Page {}/{} ({} entries)".format(page + 1, total_pages, total),
            "",
        ]
        for item in items:
            stamp = time.strftime(
                "%Y-%m-%d %H:%M UTC",
                time.gmtime(int(item["created_at"])),
            )
            line = "{} | {} | admin {}".format(
                stamp, item["action"], item["actor_id"]
            )
            if item["target"]:
                line += " | " + item["target"]
            if item["detail"]:
                line += " | " + item["detail"]
            lines.append(line)
        return Reply("\n".join(lines), activity_markup(page, total_pages))

    def _home_reply(self, sender_id: int) -> str:
        owner = self._is_owner(sender_id)
        role = "Owner" if owner else "Admin"
        active = self.store.count_active_keys()
        expired = self.store.count_expired_keys()
        expiring = self.store.count_expiring_within(86400)
        admins = len(self.store.list_admins())
        owners = len(self.config.telegram_admin_ids)
        body = (
            "M1NX BOT\n"
            "Admin Control Panel\n\n"
            "Role: {role}\n"
            "Active keys: {active}\n"
            "Expired keys: {expired}\n"
            "Expiring in 24h: {expiring}\n"
            "Owners: {owners} | Bot admins: {admins}\n\n"
            "Choose an action below."
        ).format(
            role=role,
            active=active,
            expired=expired,
            expiring=expiring,
            owners=owners,
            admins=admins,
        )
        return Reply(body, self._menu(sender_id))

    def _settings_reply(self, sender_id: int) -> str:
        role = "Owner" if self._is_owner(sender_id) else "Admin"
        body = (
            "M1NX BOT\n"
            "Settings\n\n"
            "Role: {role}\n"
            "Max key duration: {max_duration} hours\n"
            "Max devices: {max_devices}\n"
            "Bulk limit: {bulk} keys\n"
            "Auto cleanup: startup + every 30m (24h grace)\n"
            "Timeout rule: unknown result is reported, never retried\n\n"
            "Commands: /new /keys /delete /cleanup /admins /activity"
        ).format(
            role=role,
            max_duration=_format_number(self.config.max_duration_hours),
            max_devices=self.config.max_devices,
            bulk=BULK_LIMIT,
        )
        return Reply(body, settings_markup())

    def _bulk_confirm(self, action: str, prompt: str, sender_id: int) -> str:
        total = self.store.count_active_keys()
        if not total:
            return Reply("No active keys.", self._menu(sender_id))
        return Reply(
            "M1NX BOT\nConfirm Bulk Action\n\n{} ({} active key{})".format(
                prompt, total, "" if total == 1 else "s"
            ),
            bulk_confirm_markup(action, "Yes, continue"),
        )

    def _missing_key_reply(self, record: dict | None) -> str:
        if record is None:
            return "Key was not issued by this bot."
        return "Key already deleted."

    def _handle_pending_prefix(
        self,
        update_id: int,
        pending_key: tuple[int, int],
        sender_id: int,
        raw_text: str,
    ) -> str:
        pending = self._pending_prefixes.get(pending_key)
        if pending is None:
            self.store.mark_update_done(update_id)
            return self._home_reply(sender_id)
        try:
            prefix = normalize_key_prefix(raw_text)
        except ValueError as exc:
            self.store.mark_update_done(update_id)
            return Reply(
                "Invalid key name: {}\n"
                "Send a name with 1-16 letters or digits, or /cancel.".format(exc),
                custom_name_markup(),
            )
        self._pending_prefixes.pop(pending_key, None)
        return self._create_key(
            update_id,
            sender_id,
            pending["hours"],
            pending["devices"],
            prefix,
        )

    def _handle_new(self, update_id: int, sender_id: int, args: list[str]) -> str:
        if len(args) not in (1, 2, 3):
            self.store.mark_update_done(update_id)
            return "Usage: /new <duration> [max_devices] [name]"
        try:
            hours = parse_duration_hours(args[0], self.config.max_duration_hours)
            devices = parse_max_devices(
                args[1] if len(args) >= 2 else None, self.config.max_devices
            )
            prefix = (
                normalize_key_prefix(args[2])
                if len(args) == 3
                else DEFAULT_KEY_PREFIX
            )
        except ValueError as exc:
            self.store.mark_update_done(update_id)
            return "Usage: /new <duration> [max_devices] [name]\n{}".format(exc)
        return self._create_key(update_id, sender_id, hours, devices, prefix)

    def _create_key(
        self,
        update_id: int,
        sender_id: int,
        hours: float,
        devices: int,
        prefix: str = DEFAULT_KEY_PREFIX,
    ) -> str:
        try:
            candidate = generate_candidate_key(prefix)
        except ValueError as exc:
            self.store.mark_update_done(update_id)
            return "Invalid key name: {}".format(exc)
        self.store.flush()
        if self.legacy is not None:
            (legacy_status, legacy_value), (live_status, live_value) = (
                self._run_parallel(
                    lambda: self.legacy.create_key(
                        candidate, hours, devices, note="Telegram bot"
                    ),
                    lambda: self.live.create_key(candidate, hours, devices),
                )
            )
            if legacy_status != "ok" or live_status != "ok":
                legacy_exc = legacy_value if legacy_status == "error" else None
                live_exc = live_value if live_status == "error" else None
                if isinstance(legacy_exc, LegacyTimeout):
                    self.store.mark_update_unknown(update_id, "legacy timeout")
                    LOGGER.warning(
                        "update=%s action=new outcome=legacy_timeout", update_id
                    )
                    if live_status == "ok":
                        message = (
                            "Legacy admin request timed out; a key may have been "
                            "created there, and a live key was created. Check "
                            "legacy admin and live admin before retrying."
                        )
                    else:
                        message = (
                            "Legacy admin request timed out; a key may have been "
                            "created there. Check legacy admin and live admin "
                            "before retrying."
                        )
                    return message
                if isinstance(live_exc, LiveTimeout):
                    self.store.mark_update_unknown(update_id, "live timeout")
                    LOGGER.warning("update=%s action=new outcome=timeout", update_id)
                    return (
                        "Live request timed out; a key may have been created on live. "
                        "Check live admin before retrying. Use /keys to see recorded keys."
                    )
                if isinstance(legacy_exc, LegacyError):
                    if live_status == "ok":
                        try:
                            self.live.delete_key(candidate)
                        except (LiveTimeout, LiveError):
                            self.store.mark_update_unknown(
                                update_id, "live rollback failed"
                            )
                            LOGGER.warning(
                                "update=%s action=new outcome=live_rollback_failed",
                                update_id,
                            )
                            return (
                                "Legacy admin error; live rollback failed, so a live "
                                "key may exist. Check live admin."
                            )
                    self.store.mark_update_done(update_id)
                    LOGGER.warning(
                        "update=%s action=new outcome=legacy_error", update_id
                    )
                    return "Legacy admin error. No key recorded."
                if legacy_status == "ok":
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
            result = live_value
        else:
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
                self.store.mark_update_done(update_id)
                LOGGER.warning("update=%s action=new outcome=live_error", update_id)
                return "Live API error. No key recorded."

        key_name = str(result["key_name"])
        expires = str(result.get("expires_formatted") or "")
        expires_at = int(time.time() + hours * 3600)
        self.store.record_issued_key(
            key_name, hours, devices, expires, sender_id, expires_at=expires_at
        )
        self.store.log_activity(
            sender_id,
            "create",
            key_name,
            "{}h, {} device(s)".format(_format_number(hours), devices),
        )
        self.store.mark_update_done(update_id)
        LOGGER.info("update=%s action=new outcome=created", update_id)
        lines = [
            "M1NX BOT",
            "Key Created",
            "",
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
        items = self.store.list_active_keys(limit)
        if not items:
            return Reply("No active keys.", main_menu_markup())
        lines = ["M1NX BOT", "Active Keys ({})".format(len(items)), ""]
        for index, item in enumerate(items, start=1):
            lines.append(
                "{}. {}".format(index, item["key_name"])
            )
            detail = "{}h | devices {} | expires {}".format(
                _format_number(item["duration_hours"]),
                item["max_devices"],
                item["expires_formatted"] or _format_expiry(self._expiry_epoch(item)),
            )
            lines.append("   " + detail)
        lines.extend(["", "Select a key to manage."])
        return Reply("\n".join(lines), keys_markup(items))

    def _keys_page(self, page: int, page_size: int = 5) -> str:
        total = self.store.count_active_keys()
        if not total:
            return Reply("No active keys.", main_menu_markup())
        total_pages = max(1, (total + page_size - 1) // page_size)
        page = max(0, min(int(page), total_pages - 1))
        items = self.store.list_active_keys(
            limit=page_size, offset=page * page_size
        )
        if not items:
            return Reply("No active keys.", main_menu_markup())
        lines = [
            "M1NX BOT",
            "Active Keys ({})".format(total),
            "Page {}/{}".format(page + 1, total_pages),
            "",
        ]
        for index, item in enumerate(items, start=page * page_size + 1):
            lines.append("{}. {}".format(index, item["key_name"]))
            detail = "{}h | devices {} | expires {}".format(
                _format_number(item["duration_hours"]),
                item["max_devices"],
                item["expires_formatted"] or _format_expiry(self._expiry_epoch(item)),
            )
            lines.append("   " + detail)
        lines.extend(["", "Select a key to manage."])
        return Reply("\n".join(lines), keys_markup(items, page, total_pages))

    def _expired_page(self, page: int, page_size: int = 5) -> str:
        total = self.store.count_expired_keys()
        if not total:
            return Reply("No expired keys.", main_menu_markup())
        total_pages = max(1, (total + page_size - 1) // page_size)
        page = max(0, min(int(page), total_pages - 1))
        items = self.store.list_expired_keys(
            limit=page_size, offset=page * page_size
        )
        if not items:
            return Reply("No expired keys.", main_menu_markup())
        lines = [
            "M1NX BOT",
            "Expired Keys ({})".format(total),
            "Page {}/{}".format(page + 1, total_pages),
            "",
        ]
        for index, item in enumerate(items, start=page * page_size + 1):
            lines.append("{}. {}".format(index, item["key_name"]))
            detail = "expired {} | devices {} | {}h".format(
                item["expires_formatted"] or _format_expiry(self._expiry_epoch(item)),
                item["max_devices"],
                _format_number(item["duration_hours"]),
            )
            lines.append("   " + detail)
        lines.extend(["", "Tap Extend to add time and reactivate."])
        return Reply("\n".join(lines), expired_markup(items, page, total_pages))

    def _key_menu_reply(self, key_name: str) -> str:
        record = self.store.get_issued_key(key_name)
        if record is None:
            return Reply("Key was not issued by this bot.", main_menu_markup())
        if record["deleted_at"] is not None:
            return Reply("Key already deleted.", main_menu_markup())
        now = int(time.time())
        expiry = self._expiry_epoch(record)
        status = "Active" if expiry > now else "Expired"
        lines = [
            "M1NX BOT",
            "Key Details",
            "",
            "Key: {}".format(record["key_name"]),
            "Status: {}".format(status),
            "Duration: {} hours".format(_format_number(record["duration_hours"])),
            "Max devices: {}".format(record["max_devices"]),
        ]
        if record["expires_formatted"]:
            lines.append("Expires: {}".format(record["expires_formatted"]))
        else:
            lines.append("Expires: {}".format(_format_expiry(expiry)))
        lines.append("Created: {}".format(_format_expiry(record["created_at"])))
        lines.append("Issued by: {}".format(record["issued_by"]))
        return Reply("\n".join(lines), key_action_markup(record["key_name"]))

    def _expiry_epoch(self, record: dict) -> int:
        expires_at = int(record.get("expires_at") or 0)
        if expires_at:
            return expires_at
        return int(record["created_at"]) + int(float(record["duration_hours"]) * 3600)

    def _handle_delete(
        self, update_id: int, sender_id: int, args: list[str]
    ) -> str:
        if len(args) != 1:
            self.store.mark_update_done(update_id)
            return "Usage: /delete <key>"
        return self._delete_key(update_id, args[0], sender_id)

    def _finish(self, update_id: int, status: str, error: str) -> None:
        if status == "timeout":
            self.store.mark_update_unknown(update_id, error)
        else:
            self.store.mark_update_done(update_id)

    def _run_parallel(self, *tasks):
        with ThreadPoolExecutor(max_workers=len(tasks)) as executor:
            futures = [executor.submit(task) for task in tasks]
            outcomes = []
            for future in futures:
                try:
                    outcomes.append(("ok", future.result()))
                except (LegacyError, LegacyTimeout, LiveError, LiveTimeout) as exc:
                    outcomes.append(("error", exc))
            return outcomes

    def _delete_key_core(self, key_name: str):
        record = self.store.get_issued_key(key_name)
        if record is None:
            return "error", "Key was not issued by this bot."
        if record["deleted_at"] is not None:
            return "error", "Key already deleted."
        if self.legacy is not None:
            try:
                self.legacy.delete_key(key_name)
            except LegacyTimeout:
                LOGGER.warning("action=delete outcome=legacy_timeout")
                return (
                    "timeout",
                    "Legacy admin request timed out; deletion may have completed "
                    "there. Check legacy admin before retrying.",
                )
            except LegacyError:
                LOGGER.warning("action=delete outcome=legacy_error")
                return "error", "Legacy admin error. Key not deleted."
        try:
            self.live.delete_key(key_name)
        except LiveTimeout:
            LOGGER.warning("action=delete outcome=timeout")
            return (
                "timeout",
                "Live request timed out; deletion may have completed on live. "
                "Check live admin before retrying.",
            )
        except LiveError:
            LOGGER.warning("action=delete outcome=live_error")
            return "error", "Live API error. Key not marked deleted."
        self.store.mark_key_deleted(key_name)
        return "ok", "Key deleted."

    def _delete_key(
        self, update_id: int, key_name: str, sender_id: int = 0
    ) -> str:
        status, message = self._delete_key_core(key_name)
        self._finish(update_id, status, "delete timeout")
        if status == "ok":
            self.store.log_activity(sender_id, "delete", key_name, "")
            LOGGER.info("update=%s action=delete outcome=deleted", update_id)
            return Reply(message, main_menu_markup(self._is_owner(sender_id)))
        LOGGER.warning("update=%s action=delete outcome=failed", update_id)
        return message

    def _extend_key_core(
        self, key_name: str, add_hours: float
    ):
        record = self.store.get_issued_key(key_name)
        if record is None or record["deleted_at"] is not None:
            return "error", self._missing_key_reply(record)
        if self.legacy is None or self.live_admin is None:
            return "error", "Admin action unavailable."
        now = int(time.time())
        old_expiry = self._expiry_epoch(record)
        new_expiry = max(old_expiry, now) + int(add_hours * 3600)
        max_devices = int(record["max_devices"])
        legacy_hours = max(1, math.ceil((new_expiry - now) / 3600.0))

        (legacy_status, legacy_value), (live_status, live_value) = (
            self._run_parallel(
                lambda: (
                    self.legacy.delete_key(key_name),
                    self.legacy.create_key(
                        key_name,
                        legacy_hours,
                        max_devices,
                        note="Telegram bot",
                    ),
                ),
                lambda: self.live_admin.renew_key(key_name, add_hours),
            )
        )
        if legacy_status != "ok" or live_status != "ok":
            legacy_exc = legacy_value if legacy_status == "error" else None
            live_exc = live_value if live_status == "error" else None
            if isinstance(legacy_exc, LegacyTimeout):
                LOGGER.warning("action=extend outcome=legacy_timeout")
                return (
                    "timeout",
                    "Legacy admin request timed out; key state may have changed. "
                    "Check legacy admin and live admin before retrying.",
                )
            if isinstance(live_exc, LiveTimeout):
                LOGGER.warning("action=extend outcome=live_timeout")
                return (
                    "timeout",
                    "Live admin request timed out; key state may have changed. "
                    "Check legacy admin and live admin before retrying.",
                )
            if isinstance(legacy_exc, LegacyError):
                LOGGER.warning("action=extend outcome=legacy_error")
                if live_status == "ok":
                    return (
                        "error",
                        "Live was extended, but legacy admin failed. Check legacy admin.",
                    )
                return (
                    "error",
                    "Legacy admin error. Key not extended. Check legacy admin.",
                )
            LOGGER.warning("action=extend outcome=live_error")
            return (
                "error",
                "Legacy was extended, but live admin failed. Check live admin.",
            )

        new_duration = float(record["duration_hours"]) + add_hours
        self.store.update_issued_key(
            key_name,
            duration_hours=new_duration,
            expires_at=new_expiry,
            expires_formatted=_format_expiry(new_expiry),
        )
        return (
            "ok",
            "Key extended by {} hours. Legacy devices may need to re-activate.\n"
            "Key: {}\nMax devices: {}".format(
                _format_number(add_hours), key_name, max_devices
            ),
        )

    def _extend_key(
        self,
        update_id: int,
        key_name: str,
        add_hours: float,
        sender_id: int = 0,
    ) -> str:
        status, message = self._extend_key_core(key_name, add_hours)
        self._finish(update_id, status, "extend timeout")
        if status == "ok":
            self.store.log_activity(
                sender_id,
                "extend",
                key_name,
                "+{}h".format(_format_number(add_hours)),
            )
            LOGGER.info("update=%s action=extend outcome=extended", update_id)
            return Reply(message, key_action_markup(key_name))
        LOGGER.warning("update=%s action=extend outcome=failed", update_id)
        return message

    def _change_devices_core(
        self, key_name: str, devices: int
    ):
        record = self.store.get_issued_key(key_name)
        if record is None or record["deleted_at"] is not None:
            return "error", self._missing_key_reply(record)
        if self.legacy is None:
            return "error", "Admin action unavailable."
        now = int(time.time())
        expiry = self._expiry_epoch(record)
        if expiry <= now:
            return "error", "Key expired. Extend it first."
        remaining_hours = max(1, math.ceil((expiry - now) / 3600.0))

        (legacy_status, legacy_value), (live_status, live_value) = (
            self._run_parallel(
                lambda: (
                    self.legacy.delete_key(key_name),
                    self.legacy.create_key(
                        key_name,
                        remaining_hours,
                        devices,
                        note="Telegram bot",
                    ),
                ),
                lambda: (
                    self.live.delete_key(key_name),
                    self.live.create_key(key_name, remaining_hours, devices),
                ),
            )
        )
        if legacy_status != "ok" or live_status != "ok":
            legacy_exc = legacy_value if legacy_status == "error" else None
            live_exc = live_value if live_status == "error" else None
            if isinstance(legacy_exc, LegacyTimeout):
                LOGGER.warning("action=devices outcome=legacy_timeout")
                return (
                    "timeout",
                    "Legacy admin request timed out; key state may have changed. "
                    "Check legacy admin and live admin before retrying.",
                )
            if isinstance(live_exc, LiveTimeout):
                LOGGER.warning("action=devices outcome=live_timeout")
                return (
                    "timeout",
                    "Live request timed out; key state may have changed. "
                    "Check legacy admin and live admin before retrying.",
                )
            if isinstance(legacy_exc, LegacyError):
                LOGGER.warning("action=devices outcome=legacy_error")
                if live_status == "ok":
                    return (
                        "error",
                        "Live was updated, but legacy admin failed. Check legacy admin.",
                    )
                return "error", "Legacy admin error. Devices not changed."
            LOGGER.warning("action=devices outcome=live_error")
            return (
                "error",
                "Legacy updated, but live API failed. Check live admin.",
            )

        result = live_value[1]
        new_expiry = now + int(remaining_hours * 3600)
        expires = str(result.get("expires_formatted") or "")
        self.store.update_issued_key(
            key_name,
            max_devices=devices,
            expires_at=new_expiry,
            expires_formatted=expires or _format_expiry(new_expiry),
        )
        return (
            "ok",
            "Devices updated. Devices were reset.\n"
            "Key: {}\nMax devices: {}".format(key_name, devices),
        )

    def _change_devices(
        self,
        update_id: int,
        key_name: str,
        devices: int,
        sender_id: int = 0,
    ) -> str:
        status, message = self._change_devices_core(key_name, devices)
        self._finish(update_id, status, "devices timeout")
        if status == "ok":
            self.store.log_activity(
                sender_id,
                "devices",
                key_name,
                "max {}".format(devices),
            )
            LOGGER.info("update=%s action=devices outcome=updated", update_id)
            return Reply(message, key_action_markup(key_name))
        LOGGER.warning("update=%s action=devices outcome=failed", update_id)
        return message

    def _reset_devices_core(self, key_name: str):
        record = self.store.get_issued_key(key_name)
        if record is None or record["deleted_at"] is not None:
            return "error", self._missing_key_reply(record)
        if self.legacy is None or self.live_admin is None:
            return "error", "Admin action unavailable."
        try:
            self.live_admin.reset_devices(key_name)
        except LiveTimeout:
            LOGGER.warning("action=reset outcome=live_timeout")
            return (
                "timeout",
                "Live admin request timed out; reset may have completed. "
                "Check live admin before retrying.",
            )
        except LiveError:
            LOGGER.warning("action=reset outcome=live_error")
            return "error", "Live admin error. Devices not reset."
        try:
            self.legacy.reset_devices(key_name)
        except LegacyTimeout:
            LOGGER.warning("action=reset outcome=legacy_timeout")
            return (
                "timeout",
                "Legacy admin request timed out; live was reset, legacy may "
                "have been reset too. Check legacy admin.",
            )
        except LegacyError:
            LOGGER.warning("action=reset outcome=legacy_error")
            return (
                "error",
                "Live reset done, but legacy admin failed. Check legacy admin.",
            )
        return "ok", "Devices reset in both systems.\nKey: {}".format(key_name)

    def _reset_devices(
        self, update_id: int, key_name: str, sender_id: int = 0
    ) -> str:
        status, message = self._reset_devices_core(key_name)
        self._finish(update_id, status, "reset timeout")
        if status == "ok":
            self.store.log_activity(sender_id, "reset_devices", key_name, "")
            LOGGER.info("update=%s action=reset outcome=reset", update_id)
            return Reply(message, key_action_markup(key_name))
        LOGGER.warning("update=%s action=reset outcome=failed", update_id)
        return message

    def _toggle_key_core(self, key_name: str):
        record = self.store.get_issued_key(key_name)
        if record is None or record["deleted_at"] is not None:
            return "error", self._missing_key_reply(record)
        if self.legacy is None or self.live_admin is None:
            return "error", "Admin action unavailable."
        try:
            self.live_admin.toggle_key(key_name)
        except LiveTimeout:
            LOGGER.warning("action=toggle outcome=live_timeout")
            return (
                "timeout",
                "Live admin request timed out; toggle may have completed. "
                "Check live admin before retrying.",
            )
        except LiveError:
            LOGGER.warning("action=toggle outcome=live_error")
            return "error", "Live admin error. Key state not changed."
        try:
            self.legacy.toggle_active(key_name)
        except LegacyTimeout:
            LOGGER.warning("action=toggle outcome=legacy_timeout")
            return (
                "timeout",
                "Legacy admin request timed out; live was toggled, legacy may "
                "have changed too. Check legacy admin.",
            )
        except LegacyError:
            LOGGER.warning("action=toggle outcome=legacy_error")
            return (
                "error",
                "Live toggled, but legacy admin failed. Check legacy admin.",
            )
        return "ok", "Key toggled in both systems.\nKey: {}".format(key_name)

    def _toggle_key(
        self, update_id: int, key_name: str, sender_id: int = 0
    ) -> str:
        status, message = self._toggle_key_core(key_name)
        self._finish(update_id, status, "toggle timeout")
        if status == "ok":
            self.store.log_activity(sender_id, "toggle", key_name, "")
            LOGGER.info("update=%s action=toggle outcome=toggled", update_id)
            return Reply(message, key_action_markup(key_name))
        LOGGER.warning("update=%s action=toggle outcome=failed", update_id)
        return message

    def _bulk_reply(self) -> str:
        total = self.store.count_active_keys()
        if not total:
            return Reply("No active keys.", main_menu_markup())
        return Reply(
            "M1NX BOT\nBulk Actions\n\n"
            "Active keys: {}\nChoose a bulk action:".format(total),
            bulk_markup(),
        )

    def _bulk_records(self) -> list[dict]:
        return self.store.list_active_keys(limit=BULK_LIMIT)

    def _bulk_summary(
        self, label: str, ok: int, failed: list[tuple[str, str]], timed_out: bool
    ) -> str:
        lines = [
            "{}: {} ok, {} failed.".format(label, ok, len(failed))
        ]
        for key_name, reason in failed[:5]:
            lines.append("- {}: {}".format(key_name, reason))
        if len(failed) > 5:
            lines.append("- ... and {} more".format(len(failed) - 5))
        if timed_out:
            lines.append(
                "Stopped after a timeout; check admin panels before retrying."
            )
        return "\n".join(lines)

    def _bulk_extend(
        self, update_id: int, add_hours: float, sender_id: int = 0
    ) -> str:
        records = self._bulk_records()
        if not records:
            self.store.mark_update_done(update_id)
            return Reply("No active keys.", main_menu_markup())
        self.store.flush()
        ok = 0
        failed: list[tuple[str, str]] = []
        timed_out = False
        for record in records:
            key_name = record["key_name"]
            status, message = self._extend_key_core(key_name, add_hours)
            if status == "ok":
                ok += 1
            elif status == "timeout":
                timed_out = True
                failed.append((key_name, "timeout"))
                break
            else:
                failed.append((key_name, message))
        self._finish(update_id, "timeout" if timed_out else "ok", "bulk extend timeout")
        self.store.log_activity(
            sender_id,
            "bulk_extend",
            "",
            "+{}h ok={} failed={}".format(
                _format_number(add_hours), ok, len(failed)
            ),
        )
        LOGGER.info("update=%s action=bulk_extend outcome=done ok=%s", update_id, ok)
        return Reply(
            self._bulk_summary(
                "Extend all +{}h".format(_format_number(add_hours)),
                ok,
                failed,
                timed_out,
            ),
            main_menu_markup(self._is_owner(sender_id)),
        )

    def _bulk_devices(
        self, update_id: int, devices: int, sender_id: int = 0
    ) -> str:
        records = self._bulk_records()
        if not records:
            self.store.mark_update_done(update_id)
            return Reply("No active keys.", main_menu_markup())
        self.store.flush()
        ok = 0
        failed: list[tuple[str, str]] = []
        timed_out = False
        for record in records:
            key_name = record["key_name"]
            status, message = self._change_devices_core(key_name, devices)
            if status == "ok":
                ok += 1
            elif status == "timeout":
                timed_out = True
                failed.append((key_name, "timeout"))
                break
            else:
                failed.append((key_name, message))
        self._finish(update_id, "timeout" if timed_out else "ok", "bulk devices timeout")
        self.store.log_activity(
            sender_id,
            "bulk_devices",
            "",
            "max {} ok={} failed={}".format(devices, ok, len(failed)),
        )
        LOGGER.info("update=%s action=bulk_devices outcome=done ok=%s", update_id, ok)
        return Reply(
            self._bulk_summary(
                "Devices all -> {}".format(devices), ok, failed, timed_out
            ),
            main_menu_markup(self._is_owner(sender_id)),
        )

    def _bulk_execute(
        self, update_id: int, action: str, sender_id: int = 0
    ) -> str:
        cores = {
            "reset": (self._reset_devices_core, "Reset all devices"),
            "tog": (self._toggle_key_core, "Toggle all"),
            "del": (self._delete_key_core, "Delete all"),
        }
        if action not in cores:
            self.store.mark_update_done(update_id)
            return Reply("Invalid bulk action.", main_menu_markup())
        core, label = cores[action]
        records = self._bulk_records()
        if not records:
            self.store.mark_update_done(update_id)
            return Reply("No active keys.", main_menu_markup())
        self.store.flush()
        ok = 0
        failed: list[tuple[str, str]] = []
        timed_out = False
        for record in records:
            key_name = record["key_name"]
            status, message = core(key_name)
            if status == "ok":
                ok += 1
            elif status == "timeout":
                timed_out = True
                failed.append((key_name, "timeout"))
                break
            else:
                failed.append((key_name, message))
        self._finish(update_id, "timeout" if timed_out else "ok", "bulk action timeout")
        self.store.log_activity(
            sender_id,
            "bulk_" + action,
            "",
            "ok={} failed={}".format(ok, len(failed)),
        )
        LOGGER.info(
            "update=%s action=bulk_%s outcome=done ok=%s", update_id, action, ok
        )
        return Reply(
            self._bulk_summary(label, ok, failed, timed_out),
            main_menu_markup(self._is_owner(sender_id)),
        )

    def _cleanup_counts(self):
        now = int(time.time())
        inactive = self.store.list_inactive_keys(now)
        expired = 0
        deleted = 0
        for record in inactive:
            if record["deleted_at"] is not None:
                deleted += 1
            else:
                expired += 1
        return inactive, deleted, expired

    def _cleanup_confirm_reply(self) -> str:
        inactive, deleted, expired = self._cleanup_counts()
        if not inactive:
            return Reply("Nothing to clean up.", main_menu_markup())
        return Reply(
            "M1NX BOT\nCleanup\n\n"
            "Clean up {} key(s)?\nDeleted: {}\nExpired: {}\n"
            "Expired keys are removed from both systems first.".format(
                len(inactive), deleted, expired
            ),
            cleanup_confirm_markup(),
        )

    def _cleanup_reply(self) -> str:
        return self._cleanup_confirm_reply()

    def _run_cleanup(self, update_id: int, sender_id: int = 0) -> str:
        inactive, deleted, expired = self._cleanup_counts()
        if not inactive:
            self.store.mark_update_done(update_id)
            return Reply("Nothing to clean up.", main_menu_markup(self._is_owner(sender_id)))
        remote_ok = 0
        remote_failed = 0
        for record in inactive:
            if record["deleted_at"] is not None:
                continue
            key_name = record["key_name"]
            try:
                if self.legacy is not None:
                    self.legacy.delete_key(key_name)
                self.live.delete_key(key_name)
                remote_ok += 1
            except (LegacyError, LegacyTimeout, LiveError, LiveTimeout):
                remote_failed += 1
        removed = self.store.purge_keys(
            [record["key_name"] for record in inactive]
        )
        self.store.log_activity(
            sender_id,
            "cleanup",
            "",
            "removed={} remote_failed={}".format(removed, remote_failed),
        )
        self.store.mark_update_done(update_id)
        LOGGER.info(
            "update=%s action=cleanup outcome=done removed=%s", update_id, removed
        )
        return Reply(
            "Removed {} key(s).\nRemote deletes: {} ok, {} failed.".format(
                removed, remote_ok, remote_failed
            ),
            main_menu_markup(self._is_owner(sender_id)),
        )

    def _admins_reply(self, sender_id: int) -> str:
        owners = sorted(self.config.telegram_admin_ids)
        admins = self.store.list_admins()
        lines = [
            "M1NX BOT",
            "Admin Manager",
            "",
            "Owners (config):",
        ]
        for owner_id in owners:
            lines.append("- {}".format(owner_id))
        if admins:
            lines.append("Bot admins:")
            for admin in admins:
                lines.append("- {}".format(admin["user_id"]))
        else:
            lines.append("Bot admins: none")
        if self._is_owner(sender_id):
            prompt = "Owner controls: tap a button to manage admins."
        else:
            prompt = "Only owners can add or remove admins."
        return Reply(
            "\n".join(lines) + "\n" + prompt,
            admins_markup(admins, self.config.telegram_admin_ids, self._is_owner(sender_id)),
        )

    def _handle_add_admin(
        self, update_id: int, sender_id: int, args: list[str]
    ) -> str:
        self.store.mark_update_done(update_id)
        if not self._is_owner(sender_id):
            return Reply("Owner only.", self._menu(sender_id))
        if len(args) != 1 or not re.fullmatch(r"[1-9]\d*", args[0]):
            return Reply("Usage: /addadmin <user_id>", self._menu(sender_id))
        user_id = int(args[0])
        if self.store.is_admin(user_id):
            return Reply(
                "User {} is already a bot admin.".format(user_id),
                self._menu(sender_id),
            )
        self.store.add_admin(user_id, sender_id)
        self.store.log_activity(sender_id, "admin_add", str(user_id), "")
        LOGGER.info("update=%s action=addadmin outcome=added", update_id)
        return Reply(
            "User {} is now a bot admin.".format(user_id),
            self._menu(sender_id),
        )

    def _handle_remove_admin(
        self, update_id: int, sender_id: int, args: list[str]
    ) -> str:
        self.store.mark_update_done(update_id)
        if not self._is_owner(sender_id):
            return Reply("Owner only.", self._menu(sender_id))
        if len(args) != 1 or not re.fullmatch(r"[1-9]\d*", args[0]):
            return Reply("Usage: /removeadmin <user_id>", self._menu(sender_id))
        user_id = int(args[0])
        if user_id in self.config.telegram_admin_ids:
            return Reply("Cannot remove a config owner.", self._menu(sender_id))
        removed = self.store.remove_admin(user_id)
        if removed:
            self.store.log_activity(
                sender_id, "admin_remove", str(user_id), ""
            )
        return Reply(
            "Admin removed." if removed else "That user is not a bot admin.",
            self._menu(sender_id),
        )


def _format_duration(hours: float) -> str:
    if hours >= 24 and hours % 24 == 0:
        days = int(hours // 24)
        return "{} day{} ({}h)".format(days, "" if days == 1 else "s", _format_number(hours))
    return "{}h".format(_format_number(hours))
