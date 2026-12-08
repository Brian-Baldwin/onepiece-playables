# One Piece TCG Playables

A website listing One Piece TCG commons, uncommons and rares that are worth more
than bulk ($1 by default). Prices come from TCGplayer market prices via
[TCGCSV](https://tcgcsv.com) and refresh daily. New sets are picked up
automatically.

## What gets listed

A row is one printing in one finish (normal or foil). It is listed when:

- the rarity is C, UC or R,
- the printing has the card's standard art (`base`, `reprint`, or a base-art
  foil treatment like Jolly Roger / Pirate Foil), and
- its market price is at least `PLAYABLE_MIN_PRICE`.

Alternate art, parallels, SP, manga, promos and so on are shown on the card's
page as other printings, not in the list. A card's `playable_override` (set in
the admin) forces it in or out regardless of price.

TCGplayer puts variant information in product names (`Shanks (004) (Alternate
Art)`), and SP printings keep their original rarity, so
[cards/classify.py](cards/classify.py) parses the names. Tags it doesn't
recognize are kept as part of the name and flagged for review in the admin
(Printings → "needs review").

## Development

Open the folder in VS Code and choose **Reopen in Container**. The dev
container runs Python 3.12 and Postgres 16 and installs dependencies.

```sh
python manage.py migrate
python manage.py createsuperuser
python manage.py sync_prices          # full sync, ~1 minute
python manage.py runserver 0.0.0.0:8000
pytest
ruff check . && ruff format --check .
```

`sync_prices` skips the work when TCGCSV hasn't published new data since the
last successful run. Use `--force` to sync anyway, and `--set OP09` (repeatable)
to sync specific sets.

Without the dev container, set `DJANGO_DEBUG=1`; with no `DATABASE_URL` the app
falls back to SQLite.

## Deployment (Linux VPS)

On a fresh Ubuntu or Debian server, point a DNS A record at it, then:

```sh
sudo git clone <repo> /opt/onepiece-playables
sudo bash /opt/onepiece-playables/deploy/setup-server.sh --domain playables.example.com
```

[deploy/setup-server.sh](deploy/setup-server.sh) installs Docker, adds swap on
small servers, opens SSH/HTTP/HTTPS in ufw, writes `deploy/.env` with generated
secrets, starts Postgres + Django + Caddy, runs the first sync, installs the
systemd timers and prompts for an admin account. It's safe to rerun.

No domain yet? Leave out `--domain` and the site runs at
`<server-ip>.sslip.io` with a real certificate. Rerun with `--domain` later to
switch. Use `--no-sync` or `--no-firewall` to skip those steps.

To do it by hand instead: copy `deploy/.env.example` to `deploy/.env` and fill
it in, run `docker compose up -d --build` in `deploy/`, and copy
`deploy/systemd/*` to `/etc/systemd/system/` and enable both timers.

- Daily sync runs at 21:00 UTC (about an hour after TCGCSV publishes), with a
  catch-up at 03:00 UTC. Logs: `journalctl -u op-playables-sync`.
- Set `HEALTHCHECK_URL` to get alerted when a sync fails or doesn't run.
- `backup.sh` dumps Postgres nightly and keeps 14 days locally. Copy backups
  off the server (see the rclone line in the script): price history can't be
  rebuilt.

Updating: `git pull && docker compose up -d --build` (migrations run on start).

## Configuration

| Variable | Default | |
|---|---|---|
| `DJANGO_SECRET_KEY` | — | Required unless `DJANGO_DEBUG=1` |
| `DJANGO_DEBUG` | off | |
| `DATABASE_URL` | SQLite | |
| `DJANGO_ALLOWED_HOSTS` | | Comma-separated |
| `PLAYABLE_MIN_PRICE` | `1.00` | List threshold in USD |
| `HEALTHCHECK_URL` | | Pinged after each sync, `/fail` on failure |
| `TCGCSV_USER_AGENT` | `onepiece-playables/0.1` | |
| `DJANGO_HSTS_SECONDS` | `86400` | |
