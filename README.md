# PoE2 Trade Bot

Watches Path of Exile 2's in-game Currency Exchange and tells a Discord server, and a web
page, when a price moves. Softcore trade leagues.

Prices come from Grinding Gear Games' public Currency Exchange feed: one file per completed
hour, no key, one request an hour. The bot reads each file a couple of seconds after it
appears, which is as early as anyone outside GGG can see a move.

## What you get

**In Discord**

- One market message, edited in place every hour and never reposted: Divine rates, the
  deep markets that rose or fell this hour, the day's top gainers and losers, arbitrage
  routes that have held for three hours or more, and when the next update lands.
- Optionally, a one-line mention of a ping role when a move is above your chosen size. Each
  new line replaces the last, so the channel holds at most one.
- A notice if GGG's feed goes quiet, and another when it returns.
- `/price`, `/movers`, `/arb`, `/status`, `/about`, and `/setup` for admins.
- Loot filters: `/filter-fub-meme` adds the Goat alert sounds to fubgun's uber-strict filter
  (or any public filter id); `/filter-price-meme` and `/filter-price` also un-hide anything
  worth at least 1 chaos (settable); `/filter-sounds` hands over the sound pack.

**On the web portal**

Every exchange item in a sortable, searchable table with charts, every graded price move
(thin markets included, marked as such), and all arbitrage routes. It updates by itself when
a new hour lands. It is read-only: sorting and searching happen in your browser, and the
server accepts no input. See [DEPLOY.md](DEPLOY.md) for putting it on the internet.

## Run

1. `cp .env.example .env`, fill in `DISCORD_TOKEN`, and put a contact address in `POE2BOT_UA`.
2. `pip install -e ".[dev]"` then `python -m poe2bot.main`.
3. In Discord, run `/setup channel:#your-channel`. Optionally add `ping_role:` and
   `ping_percent:`. Open http://127.0.0.1:8787 for the portal.

The first start downloads about eight days of history, which takes around two minutes.

## Try it without a Discord token

- `python -m poe2bot.portal` runs the market core and the portal alone.
- `python -m poe2bot.main --preview` loads the market and prints the market
  message as it would be sent.
- `python -m poe2bot.market.replay` shows how often each alert grade fired over stored
  history and how many of those moves held. Run it before changing a threshold.

> macOS note: a python.org interpreter may lack CA certificates. If TLS verification fails,
> run `pip install certifi` and `export SSL_CERT_FILE="$(python -m certifi)"`.

## How an alert is decided

An item's price over the last two hours is compared with its own average over the 24 hours
before. It must move at least 12% and clear 3.5 times that item's usual wobble. Markets are
graded by depth: the busiest 15% are "deep", and only those reach Discord, because on
replayed history about four in five of their moves still held six hours later. Medium and
thin markets are on the portal. The design and the calibration numbers are in
[docs/superpowers/plans/2026-12-23-overhaul.md](docs/superpowers/plans/2026-12-23-overhaul.md).

## Layout

| Path | What |
|---|---|
| `poe2bot/market/` | Feed client, pricing, signals, arbitrage, SQLite store, `MarketService` |
| `poe2bot/web/` | Portal server and its static page |
| `poe2bot/cards.py` | Every Discord message, as pure functions from a market snapshot |
| `poe2bot/notifier.py` | The edited market message, pings, feed-late notice |
| `poe2bot/bot.py` | Slash commands |
| `poe2bot/lootfilter/` | Filter fetch, sound transplant, price un-hides |
| `poe2bot/main.py` | Runs the market core, the bot and the portal in one process |

## Deploy

See **[DEPLOY.md](DEPLOY.md)** for the Docker runbook: inviting the bot, the env file,
upgrading from the old bot, and exposing the portal safely.

Quick version:
`docker build -t poe2bot . && docker run -d --name poe2bot --env-file poe2bot.env -p 127.0.0.1:8787:8787 -v poe2bot-data:/data --restart unless-stopped poe2bot`

or install `deploy/poe2bot.service` with `/etc/poe2bot.env`.

This product isn't affiliated with or endorsed by Grinding Gear Games in any way.
