#!/usr/bin/env bash
# Print the LOGIN_HASH secret for a username and password. The site only ever
# stores this hash, so use a long random password (e.g. openssl rand -base64 24).
set -euo pipefail

read -rp "Username: " user
read -rsp "Password: " password
echo >&2
if [[ -z "$user" || "$user" == *:* || ${#password} -lt 16 ]]; then
  echo "Need a username without ':' and a password of at least 16 characters." >&2
  exit 1
fi
login=$(printf '%s:%s' "$user" "$password" | base64 | tr -d '\r\n')
printf 'Basic %s' "$login" | sha256sum | cut -d' ' -f1
