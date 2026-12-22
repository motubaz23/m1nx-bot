# M1NX owner Telegram bot

Owner-only Telegram bot that creates custom M1NX keys on the live site through the existing bot API at `https://m1nxvip.site/112244.php?bot_api=1`. It uses Python 3 standard library and SQLite only. The owner creates keys in Telegram and sends them to users manually.

## Security first

Never paste Telegram tokens, live bot API keys, or issued keys into chat, issue trackers, or the repository.

Create a fresh BotFather token and a fresh live bot API key. Revoke any credentials that were exposed earlier. The config file must be owned by you and must have mode `0600`; the bot refuses to start otherwise.

The bot rejects unlimited devices. It also refuses a `/new` request when the device count is `0`, negative, or above the configured maximum.

## Setup

Create the config directory and file:

```bash
mkdir -p ~/.config/m1nx-bot
$EDITOR ~/.config/m1nx-bot/config.env
chmod 600 ~/.config/m1nx-bot/config.env
```

Use placeholders replaced with your fresh values:

```env
TELEGRAM_BOT_TOKEN=123456:REPLACE_WITH_FRESH_BOTFATHER_TOKEN
TELEGRAM_ADMIN_IDS=123456789
LIVE_BOT_API_KEY=REPLACE_WITH_FRESH_LIVE_BOT_API_KEY
LIVE_API_URL=https://m1nxvip.site/112244.php?bot_api=1
BOT_MAX_DURATION_HOURS=8760
BOT_MAX_DEVICES=100
BOT_REQUEST_TIMEOUT=20
```

`TELEGRAM_ADMIN_IDS` accepts comma-separated numeric Telegram user IDs. Other users receive `Not authorized.`

Validate the config without contacting Telegram or live:

```bash
python3 bot.py --init-only --config ~/.config/m1nx-bot/config.env --data-dir ~/.local/share/m1nx-bot
```

Start the bot:

```bash
python3 bot.py --config ~/.config/m1nx-bot/config.env --data-dir ~/.local/share/m1nx-bot
```

Run one polling pass and exit:

```bash
python3 bot.py --once --config ~/.config/m1nx-bot/config.env --data-dir ~/.local/share/m1nx-bot
```

The bot makes outbound HTTPS long-polling connections to Telegram and HTTPS requests to live. It opens no inbound port. Do not expose the live bot API URL publicly.

## Telegram commands

- `/help` or `/start`: show commands and limits.
- `/new <duration> [max_devices]`: create a key on live. Duration accepts plain hours, hours with `h`, or days with `d`, for example `24`, `24h`, or `7d`. `max_devices` defaults to `1`.
- `/keys [limit]`: list recent keys issued by this bot, newest first, with limit `1` to `30`.
- `/delete <key>`: delete a key created by this bot.

## Timeout rule

If live times out during `/new` or `/delete`, the bot reports that the outcome is unknown. The request is not retried automatically. Check the live admin panel and use `/keys` before trying again.

## Tests

```bash
cd m1nx-bot
python3 -m unittest discover -s tests
```

All tests use local mocks and loopback HTTP. They make no production calls.

## Deployment

### Local host or VM

Keep the bot online on the phone or a private VM. A process manager or `nohup` can keep it running. The bot stores its SQLite database, private log, and PID file in the data directory.

### GitHub Actions

The workflow at `.github/workflows/m1nx-bot.yml` runs the bot on GitHub-hosted runners every 5 minutes. A job runs for up to 350 minutes, and the concurrency group starts the next queued job when the runner stops. Jobs that start early poll Telegram and can process updates immediately.

Add these repository secrets under Settings, Secrets and variables, Actions:

- `TELEGRAM_BOT_TOKEN`: fresh token from BotFather.
- `TELEGRAM_ADMIN_IDS`: comma-separated numeric owner IDs.
- `LIVE_BOT_API_KEY`: fresh key for the live bot API.
- `STATE_ENCRYPTION_KEY`: random key of at least 32 characters, for example output of `python3 -c "import secrets; print(secrets.token_hex(32))"`.

The workflow writes a temporary `0600` config file from the secrets, validates it, runs one polling pass, then starts the long-running bot with `--github-state`.

With `--github-state`, the bot encrypts its SQLite state before uploading `state/bot-state.enc` through the GitHub Contents API. The state file contains the issued key list and Telegram update offset, so it must stay persistent between jobs. The SQLite database itself is never uploaded. The repository may be public because only encrypted state is committed; tokens and the encryption key remain in GitHub Actions Secrets and are masked in logs.

Each state mutation uploads a new encrypted version. Do not delete the repository or `state/bot-state.enc` while keys are live. Changing `STATE_ENCRYPTION_KEY` makes the existing state unreadable; keep the key safe and persistent.

GitHub may disable scheduled workflows in public repositories after 60 days without repository activity. Re-enable the workflow if that happens.
