# M1NX owner Telegram bot

Telegram bot that creates and manages M1NX license keys for one owner. It talks to the live site only over outbound HTTPS. The code uses the Python 3 standard library and SQLite, with no third-party packages.

A key created with the bot works in both places at once. The bot writes it to the live database through the live bot API and to the legacy panel, so existing M1NX apps accept it. Key actions (extend, devices, reset devices, toggle, delete) update both systems.

## How access works

Only Telegram IDs listed in `TELEGRAM_ADMIN_IDS` are owners. The owner can appoint more admins from inside the bot. Every message and button press from anyone else is ignored, with no reply and no API call.

Owners are listed in the config file and always keep access. Bot admins live in the bot database and can use every key feature. Only config owners can add or remove admins.

## What the bot can do

`/start` opens the main admin panel. Every panel button edits the same message in place, so the chat stays clean and navigation never piles up stale replies.

- Dashboard: role badge, active and expired key counts, keys expiring within 24 hours, owner and admin counts.
- Create Key: pick a duration, a device count, and a key name from preset buttons. The default name is `M1NX`; choose Custom name to type any 1-16 letter or digit prefix (for example `VIP` produces `VIP-XXXXXXXX-XXXXXXXX`). The result shows the key with a one-click Copy key button.
- Active Keys: paginated active keys only, soonest expiry first. Deleted and expired keys do not appear.
- Expired Keys: paginated expired keys newest-expired first, with Copy, Extend, and Manage buttons. Extend reactivates the key on live and legacy from the current time plus the chosen hours. Auto cleanup removes expired rows after 24 hours, so extend within that window.
- Key Details: status, duration, max devices, expiry, created time, issuer, plus copy, extend, change max devices, reset devices, toggle on/off, delete, and home buttons. Delete asks for confirmation.
- Bulk Actions: extend, change devices, reset devices, toggle or delete every active key. Up to 25 active keys per bulk run. Reset all, toggle all and delete all ask for confirmation.
- Cleanup: deletes expired keys from both systems and removes deleted and expired rows from the bot database.
- Admin Manager: list owners and bot admins, add one, or remove one. Owners get add and remove controls; other admins get a read-only view.
- Activity Log (owner only): paginated audit trail of who created, extended, changed devices, reset, toggled, deleted, bulk-processed or cleaned up keys, plus admin add/remove events. Each row shows UTC time, action, admin Telegram ID and key details.
- Settings: shows the active limits, bulk limit, cleanup schedule and timeout rule.

Text commands remain available: `/start`, `/admin`, `/help`, `/new <duration> [max_devices] [name]`, `/cancel`, `/keys [limit]`, `/expired`, `/delete <key>`, `/cleanup`, `/admins`, `/activity`, `/addadmin <user_id>`, `/removeadmin <user_id>`.

Cleanup also runs on its own. At startup, and every 30 minutes after that, the bot removes local rows that expired or were deleted more than 24 hours ago. Auto cleanup makes no network calls.

Duration accepts hours (`24`, `24h`) or days (`7d`). Max devices defaults to `1`. The bot refuses `0`, negative values, and values above `BOT_MAX_DEVICES`. Custom key names are uppercased and limited to 16 characters of `A-Z` and `0-9`. Custom-prefix keys are created on live and legacy; apps that hard-check the `M1NX-` prefix during sign-up must be updated to accept them.

The bot can also take an admin from a forwarded message. Forward any message from that user to the bot while you are an owner, and it offers an Add as admin button.

## Timeout rule

If a live or legacy request times out, the bot reports that the outcome is unknown and does not retry. It says which panel to check before trying again. A timeout leaves the update marked unknown so the same request never runs twice.

## Setup

The config file must be a regular file you own with mode `0600`. The bot refuses to start otherwise.

```bash
mkdir -p ~/.config/m1nx-bot
$EDITOR ~/.config/m1nx-bot/config.env
chmod 600 ~/.config/m1nx-bot/config.env
```

Fill it with fresh values. Every value below is a plain placeholder; replace each one with your own. Do not commit real values.

