#!/usr/bin/env bash
# Assemble the Lambda package in deploy/aws/build. Needs Python 3.14 with pip.
set -euo pipefail

cd "$(dirname "$0")/../.."
build=deploy/aws/build
rm -rf "$build"
mkdir -p "$build"

python -m pip install --quiet --target "$build" --platform manylinux2014_x86_64 \
  --python-version 3.14 --only-binary=:all: -r deploy/aws/requirements.txt
cp -r cards config "$build/"
rm -rf "$build/cards/tests"

# Pages link to assets by their hashed names, which come from this manifest.
cd "$build"
DJANGO_SECRET_KEY=collectstatic-only DJANGO_SETTINGS_MODULE=config.settings \
  PYTHONDONTWRITEBYTECODE=1 python -m django collectstatic --noinput --ignore admin
find . -name __pycache__ -type d -prune -exec rm -rf {} +
