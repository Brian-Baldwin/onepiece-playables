#!/usr/bin/env bash
# Server setup for onepiece-playables on Ubuntu or Debian.
#
# Run as root from a clone of the repository:
#   git clone <repo-url> /opt/onepiece-playables
#   sudo /opt/onepiece-playables/deploy/setup-server.sh --domain playables.example.com
#
# Options:
#   --domain NAME   Public hostname. Its DNS A record must point at this server.
#                   Omit it to use <server-ip>.sslip.io until you have a domain;
#                   rerun later with --domain to switch.
#   --no-sync       Skip the first price sync.
#   --no-firewall   Leave the firewall alone.
#
# Safe to rerun: an existing deploy/.env, swap file and firewall rules are kept.
set -euo pipefail

DOMAIN=""
RUN_SYNC=1
CONFIGURE_FIREWALL=1

usage() { sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'; }
log() { printf '\n\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33mWarning:\033[0m %s\n' "$*" >&2; }
die() {
	printf '\033[1;31mError:\033[0m %s\n' "$*" >&2
	exit 1
}

while [[ $# -gt 0 ]]; do
	case "$1" in
	--domain)
		DOMAIN="${2:?--domain needs a value}"
		shift 2
		;;
	--domain=*)
		DOMAIN="${1#*=}"
		shift
		;;
	--no-sync)
		RUN_SYNC=0
		shift
		;;
	--no-firewall)
		CONFIGURE_FIREWALL=0
		shift
		;;
	-h | --help)
		usage
		exit 0
		;;
	*)
		usage >&2
		die "Unknown option: $1"
		;;
	esac
done

[[ $EUID -eq 0 ]] || die "Run as root: sudo bash $0 ..."

DEPLOY_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$(dirname "$DEPLOY_DIR")"
ENV_FILE="$DEPLOY_DIR/.env"
[[ -f "$APP_DIR/manage.py" && -f "$DEPLOY_DIR/docker-compose.yml" ]] ||
	die "Run this script from a clone of the repository (deploy/setup-server.sh)."

# shellcheck disable=SC1091
. /etc/os-release
case " ${ID:-} ${ID_LIKE:-} " in
*" debian "* | *" ubuntu "*) ;;
*) die "Only Ubuntu and Debian are supported; this is ${PRETTY_NAME:-unknown}." ;;
esac

# --- Packages ---------------------------------------------------------------
log "Installing base packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q ca-certificates curl git openssl ufw

if command -v docker >/dev/null 2>&1; then
	log "Docker is already installed: $(docker --version)"
else
	log "Installing Docker"
	curl -fsSL https://get.docker.com | sh
fi
docker compose version >/dev/null 2>&1 || die "The Docker compose plugin is missing (apt-get install docker-compose-plugin)."
systemctl enable --now docker >/dev/null

# --- Swap -------------------------------------------------------------------
# Building the image on a 1 GB server can run out of memory without swap.
mem_mb=$(awk '/^MemTotal/ {print int($2 / 1024)}' /proc/meminfo)
if [[ $mem_mb -lt 2000 ]] && [[ -z "$(swapon --show --noheadings)" ]]; then
	log "Adding a 2 GB swap file (server has ${mem_mb} MB of RAM)"
	fallocate -l 2G /swapfile || dd if=/dev/zero of=/swapfile bs=1M count=2048 status=none
	chmod 600 /swapfile
	mkswap /swapfile >/dev/null
	swapon /swapfile
	grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >>/etc/fstab
fi

# --- Firewall ---------------------------------------------------------------
# Only Caddy publishes ports (80/443); Postgres and Django are reachable only
# inside the Docker network. Note that Docker-published ports bypass ufw.
if [[ $CONFIGURE_FIREWALL -eq 1 ]]; then
	log "Configuring the firewall: SSH, HTTP, HTTPS"
	ssh_ports=$(sshd -T 2>/dev/null | awk '$1 == "port" {print $2}' || true)
	for port in ${ssh_ports:-22}; do
		ufw allow "${port}/tcp" >/dev/null
	done
	ufw allow 80/tcp >/dev/null
	ufw allow 443/tcp >/dev/null
	ufw allow 443/udp >/dev/null
	ufw --force enable >/dev/null
	ufw status
fi

