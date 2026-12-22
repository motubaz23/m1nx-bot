from __future__ import annotations

import math
import os
import stat
import urllib.parse
from dataclasses import dataclass


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    telegram_bot_token: str
    telegram_admin_ids: frozenset[int]
    live_bot_api_key: str
    live_api_url: str = ""
    legacy_admin_url: str = ""
    live_admin_url: str = ""
    legacy_admin_password: str = ""
    live_admin_password: str = ""
    max_duration_hours: float = 8760.0
    max_devices: int = 100
    request_timeout: float = 20.0


ENV_KEYS = {
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_ADMIN_IDS",
    "LIVE_BOT_API_KEY",
    "LEGACY_ADMIN_PASSWORD",
    "LIVE_ADMIN_PASSWORD",
    "LIVE_API_URL",
    "LEGACY_ADMIN_URL",
    "LIVE_ADMIN_URL",
    "BOT_MAX_DURATION_HOURS",
    "BOT_MAX_DEVICES",
    "BOT_REQUEST_TIMEOUT",
}

REQUIRED_KEYS = {
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_ADMIN_IDS",
    "LIVE_BOT_API_KEY",
    "LIVE_API_URL",
    "LEGACY_ADMIN_URL",
    "LIVE_ADMIN_URL",
    "LEGACY_ADMIN_PASSWORD",
    "LIVE_ADMIN_PASSWORD",
}

DEFAULTS = {
    "BOT_MAX_DURATION_HOURS": "8760",
    "BOT_MAX_DEVICES": "100",
    "BOT_REQUEST_TIMEOUT": "20",
}


def _parse_env_file(path: str) -> dict[str, str]:
    values: dict[str, str] = {}
    with open(path, "r", encoding="utf-8") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                raise ConfigError("Invalid config line in config file")
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip()
            if key not in ENV_KEYS:
                raise ConfigError("Unknown config setting: {}".format(key))
            if key in values:
                raise ConfigError("Duplicate config setting: {}".format(key))
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            values[key] = value
    return values


def _validate_url(url: str, name: str) -> str:
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        raise ConfigError("{} is invalid".format(name))
    if parts.scheme != "https" or not parts.hostname:
        raise ConfigError("{} must use https with a hostname".format(name))
    return url


def _validate_live_api_url(url: str) -> str:
    url = _validate_url(url, "LIVE_API_URL")
    parts = urllib.parse.urlsplit(url)
    query = urllib.parse.parse_qs(parts.query, keep_blank_values=True)
    if query.get("bot_api") != ["1"]:
        raise ConfigError("LIVE_API_URL must include bot_api=1")
    return url


def _parse_positive_float(raw: str, name: str) -> float:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise ConfigError("{} must be a positive finite number".format(name))
    if not math.isfinite(value) or value <= 0:
        raise ConfigError("{} must be a positive finite number".format(name))
    return value


def _parse_positive_int(raw: str, name: str) -> int:
    text = str(raw).strip()
    if not text.isdigit():
        raise ConfigError("{} must be a positive integer".format(name))
    value = int(text)
    if value < 1:
        raise ConfigError("{} must be a positive integer".format(name))
    return value


def load_config(path: str | os.PathLike) -> Config:
    path_text = os.fspath(path)
    try:
        info = os.stat(path_text)
    except OSError:
        raise ConfigError("Cannot read config file")
    if not stat.S_ISREG(info.st_mode):
        raise ConfigError("Config path must be a regular file")
    if info.st_uid != os.getuid():
        raise ConfigError("Config file must be owned by the current user")
    if stat.S_IMODE(info.st_mode) != 0o600:
        raise ConfigError("Config file must have mode 0600")
    try:
        values = _parse_env_file(path_text)
    except OSError:
        raise ConfigError("Cannot read config file")
    for key in REQUIRED_KEYS:
        if not values.get(key):
            raise ConfigError("Missing required config setting: {}".format(key))
    for key, default in DEFAULTS.items():
        values.setdefault(key, default)
    if not values.get("LIVE_BOT_API_KEY"):
        raise ConfigError("Missing required config setting: LIVE_BOT_API_KEY")
    if not values.get("TELEGRAM_BOT_TOKEN"):
        raise ConfigError("Missing required config setting: TELEGRAM_BOT_TOKEN")

    admin_ids: set[int] = set()
    for segment in values["TELEGRAM_ADMIN_IDS"].split(","):
        text = segment.strip()
        if not text.isdigit() or int(text) <= 0:
            raise ConfigError(
                "TELEGRAM_ADMIN_IDS must contain positive integer ids"
            )
        admin_ids.add(int(text))
    if not admin_ids:
        raise ConfigError("TELEGRAM_ADMIN_IDS must not be empty")

    live_url = _validate_live_api_url(values["LIVE_API_URL"])
    legacy_admin_url = _validate_url(
        values["LEGACY_ADMIN_URL"], "LEGACY_ADMIN_URL"
    )
    live_admin_url = _validate_url(
        values["LIVE_ADMIN_URL"], "LIVE_ADMIN_URL"
    )
    max_duration = _parse_positive_float(
        values["BOT_MAX_DURATION_HOURS"], "BOT_MAX_DURATION_HOURS"
    )
    max_devices = _parse_positive_int(
        values["BOT_MAX_DEVICES"], "BOT_MAX_DEVICES"
    )
    request_timeout = _parse_positive_float(
        values["BOT_REQUEST_TIMEOUT"], "BOT_REQUEST_TIMEOUT"
    )

    return Config(
        telegram_bot_token=values["TELEGRAM_BOT_TOKEN"],
        telegram_admin_ids=frozenset(admin_ids),
        live_bot_api_key=values["LIVE_BOT_API_KEY"],
        live_api_url=live_url,
        legacy_admin_url=legacy_admin_url,
        live_admin_url=live_admin_url,
        legacy_admin_password=values["LEGACY_ADMIN_PASSWORD"],
        live_admin_password=values["LIVE_ADMIN_PASSWORD"],
        max_duration_hours=max_duration,
        max_devices=max_devices,
        request_timeout=request_timeout,
    )
