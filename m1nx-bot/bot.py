from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time

import github_state
from commands import BotService
from config import Config, ConfigError, load_config
from github_state import StateSyncError
from legacy import LegacyAdminClient
from live import LiveClient
from live_admin import LiveAdminClient
from store import Store
from telegram import TelegramClient, TelegramError


LOGGER_NAME = "m1nx_bot"
LOGGER = logging.getLogger(LOGGER_NAME)


def setup_logger(log_path: str) -> logging.Logger:
    parent = os.path.dirname(os.path.abspath(log_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.close()
        except OSError:
            pass
    handler = logging.FileHandler(log_path, mode="a", encoding="utf-8")
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    )
    logger.addHandler(handler)
    try:
        os.chmod(log_path, 0o600)
    except OSError:
        pass
    return logger


def _chat_id_from_update(update: dict):
    message = update.get("message")
    if isinstance(message, dict):
        chat = message.get("chat")
        if isinstance(chat, dict):
            chat_id = chat.get("id")
            if not isinstance(chat_id, bool) and isinstance(chat_id, int):
                return chat_id
    callback = update.get("callback_query")
    if isinstance(callback, dict):
        callback_message = callback.get("message")
        if isinstance(callback_message, dict):
            chat = callback_message.get("chat")
            if isinstance(chat, dict):
                chat_id = chat.get("id")
                if not isinstance(chat_id, bool) and isinstance(chat_id, int):
                    return chat_id
    return None


def _callback_id_from_update(update: dict):
    callback = update.get("callback_query")
    if not isinstance(callback, dict):
        return None
    callback_id = callback.get("id")
    if isinstance(callback_id, str) and callback_id:
        return callback_id
    return None


def _message_id_from_update(update: dict):
    callback = update.get("callback_query")
    if not isinstance(callback, dict):
        return None
    callback_message = callback.get("message")
    if not isinstance(callback_message, dict):
        return None
    message_id = callback_message.get("message_id")
    if not isinstance(message_id, bool) and isinstance(message_id, int):
        return message_id
    return None


def _send_recovery_notices(service: BotService, telegram) -> None:
    for chat_id, text in service.recover_pending():
        try:
            telegram.send_message(chat_id, text)
        except TelegramError:
            LOGGER.warning("recovery message failed chat=%s", chat_id)


def process_available_updates(
    service: BotService,
    telegram,
    store: Store,
    poll_timeout: int = 0,
    runtime_offset: dict | None = None,
) -> int:
    offset = None
    if runtime_offset is not None:
        offset = runtime_offset.get("offset")
    if offset is None:
        offset_raw = store.get_meta("telegram_offset")
        offset = int(offset_raw) if offset_raw is not None else None
    updates = telegram.get_updates(offset, poll_timeout=poll_timeout)
    count = 0
    for update in updates:
        if not isinstance(update, dict):
            continue
        update_id = update.get("update_id")
        if isinstance(update_id, bool) or not isinstance(update_id, int):
            continue
        callback_id = _callback_id_from_update(update)
        callback_thread = None
        if callback_id is not None:
            def _answer_callback(cb_id=callback_id, uid=update_id):
                try:
                    telegram.answer_callback_query(cb_id)
                except TelegramError:
                    LOGGER.warning(
                        "answer_callback_query failed update=%s", uid
                    )

            callback_thread = threading.Thread(
                target=_answer_callback, name="answer-callback", daemon=True
            )
            callback_thread.start()
        reply = service.handle_update(update)
        if callback_thread is not None:
            callback_thread.join()
        if reply is not None:
            chat_id = _chat_id_from_update(update)
            if chat_id is not None:
                reply_markup = getattr(reply, "reply_markup", None)
                message_id = _message_id_from_update(update)
                edited = False
                edit_fn = getattr(telegram, "edit_message_text", None)
                if message_id is not None and callable(edit_fn):
                    try:
                        if reply_markup is not None:
                            edit_fn(
                                chat_id,
                                message_id,
                                str(reply),
                                reply_markup=reply_markup,
                            )
                        else:
                            edit_fn(chat_id, message_id, str(reply))
                        edited = True
                    except TelegramError:
                        LOGGER.warning(
                            "edit_message failed update=%s chat=%s",
                            update_id,
                            chat_id,
                        )
                if not edited:
                    try:
                        if reply_markup is not None:
                            telegram.send_message(
                                chat_id, str(reply), reply_markup=reply_markup
                            )
                        else:
                            telegram.send_message(chat_id, str(reply))
                    except TelegramError:
                        LOGGER.warning(
                            "send_message failed update=%s chat=%s",
                            update_id,
                            chat_id,
                        )
        next_offset = update_id + 1
        if offset is None or next_offset > offset:
            store.set_meta("telegram_offset", str(next_offset))
            offset = next_offset
        store.flush()
        count += 1
    if runtime_offset is not None:
        runtime_offset["offset"] = offset
    return count


def run_once(
    config: Config,
    store: Store,
    telegram,
    service: BotService,
) -> int:
    _send_recovery_notices(service, telegram)
    return process_available_updates(
        service, telegram, store, poll_timeout=0
    )


def _write_pid_file(pid_path: str) -> None:
    with open(pid_path, "w", encoding="utf-8") as handle:
        handle.write(str(os.getpid()) + "\n")
    try:
        os.chmod(pid_path, 0o600)
    except OSError:
        pass


def _remove_pid_file(pid_path: str) -> None:
    try:
        with open(pid_path, "r", encoding="utf-8") as handle:
            content = handle.read().strip()
    except OSError:
        return
    if content == str(os.getpid()):
        try:
            os.remove(pid_path)
        except OSError:
            pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="M1NX owner Telegram bot"
    )
    parser.add_argument(
        "--config",
        default=os.path.expanduser("~/.config/m1nx-bot/config.env"),
    )
    parser.add_argument(
        "--data-dir",
        default=os.path.expanduser("~/.local/share/m1nx-bot"),
    )
    parser.add_argument("--init-only", action="store_true")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--github-state", action="store_true")
    parser.add_argument("--poll-timeout", type=int, default=25)
    return parser