# --- Configuration ----------------------------------------------------------
public_ip=$(curl -fsS4 --max-time 10 https://api.ipify.org 2>/dev/null || hostname -I | awk '{print $1}')

if [[ -z $DOMAIN && -f $ENV_FILE ]]; then
	DOMAIN=$(sed -n 's/^SITE_DOMAIN=//p' "$ENV_FILE")
fi
if [[ -z $DOMAIN ]]; then
	[[ -n $public_ip ]] || die "Couldn't determine this server's IP address; pass --domain."
	DOMAIN="${public_ip//./-}.sslip.io"
	warn "No --domain given; using $DOMAIN for now. Rerun with --domain once your DNS is set up."
fi

if [[ ! -f $ENV_FILE ]]; then
	log "Creating deploy/.env with generated secrets"
	secret_key=$(openssl rand -base64 48 | tr -d '\n/+=')
	db_password=$(openssl rand -hex 24)
	sed -e "s|^SITE_DOMAIN=.*|SITE_DOMAIN=${DOMAIN}|" \
		-e "s|^DJANGO_SECRET_KEY=.*|DJANGO_SECRET_KEY=${secret_key}|" \
		-e "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=${db_password}|" \
		"$DEPLOY_DIR/.env.example" >"$ENV_FILE"
elif ! grep -qx "SITE_DOMAIN=${DOMAIN}" "$ENV_FILE"; then
	log "Setting SITE_DOMAIN=${DOMAIN} in deploy/.env"
	sed -i "s|^SITE_DOMAIN=.*|SITE_DOMAIN=${DOMAIN}|" "$ENV_FILE"
fi
chmod 600 "$ENV_FILE"
if grep -Eq '^(DJANGO_SECRET_KEY|POSTGRES_PASSWORD)=change-me$' "$ENV_FILE"; then
	die "deploy/.env still has placeholder secrets; fill them in and rerun."
fi

resolved=$(getent ahostsv4 "$DOMAIN" 2>/dev/null | awk 'NR == 1 {print $1}' || true)
if [[ -n $public_ip && $resolved != "$public_ip" ]]; then
	warn "$DOMAIN resolves to ${resolved:-nothing}, but this server is $public_ip." \
		"Caddy can't get an HTTPS certificate until the DNS record points here."
fi

# --- Start ------------------------------------------------------------------
chmod +x "$DEPLOY_DIR/backup.sh"
cd "$DEPLOY_DIR"

log "Building and starting Postgres, Django and Caddy"
docker compose up -d --build

log "Waiting for the app to come up"
ready=0
for _ in $(seq 1 60); do
	if docker compose exec -T -e CHECK_HOST="$DOMAIN" web python -c \
		"import os, urllib.request as u; u.urlopen(u.Request('http://127.0.0.1:8000/', headers={'Host': os.environ['CHECK_HOST']}), timeout=5)" \
		>/dev/null 2>&1; then
		ready=1
		break
	fi
	sleep 2
done
[[ $ready -eq 1 ]] || die "The app didn't start. Check: cd $DEPLOY_DIR && docker compose logs web"

if [[ $RUN_SYNC -eq 1 ]]; then
	log "Running the first price sync (about a minute)"
	docker compose run --rm --no-deps web python manage.py sync_prices ||
		warn "The first sync failed. Retry with: cd $DEPLOY_DIR && docker compose run --rm web python manage.py sync_prices"
fi

log "Installing the daily sync and nightly backup timers"
for unit in "$DEPLOY_DIR"/systemd/*.service "$DEPLOY_DIR"/systemd/*.timer; do
	sed "s|/opt/onepiece-playables|${APP_DIR}|g" "$unit" >"/etc/systemd/system/$(basename "$unit")"
done
systemctl daemon-reload
systemctl enable --now op-playables-sync.timer op-playables-backup.timer >/dev/null
systemctl list-timers 'op-playables-*' --no-pager

has_admin() {
	docker compose exec -T web python manage.py shell -c \
		"import sys; from django.contrib.auth import get_user_model; sys.exit(0 if get_user_model().objects.filter(is_superuser=True).exists() else 1)" \
		>/dev/null 2>&1
}
if ! has_admin; then
	if [[ -t 0 ]]; then
		log "Create an admin account (for playable overrides and the review queue)"
		docker compose exec web python manage.py createsuperuser
	else
		warn "No admin account yet. Create one with: cd $DEPLOY_DIR && docker compose exec web python manage.py createsuperuser"
	fi
fi

cat <<EOF

Done.

  Site      https://${DOMAIN}
  Admin     https://${DOMAIN}/admin/
  App logs  cd ${DEPLOY_DIR} && docker compose logs -f web
  Sync log  journalctl -u op-playables-sync
  Update    cd ${APP_DIR} && git pull && cd deploy && docker compose up -d --build

Still to do:
  - Copy backups off this server (see the rclone line in deploy/backup.sh).
  - Set HEALTHCHECK_URL in deploy/.env to be alerted when a sync fails,
    then run: cd ${DEPLOY_DIR} && docker compose up -d
EOF
