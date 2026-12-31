#!/usr/bin/env bash
# Retrieval loop: walk months backwards from the current month down to START_YEAR,
# crawling, parsing and extracting entities for each; then keep the last 7 days fresh forever.
# Safe to stop and restart at any time: every stage is idempotent and resumable.
#
#   scripts/backfill.sh [START_YEAR=2022] [MAX_GB=50]
#
# Embedding is CPU-heavy, so it only runs when data/.embed-enabled exists.
set -uo pipefail
cd "$(dirname "$0")/.."

START_YEAR="${1:-2022}"
MAX_GB="${2:-50}"
DATA_DIR="${RESO_DATA_DIR:-data}"
mkdir -p "$DATA_DIR/logs"
LOG="$DATA_DIR/logs/backfill.log"

log() { echo "$(date '+%F %T') $*" | tee -a "$LOG"; }

disk_ok() {
  local used_gb
  used_gb=$(du -s --block-size=1G "$DATA_DIR" | cut -f1)
  if [ "$used_gb" -ge "$MAX_GB" ]; then
    log "STOP: $DATA_DIR uses ${used_gb}G, limit is ${MAX_GB}G"
    return 1
  fi
}

process_range() {  # from to
  local out
  out=$(uv run reso crawl --from "$1" --to "$2" 2>&1 | tail -1)
  log "$out"
  if echo "$out" | grep -qi 'abort'; then
    log "crawl aborted (site trouble?); sleeping 15 min"
    sleep 900
    return 1
  fi
  log "$(uv run reso parse 2>&1 | tail -1)"
  log "$(uv run reso entities 2>&1 | tail -1)"
  if [ -e "$DATA_DIR/.embed-enabled" ]; then
    log "$(uv run reso embed 2>&1 | tail -1)"
  fi
}

log "backfill start: down to $START_YEAR, limit ${MAX_GB}G"
month=$(date +%Y-%m-01)
while [ "${month:0:4}" -ge "$START_YEAR" ]; do
  disk_ok || exit 1
  first="$month"
  last=$(date -d "$month +1 month -1 day" +%F)
  yesterday=$(date -d yesterday +%F)
  [[ "$last" > "$yesterday" ]] && last="$yesterday"
  if [[ ! "$first" > "$last" ]]; then
    log "month $first..$last"
    process_range "$first" "$last" || continue   # retry the same month after an abort
  fi
  month=$(date -d "$month -1 month" +%Y-%m-01)
done

log "backfill complete; switching to daily refresh"
while true; do
  disk_ok || exit 1
  process_range "$(date -d '7 days ago' +%F)" "$(date -d yesterday +%F)"
  sleep 21600
done
