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
# Gentle on purpose: a faster crawl got this machine challenged by the site's bot protection.
export RESO_REQUEST_DELAY="${RESO_REQUEST_DELAY:-2.5}"
BLOCK_SLEEP="${RESO_BLOCK_SLEEP:-7200}"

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
  if echo "$out" | grep -q 'BLOCKED'; then
    # The site's bot protection is answering. Never work around it: wait a long time.
    log "blocked by the site; sleeping ${BLOCK_SLEEP}s before retrying the same range"
    sleep "$BLOCK_SLEEP"
    return 1
  fi
  if echo "$out" | grep -qi 'abort'; then
    log "crawl aborted (site trouble?); sleeping 15 min"
    sleep 900
    return 1
  fi
  if ! echo "$out" | grep -q 'fetched='; then
    # Not a crawl summary: the command itself failed (broken install, disk, database).
    log "crawl did not run for $1..$2; sleeping 15 min before retrying"
    sleep 900
    return 1
  fi
  local incomplete=0
  if echo "$out" | grep -Eq 'pending=[1-9]'; then
    # The crawl gave up with documents still to fetch (usually the start of a block).
    # Process what arrived, then wait and retry this range instead of moving on.
    incomplete=1
  fi
  log "$(uv run reso parse 2>&1 | tail -1)"
  log "$(uv run reso entities 2>&1 | tail -1)"
  log "$(uv run reso aliases 2>&1 | tail -1)"
  if uv run reso facts --help >/dev/null 2>&1; then
    log "$(uv run reso facts 2>&1 | tail -1)"
  fi
  if [ -e "$DATA_DIR/.embed-enabled" ]; then
    log "$(uv run reso embed 2>&1 | tail -1)"
    log "$(uv run reso classify 2>&1 | tail -1)"   # needs embeddings
  fi
  if [ "$incomplete" = 1 ]; then
    log "range $1..$2 still has pending documents; sleeping 30 min before retrying it"
    sleep 1800
    return 1
  fi
}

log "backfill start: down to $START_YEAR, limit ${MAX_GB}G"
month=$(date +%Y-%m-01)
# Resume: months already completed in an earlier run are not listed again (the refresh loop
# below re-walks the recent days anyway). Delete the file to walk everything from today.
STATE="$DATA_DIR/.backfill-next-month"
if [ -f "$STATE" ] && saved=$(date -d "$(cat "$STATE")" +%Y-%m-01 2>/dev/null) && [[ "$saved" < "$month" ]]; then
  month="$saved"
  log "resuming backfill at $month"
fi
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
  echo "$month" > "$STATE"
done

log "backfill complete; switching to refresh"
last_long=""
while true; do
  disk_ok || exit 1
  # Some offices publish weeks late, so once a day re-walk the last 120 days.
  if [ "$last_long" != "$(date +%F)" ]; then
    process_range "$(date -d '120 days ago' +%F)" "$(date -d yesterday +%F)" && last_long="$(date +%F)"
    # Daily digest to Telegram: only new watch hits are reported (watch_hits); a no-op without a token.
    [ "$last_long" = "$(date +%F)" ] && log "digest: $(uv run reso digest --days 7 --send -o /dev/null 2>&1 | tail -1)"
  else
    process_range "$(date -d '7 days ago' +%F)" "$(date -d yesterday +%F)"
  fi
  sleep 21600
done
