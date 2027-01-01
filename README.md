# TCG Playables

A site listing One Piece and Pokémon commons, uncommons and rares that are worth
more than bulk ($1 by default). One Piece is at `/`, Pokémon at `/pokemon/`. Prices come from TCGplayer market prices via
[TCGCSV](https://tcgcsv.com) and refresh daily. New sets are picked up
automatically.

## What gets listed

A row is one printing in one finish (normal, foil, reverse holo...). A One Piece
printing is listed when:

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

### Pokémon

The same idea, with these differences ([cards/pokemon.py](cards/pokemon.py)):

- Regular holo rares are listed too.
- Only sets released since `POKEMON_SINCE` are synced; nearly every older card is
  over $1. Sets TCGplayer has no release date for are left out.
- Holo patterns on the normal art (Master Ball, Poké Ball, cosmos...) are listed.
  The "Pattern holos" filter hides them.
- Prize Pack and Trick or Trade cards are listed, on the original card's page.
  Promo sets, World Championship decks, Battle Academy and TCG Classic are not.
- Price history is only kept while a card is on the list, to keep the database small.

What differs between the games is in [cards/games.py](cards/games.py).

## Development

Open the folder in VS Code and choose **Reopen in Container**. The dev
container runs Python 3.12 and Postgres 16 and installs dependencies.

```sh
python manage.py migrate
python manage.py createsuperuser
python manage.py sync_prices          # full sync, ~2 minutes
python manage.py runserver 0.0.0.0:8000
pytest
ruff check . && ruff format --check .
```

`sync_prices` skips unchanged data after a successful full run. Use `--force`
to refresh the same snapshot or `--set OP09` (repeatable) to sync specific sets.
Both options reject data older than the latest successful sync. Empty
group lists and missing feeds for previously priced sets fail the run so a
corrected feed can be retried at the same timestamp.

Without the dev container, set `DJANGO_DEBUG=1`; with no `DATABASE_URL` the app
falls back to SQLite.

## Deployment (AWS)

The site runs as static files, so nothing is billed between updates:

- **CloudFront** serves the pages from a private S3 bucket, behind a password.
- **Lambda** (`op-playables-publish`) runs at 21:00 and 03:00 UTC: it fetches the
  SQLite database from S3, syncs prices, rebuilds the pages and uploads what
  changed. If a sync fails, the live site stays as it was and you get an email.
- **GitHub Actions** deploys every push to `main` once the tests pass.

The publisher holds a lock in the site bucket through cache invalidation.
Deploys wait for an active publish to finish. If Lambda times out, the next
publisher can replace the lock once it is 11 minutes old. After a failed or
targeted sync, even a rebuild runs a full sync before changing the live pages.

### First-time setup

1. In [AWS CloudShell](https://us-east-1.console.aws.amazon.com/cloudshell/home?region=us-east-1),
   create the deploy access, alerts and a $1 monthly budget:

   ```sh
   git clone https://github.com/Brian-Baldwin/onepiece-playables && cd onepiece-playables
   aws cloudformation deploy --region us-east-1 \
     --stack-name op-playables-bootstrap \
     --template-file deploy/aws/bootstrap.yaml \
     --capabilities CAPABILITY_NAMED_IAM \
     --parameter-overrides AlertEmail=you@example.com
   aws cloudformation describe-stacks --region us-east-1 \
     --stack-name op-playables-bootstrap --query "Stacks[0].Outputs"
   ```

   Add `CreateGitHubProvider=false` to the overrides if the account already has a
   GitHub Actions identity provider. Confirm the subscription email from AWS.
2. Pick a login and get its hash: `bash deploy/aws/login-hash.sh`. Use a long
   random password.
3. Save both as repository secrets:

   ```sh
   gh secret set AWS_ROLE_ARN   # DeployRoleArn from step 1
   gh secret set LOGIN_HASH     # output of step 2
   ```

4. Push to `main`, or run **Deploy to AWS** from the Actions tab. The first run
   takes several minutes and also does the first price sync. The site's address
   is `SiteUrl` in the Deploy step's output.

### Running it

- **Change the alert email:** rerun the `cloudformation deploy` command from step 1 of
  the setup with the new address, then confirm the new subscription email.
- **Change the password:** set `LOGIN_HASH` again and rerun the deploy.
- **Edit cards (`playable_override`):** there's no online admin. With the AWS CLI
  signed in locally and `DJANGO_DEBUG=1`:

  ```sh
  python manage.py pull_db            # replaces db.sqlite3, keeping a .bak
  python manage.py createsuperuser    # first time only
  python manage.py runserver          # edit at http://localhost:8000/admin/
  python manage.py push_db            # uploads and rebuilds the site
  ```

  If a price sync ran in between, `push_db` refuses; pull and edit again.
- **Sync now:** `aws lambda invoke --function-name op-playables-publish --cli-read-timeout 660 out.json`
- **Logs:** `aws logs tail /aws/lambda/op-playables-publish --since 1d`
- **Restore the database:** replaced versions are kept for 14 days. List them,
  copy one back, then rerun the deploy to rebuild the pages:

  ```sh
  BUCKET=op-playables-data-<account id>
  aws s3api list-object-versions --bucket $BUCKET --prefix db.sqlite3
  aws s3api copy-object --bucket $BUCKET --key db.sqlite3 \
    --copy-source "$BUCKET/db.sqlite3?versionId=<version id>"
  ```

- **Remove everything:** empty the site bucket (`aws s3 rm s3://op-playables-site-<account id> --recursive`)
  and the artifacts bucket, then delete the stacks `op-playables` and
  `op-playables-bootstrap`, in that order. The database bucket is kept; delete it
  yourself if you don't want the price history.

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
| `POKEMON_SINCE` | `2017-02-01` | Oldest Pokémon release date to sync |
| `HEALTHCHECK_URL` | | Pinged after each sync, `/fail` on failure |
| `TCGCSV_USER_AGENT` | `onepiece-playables/0.1` | |
| `DJANGO_HSTS_SECONDS` | `86400` | |