```env
TELEGRAM_BOT_TOKEN=your_botfather_token
TELEGRAM_ADMIN_IDS=your_telegram_user_id
LIVE_BOT_API_KEY=your_live_bot_api_key
LEGACY_ADMIN_PASSWORD=your_legacy_panel_password
LIVE_ADMIN_PASSWORD=your_live_panel_password
LIVE_API_URL=https://your-site.example/your_bot_api_path?bot_api=1
LEGACY_ADMIN_URL=https://your-site.example/your_legacy_panel_path
LIVE_ADMIN_URL=https://your-site.example/your_live_admin_path
BOT_MAX_DURATION_HOURS=8760
BOT_MAX_DEVICES=100
BOT_REQUEST_TIMEOUT=20
```

All three URLs must use HTTPS. `LIVE_API_URL` must include the `bot_api=1` query flag.

`TELEGRAM_ADMIN_IDS` takes comma-separated numeric Telegram user IDs.

Check the config without touching Telegram or the site:

```bash
python3 m1nx-bot/bot.py --init-only --config ~/.config/m1nx-bot/config.env --data-dir ~/.local/share/m1nx-bot
```

Run one poll and exit:

```bash
python3 m1nx-bot/bot.py --once --config ~/.config/m1nx-bot/config.env --data-dir ~/.local/share/m1nx-bot
```

Run the long-polling bot:

```bash
python3 m1nx-bot/bot.py --config ~/.config/m1nx-bot/config.env --data-dir ~/.local/share/m1nx-bot
```

The bot opens no inbound port. It stores its SQLite database, log file and PID file in the data directory.

## GitHub Actions

The workflow `.github/workflows/m1nx-bot.yml` runs the bot on a GitHub-hosted runner. Each job runs the bot for up to 340 minutes. When that limit is reached, `timeout` sends `SIGINT` so the bot shuts down cleanly and flushes state. The last step then dispatches the next run into the concurrency group, so the next job starts as soon as the current one finishes. The workflow needs `actions: write` for that handoff. A scheduled run every 5 minutes and a manual `workflow_dispatch` remain available as fallbacks. Do not rely on the schedule alone to fill the gap after a long run: GitHub often delays or skips those triggers while a run is active.

Add these repository secrets under Settings, Secrets and variables, Actions:

- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_ADMIN_IDS`
- `LIVE_BOT_API_KEY`
- `LIVE_API_URL`
- `LEGACY_ADMIN_URL`
- `LIVE_ADMIN_URL`
- `LEGACY_ADMIN_PASSWORD`
- `LIVE_ADMIN_PASSWORD`
- `STATE_ENCRYPTION_KEY`, at least 32 characters, for example from `python3 -c "import secrets; print(secrets.token_hex(32))"`

The workflow builds a temporary `0600` config from the secrets, checks it, runs one poll, starts the bot with `--github-state`, and queues its successor before exiting. If the bot exits with an error, the handoff step is skipped so a failing loop cannot spin.

With `--github-state` the bot encrypts its SQLite database before uploading it to `state/bot-state.enc` through the GitHub Contents API. The file holds the key records, the admin list and the Telegram offset. Local state changes are batched and uploaded once per update, after the reply is sent. Because only the encrypted blob goes to the repository, the repository can stay public: tokens and the encryption key stay in Actions Secrets.

Do not delete `state/bot-state.enc` while keys are live. Changing `STATE_ENCRYPTION_KEY` makes the old state unreadable, so keep the key somewhere safe.

GitHub can disable scheduled workflows in public repositories after 60 days without repository activity. Re-enable the workflow if that happens.

## Tests

```bash
cd m1nx-bot
python3 -m unittest discover -s tests
```

All tests use local mocks and loopback HTTP. They make no production calls.

## Repository layout

- `m1nx-bot/`: bot source and tests
- `state/bot-state.enc`: encrypted bot database written by the workflow
- `.github/workflows/m1nx-bot.yml`: runner workflow

## Security

Never commit Telegram tokens, API keys, admin passwords, the encryption key, or issued keys. Keep them in GitHub Secrets or the private local config. Revoke any credential that has been pasted into chat or committed by mistake.
