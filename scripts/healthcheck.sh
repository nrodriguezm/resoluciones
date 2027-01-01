#!/usr/bin/env bash
# Docker healthcheck of the retrieval loop: is the heartbeat file recent?
# The loop touches it before every stage and every 5 minutes while it sleeps (a 2-hour block sleep
# included), so the longest silence of a healthy loop is the crawl of one month, 1 to 1.5 hours.
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 1
DATA_DIR="${RESO_DATA_DIR:-data}"
MAX_AGE="${RESO_HEARTBEAT_MAX_AGE:-10800}"
FILE="$DATA_DIR/.backfill-heartbeat"
if ! touched=$(stat -c %Y "$FILE" 2>/dev/null); then
  echo "no heartbeat file"
  exit 1
fi
age=$(( $(date +%s) - touched ))
echo "heartbeat ${age}s ago: $(cat "$FILE")"
[ "$age" -le "$MAX_AGE" ]
