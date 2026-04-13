#!/usr/bin/env bash
# Bootstrap the resoluciones pipeline inside the openclaw container on spider1.
# Assumes: runs inside the workspace with DATABASE_URL set via docker-compose.
set -euo pipefail

cd "$(dirname "$0")/.."

pip install -q -r requirements.txt

echo "Applying schema..."
psql "$DATABASE_URL" -f pipeline/sql/schema.sql
echo "Schema applied."

echo "Bootstrap complete."
