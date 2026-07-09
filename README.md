# PoE2 Trade Bot — Phase 1

Polls poe2scout, alerts on price jumps/crashes/demand collapse.

## Run

1. `cp .env.example .env` and fill DISCORD_TOKEN (the alert channel is optional — set it live with `/setchannel`).
2. `pip install -e ".[dev]" && python -m poe2bot.main`
3. In Discord: `/setchannel` (in the room you want alerts), `/setleague` (autocompletes live),
   then `/pollnow` to fetch right away (or wait for the timer). Alerts now live in a
   four-message pinned dashboard (Drops / Increases / Arbitrage / Status) that the bot edits
   in place — set the channel with `/setchannel`, tune the rolling window with `/dashboard`.
   `/filter-fub-meme` fetches fubgun's uber-strict filter (or any public filter id) and adds the
   Goat alert sounds; `/filter-price-meme` and `/filter-price` additionally un-hide anything worth
   ≥ 1 chaos (settable), listing what was un-hidden; `/filter-sounds` hands you the Goat alert
   sounds mp3 pack directly, a one-time install into the game folder. `/arb-now` and `/arb-config` scan the
   in-game currency exchange for cross-pair premium routes (estimates from executed rates, not
   guaranteed fills) and alert on a schedule.

## Try it without a Discord token

`python -m poe2bot.main --once` does a single live poll against poe2scout and prints the
result (and any alerts) to stdout — no credentials needed. It auto-selects the current
league and proves the fetch → normalize → store → detect → alert pipeline end to end. On
a cold ledger it fires nothing (the detector needs a stored baseline first).

> macOS note: a python.org interpreter may lack CA certificates. If `--once` fails TLS
> verification, run `pip install certifi` and `export SSL_CERT_FILE="$(python -m certifi)"`
> (Docker/Linux already have system certs).

## Deploy

See **[DEPLOY.md](DEPLOY.md)** for a full Docker runbook (Debian/Ubuntu): inviting the bot,
the env file, a credential-free `--once` smoke test, and run/update/backup commands.

Quick version:
`docker build -t poe2bot . && docker run -d --name poe2bot --env-file poe2bot.env -v poe2bot-data:/data --restart unless-stopped poe2bot`

or install `deploy/poe2bot.service` with `/etc/poe2bot.env`.