def open_store(data_dir: str, use_github_state: bool):
    db_path = os.path.join(data_dir, "bot.sqlite")
    if not use_github_state:
        return Store(db_path)
    workspace = os.environ.get("GITHUB_WORKSPACE") or os.getcwd()
    return github_state.open_github_store_from_env(db_path, workspace)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print("Configuration error: {}".format(exc), file=sys.stderr)
        return 2

    os.makedirs(args.data_dir, exist_ok=True)
    log_path = os.path.join(args.data_dir, "bot.log")
    logger = setup_logger(log_path)
    try:
        store = open_store(args.data_dir, args.github_state)
    except StateSyncError:
        logger.error("state sync setup failed")
        print("State sync setup failed.", file=sys.stderr)
        return 2
    except Exception:
        print("Cannot open bot database", file=sys.stderr)
        return 2

    try:
        if args.init_only:
            print("M1NX Telegram bot configuration valid.")
            print("Max duration: {} hours".format(config.max_duration_hours))
            print("Max devices: {}".format(config.max_devices))
            return 0

        try:
            telegram_client = TelegramClient(
                config.telegram_bot_token,
                request_timeout=config.request_timeout,
            )
            live_client = LiveClient(
                config.live_api_url,
                config.live_bot_api_key,
                request_timeout=config.request_timeout,
            )
            legacy_client = LegacyAdminClient(
                config.legacy_admin_url,
                config.legacy_admin_password,
                request_timeout=config.request_timeout,
            )
            live_admin_client = LiveAdminClient(
                config.live_admin_url,
                config.live_admin_password,
                request_timeout=config.request_timeout,
            )
        except Exception:
            logger.error("startup configuration failed")
            print("Bot startup failed.", file=sys.stderr)
            return 2

        service = BotService(
            config, store, live_client, legacy_client, live_admin_client
        )

        if args.once:
            try:
                run_once(config, store, telegram_client, service)
            except TelegramError:
                logger.error("one-shot poll failed")
                print("Telegram request failed.", file=sys.stderr)
                return 1
            except StateSyncError:
                logger.error("state sync failed")
                print("State sync failed.", file=sys.stderr)
                return 1
            return 0

        pid_path = os.path.join(args.data_dir, "bot.pid")
        _write_pid_file(pid_path)
        logger.info("bot started")
        backoff = 3
        runtime_offset: dict = {}
        try:
            _send_recovery_notices(service, telegram_client)
            try:
                removed = service.maintenance()
                if removed:
                    logger.info("auto cleanup removed=%s", removed)
            except Exception:
                logger.warning("auto cleanup failed")
            last_maintenance = time.monotonic()
            while True:
                try:
                    process_available_updates(
                        service,
                        telegram_client,
                        store,
                        poll_timeout=args.poll_timeout,
                        runtime_offset=runtime_offset,
                    )
                    backoff = 3
                    if time.monotonic() - last_maintenance >= 1800:
                        try:
                            removed = service.maintenance()
                            if removed:
                                logger.info("auto cleanup removed=%s", removed)
                        except Exception:
                            logger.warning("auto cleanup failed")
                        last_maintenance = time.monotonic()
                except TelegramError:
                    logger.warning("telegram polling failed; retrying")
                    time.sleep(backoff)
                    backoff = min(30, backoff * 2)
        except StateSyncError:
            logger.error("state sync failed; stopping")
            print("State sync failed.", file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            pass
        finally:
            _remove_pid_file(pid_path)
            logger.info("bot stopped")
        return 0
    finally:
        store.close()


if __name__ == "__main__":
    sys.exit(main())
