from __future__ import annotations

import logging
import math
import re
import secrets

from config import Config
from legacy import LegacyError, LegacyTimeout
from live import LiveError, LiveTimeout
from store import Store


LOGGER = logging.getLogger("m1nx_bot")
UNAUTHORIZED_REPLY = "Not authorized."


class Reply(str):
    def __new__(cls, text: str, reply_markup: dict | None = None):
        obj = super().__new__(cls, text)
        obj.reply_markup = reply_markup
        return obj


def copy_key_markup(key_name: str) -> dict:
    return {
        "inline_keyboard": [[
            {
                "text": "Copy key",
                "copy_text": {"text": str(key_name)},
            }
        ]]
    }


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


def help_text(config: Config) -> str:
    return (
        "M1NX owner bot\n"
        "/new <duration> [max_devices] - create a live key\n"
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
    if not isinstance(message, dict):
        return None
    text = message.get("text")
    if not isinstance(text, str) or not text.strip():
        return None
    chat = message.get("chat")
    sender = message.get("from")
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
    return update_id, chat_id, sender_id, text


class BotService:
    def __init__(self, config: Config, store: Store, live, legacy=None):
        self.config = config
        self.store = store
        self.live = live
        self.legacy = legacy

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
        update_id, chat_id, sender_id, text = extracted
        parsed = parse_command(text)
        if parsed is None:
            return None
        command, args = parsed

        if sender_id not in self.config.telegram_admin_ids:
            LOGGER.info("update=%s action=%s outcome=unauthorized", update_id, command)
            return UNAUTHORIZED_REPLY

        reserved = self.store.reserve_update(update_id, chat_id, command)
        if not reserved:
            return None

        if command in ("start", "help"):
            self.store.mark_update_done(update_id)
            return help_text(self.config)

        if command == "new":
            return self._handle_new(update_id, sender_id, args)

        if command == "keys":
            return self._handle_keys(update_id, args)

        if command == "delete":
            return self._handle_delete(update_id, args)

        self.store.mark_update_done(update_id)
        return help_text(self.config)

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
        self.store.record_issued_key(
            key_name, hours, devices, expires, sender_id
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
        return Reply("\n".join(lines), copy_key_markup(key_name))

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
        items = self.store.list_issued_keys(limit)
        if not items:
            return "No keys issued by this bot."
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
        return "\n".join(lines)

    def _handle_delete(self, update_id: int, args: list[str]) -> str:
        if len(args) != 1:
            self.store.mark_update_done(update_id)
            return "Usage: /delete <key>"
        key_name = args[0]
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
        return "Key deleted."
