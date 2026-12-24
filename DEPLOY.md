# Deploying PoE2 Trade Bot (Docker, Debian/Ubuntu x86_64)

One container runs three things: the market core (reads GGG's hourly feed), the Discord
bot, and the web portal.

## Automated deploy (GitHub Actions)

Pushing to `main` auto-deploys via `.github/workflows/deploy.yml`, which runs on a
**self-hosted runner on the server box**: it builds the image, swaps the `poe2bot`
container, and health-checks it. All local to the box: no SSH, no GitHub secrets; the
token stays in `poe2bot.env` on the box. Triggers are push-to-main and the manual "Run
workflow" button only (never `pull_request`), so a fork PR can't run code on the runner.
If the runner user's HOME isn't where `poe2bot.env` lives, set the repo variable
`POE2BOT_ENV_FILE` to its absolute path. The manual steps below remain valid as a fallback.

The runner is registered for this repo on the box (on lenovo: `~/actions-runner-poe2bot`,
running as a systemd service), and the env file is `~/PoE2-Trade-Bot/poe2bot.env`. The
workflow uses `docker` if the runner user may, otherwise `sudo docker`, and refuses to touch
the running container if `DISCORD_TOKEN` is empty in the env file.

The workflow publishes the portal on `127.0.0.1:8787` of the box. That is reachable from
the box itself and nowhere else until you follow "Putting the portal on the internet".

## Upgrading from the pre-overhaul bot

Nothing to do by hand. On its first start the new version:

1. reads the alert channel from the old database (`/data/poe2bot.db`) so posts keep going
   to the same place;
2. downloads about eight days of exchange history (around two minutes);
3. deletes the four pinned dashboard messages the old bot maintained (they would never
   update again) and posts and pins one new summary message in their place.

The old database file is left on the volume, untouched and unused after that.

Changed for admins: `/setup` replaces `/setchannel`, `/setleague`, `/dashboard`,
`/categories`, `/threshold`, `/pricebreakpoint` and `/arb-config`. `/movers` replaces
`/topmovers`, `/arb` replaces `/arb-now`, and `/pollnow` is gone (there is nothing to poll:
the feed publishes once an hour and the bot picks each hour up within seconds).
`POLL_INTERVAL_MIN` is ignored. If you use `DEAD_MAN_URL`, it is now pinged every five
minutes while the bot is connected and the feed is current; a 20-minute grace period fits.

To pin the summary the bot needs **Manage Messages** in the alert channel. Without it the
summary is still posted and edited, just not pinned.

---

The manual path: run these on the **server**.

> **Never paste your bot token into a chat or commit it.** It lives only in the env file
> created in step 3, with `chmod 600`.

## 0. One-time Discord setup (in a browser)

1. **Invite the bot to your server.** In the Developer Portal, copy your application's
   **Client ID** (General Information → Application ID, which is *not* secret), then open:
   ```
   https://discord.com/oauth2/authorize?client_id=YOUR_CLIENT_ID&scope=bot+applications.commands&permissions=27648
   ```
   `permissions=27648` = View Channel + Send Messages + Embed Links + Manage Messages (for
   pinning the summary). No privileged intents are required; the bot never reads message
   content.
2. **Pings are optional.** If you want them, create a role (say "Market Alerts"), let
   members opt in, and switch on "Allow anyone to @mention this role" so the bot can
   mention it.

## 1. Install Docker (skip if already installed)

```bash
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker "$USER"   # then log out/in so 'docker' works without sudo
```

## 2. Get the code

```bash
git clone https://github.com/ThatOneGuy2259/PoE2-Trade-Bot.git
cd PoE2-Trade-Bot
```

## 3. Create the env file

```bash
cp .env.example poe2bot.env
chmod 600 poe2bot.env          # readable only by you
nano poe2bot.env
```

| Variable | Required | Purpose |
| --- | --- | --- |
| `DISCORD_TOKEN` | yes | Bot token from the Developer Portal. |
| `POE2BOT_UA` | please | User-Agent sent to GGG and poe2scout. GGG asks for a contact address in it. |
| `DISCORD_GUILD_ID` | no | Pin slash-command sync to one server; blank = every joined server. |
| `ALERT_CHANNEL_ID` | no | First-run default channel. `/setup` overrides it. |
| `INCLUDE_HARDCORE` | no (default 0) | `1` also tracks hardcore leagues. Their signals are weaker. |
| `BACKFILL_HOURS` | no (default 200) | History fetched on first start. |
| `DEAD_MAN_URL` | no | Heartbeat URL, pinged every 5 minutes while healthy. |
| `PORTAL_ENABLED` | no (default 1) | `0` runs the bot without the web portal. |
| `PORTAL_URL` | no | Public https address of the portal. Adds link buttons to Discord posts. |
| `PORTAL_TRUSTED_PROXIES` | no (default 0) | Number of reverse proxies in front of the portal. See below. |
| `PORTAL_RATE_PER_MIN` | no (default 120) | Requests per minute per visitor address. |

`MARKET_DB_PATH`, `DB_PATH`, `PORTAL_HOST` and `PORTAL_PORT` are set by the image
(`/data/market.db`, `/data/poe2bot.db`, `0.0.0.0`, `8787`); leave them out of the env file.

## 4. Check the data path before going live (no token needed)

```bash
docker build -t poe2bot .
docker run --rm -e MARKET_DB_PATH=/tmp/m.db poe2bot python -m poe2bot.main --preview
```
After about two minutes of history download it prints the hourly post and the pinned
summary as they would appear in Discord.

## 5. Run it

```bash
docker volume create poe2bot-data
docker run -d --name poe2bot \
  --env-file poe2bot.env \
  -p 127.0.0.1:8787:8787 \
  -v poe2bot-data:/data \
  --restart unless-stopped \
  poe2bot
docker logs -f poe2bot
```
`-p 127.0.0.1:8787:8787` makes the portal reachable from the server itself only. Leave the
`127.0.0.1:` in: `-p 8787:8787` would open it on every interface, and Docker's published
ports bypass `ufw`.

## 6. Set it up in Discord

1. `/setup channel:#market` (needs Manage Server). The bot posts and pins the summary
   there and sends each hourly post to the same channel.
2. Optional: `/setup ping_role:@Market Alerts ping_percent:25`. Deep-market moves of that
   size or more then mention the role; everything else stays silent. `/setup
   stop_pings:True` turns it off again.
3. `/status` shows feed health and the current settings. `/about` explains the data.

Commands: `/price` `/movers` `/arb` `/status` `/about` `/setup` `/filter-fub-meme`
`/filter-price-meme` `/filter-price` `/filter-sounds`

Slash commands sync to every server the bot is in at startup and appear within seconds. If
you add the bot to a new server later, restart the container so they sync there too.

---

## Putting the portal on the internet

The portal has no login and is built to be public as a read-only window:

- It serves `GET` and `HEAD` only. A request with a body is refused.
- It has no forms, cookies or accounts. Nothing a visitor sends is stored, logged or
  echoed back. The only values it reads from a request are a league name and an item id,
  and each is only compared against lists the server already holds. Sorting, searching and
  filtering run in the visitor's browser.
- Every response carries a strict Content-Security-Policy (own scripts and styles only,
  nothing inline, images from this site and GGG's CDN), `X-Frame-Options: DENY`,
  `nosniff`, and `Referrer-Policy: no-referrer`.
- Requests are rate limited per visitor address, and live-update connections are capped
  per address and in total.
- All it can reveal is market data that GGG already publishes.

It speaks plain HTTP, so put something in front of it that terminates TLS. Two good ways:

**A. Cloudflare Tunnel (no open ports, no certificate to manage).** Install `cloudflared`
on the box, create a tunnel, and point a hostname at `http://127.0.0.1:8787`. Then set:

```ini
PORTAL_URL=https://market.example.com
PORTAL_TRUSTED_PROXIES=1
```

**B. Caddy on the box (needs ports 80 and 443 open and a DNS record).**

```
market.example.com {
    encode zstd gzip
    reverse_proxy 127.0.0.1:8787 {
        flush_interval -1
    }
}
```
`flush_interval -1` lets the live-update stream through unbuffered. Use the same two env
lines as above.

**`PORTAL_TRUSTED_PROXIES` matters.** It is the number of proxies *you* run between the
visitor and the portal, and it tells the rate limiter which `X-Forwarded-For` entry to
believe. With a proxy in front and the value left at 0, every visitor looks like the proxy
and shares one allowance. With no proxy and the value at 1, a visitor could fake the header
and dodge the limit. Cloudflare in front of Caddy is two proxies.

Do not publish port 8787 directly to the internet: it would work, but without TLS.

After changing the env file, recreate the container (`docker rm -f poe2bot` and step 5, or
re-run the deploy workflow).

---

## Operations

```bash
docker logs -f poe2bot                       # follow logs
docker restart poe2bot                        # restart
docker stop poe2bot && docker rm poe2bot      # stop + remove (volume/data preserved)
curl -s http://127.0.0.1:8787/api/status     # feed state as the portal sees it

# Update to the latest code:
cd PoE2-Trade-Bot && git pull
docker build -t poe2bot .
docker rm -f poe2bot
docker run -d --name poe2bot --env-file poe2bot.env -p 127.0.0.1:8787:8787 \
  -v poe2bot-data:/data --restart unless-stopped poe2bot
```

A restart loses nothing: the bot fetches only the hours it missed, does not re-announce
old hours, and edits the same pinned summary.

## Notes

- **Health:** the pinned summary says "Data through …" and when the next update is due. If
  GGG's feed is more than 45 minutes late the bot says so once in the channel and again
  when it recovers. `DEAD_MAN_URL` covers the case where the whole process is down.
- **Secrets:** `poe2bot.env` is git-ignored and `chmod 600`. Never commit it. To rotate the
  token, edit the file and recreate the container.
- **Backups:** everything lives in `market.db` on the `poe2bot-data` volume, in SQLite WAL
  mode, so copy `market.db`, `market.db-wal` and `market.db-shm` together:
  `docker run --rm -v poe2bot-data:/data -v "$PWD":/backup alpine tar czf /backup/poe2bot-data.tgz -C /data .`
  Only the `/setup` choices are irreplaceable; price history is re-downloaded if lost.
- **Resource use:** one Python process, one small download an hour, a database of a few
  hundred MB at most (30 days of hourly prices are kept).
