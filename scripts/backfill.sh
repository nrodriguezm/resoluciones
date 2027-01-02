#!/usr/bin/env bash
# Retrieval loop. Two phases, one process, one crawler:
#   1. backfill: walk months backwards from the current month down to January of START_YEAR, running
#      every stage for each one;
#   2. keep current: re-check the current and the previous month a few times per working day, and the
#      last months once a week, because some offices publish weeks late.
# Safe to stop and restart at any time: every stage is idempotent and resumable.
#
#   scripts/backfill.sh [START_YEAR=2022] [MAX_GB=50]
#
# Exit codes: 1 disk ceiling reached, 2 bad configuration, 4 another crawler holds the lock.
#
# Environment (defaults in brackets):
#   RESO_DATA_DIR [data]
#   RESO_REQUEST_DELAY [2.5]          seconds between requests; `reso crawl` never goes below 2.5
#   RESO_BLOCK_SLEEP [7200]           pause after the site's bot protection answers; 7200 at least
#   RESO_KEEP_INTERVAL_HOURS [6]      keep current: hours between checks of the last two months
#   RESO_KEEP_DAYS [12345]            ... on these weekdays (1 = Monday ... 7 = Sunday)
#   RESO_KEEP_FROM_HOUR [8], RESO_KEEP_UNTIL_HOUR [20]   ... starting inside this window, local time
#   RESO_LATE_INTERVAL_DAYS [7]       days between re-checks of the late-publication window
#   RESO_LATE_MONTHS [3]              that window: this many whole months before the current one
#   RESO_LOG_MAX_BYTES [5242880], RESO_LOG_KEEP [5]      rotation of logs/backfill.log
#   RESO_NOW                          tests only: a fixed clock for the schedule
#
# Embedding is CPU-heavy, so it only runs when data/.embed-enabled exists.
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 2

START_YEAR="${1:-2022}"
MAX_GB="${2:-50}"
DATA_DIR="${RESO_DATA_DIR:-data}"
export RESO_DATA_DIR="$DATA_DIR"      # the same directory, so the same lock, for every stage
# Gentle on purpose: a faster crawl got this machine challenged by the site's bot protection.
export RESO_REQUEST_DELAY="${RESO_REQUEST_DELAY:-2.5}"
BLOCK_SLEEP="${RESO_BLOCK_SLEEP:-7200}"
KEEP_INTERVAL_HOURS="${RESO_KEEP_INTERVAL_HOURS:-6}"
KEEP_DAYS="${RESO_KEEP_DAYS:-12345}"
KEEP_FROM_HOUR="${RESO_KEEP_FROM_HOUR:-8}"
KEEP_UNTIL_HOUR="${RESO_KEEP_UNTIL_HOUR:-20}"
LATE_INTERVAL_DAYS="${RESO_LATE_INTERVAL_DAYS:-7}"
LATE_MONTHS="${RESO_LATE_MONTHS:-3}"
LOG_MAX_BYTES="${RESO_LOG_MAX_BYTES:-5242880}"
LOG_KEEP="${RESO_LOG_KEEP:-5}"

MAX_TRIES=3          # for what may never succeed (a listing that always fails): then go on, loudly
EXIT_LOCKED=4        # also pipeline/locks.py
LOG="$DATA_DIR/logs/backfill.log"
LOCK="$DATA_DIR/.crawl.lock"
HEARTBEAT="$DATA_DIR/.backfill-heartbeat"       # mtime = alive, content = what it is doing
STATE="$DATA_DIR/.backfill-next-month"
BLOCKED_UNTIL="$DATA_DIR/.blocked-until"
LAST_RECENT="$DATA_DIR/.keep-last-recent"
LAST_LATE="$DATA_DIR/.keep-last-late"
LAST_DIGEST="$DATA_DIR/.keep-last-digest"
KEEP_TRIES=0

check_config() {
  local name
  for name in START_YEAR MAX_GB BLOCK_SLEEP KEEP_INTERVAL_HOURS KEEP_DAYS KEEP_FROM_HOUR KEEP_UNTIL_HOUR \
              LATE_INTERVAL_DAYS LATE_MONTHS LOG_MAX_BYTES LOG_KEEP; do
    if ! [[ "${!name}" =~ ^(0|[1-9][0-9]*)$ ]]; then
      echo "backfill: $name must be a whole number, got '${!name}'" >&2
      return 2
    fi
  done
  if ((KEEP_INTERVAL_HOURS < 1 || LATE_INTERVAL_DAYS < 1 || LOG_KEEP < 1 || LOG_MAX_BYTES < 1)); then
    echo "backfill: intervals and log limits must be at least 1" >&2
    return 2
  fi
  if ((BLOCK_SLEEP < 7200)); then
    echo "backfill: RESO_BLOCK_SLEEP must be at least 7200 (the wait after a block is not negotiable)" >&2
    return 2
  fi
  if ! [[ "$RESO_REQUEST_DELAY" =~ ^[0-9]+(\.[0-9]+)?$ ]]; then
    echo "backfill: RESO_REQUEST_DELAY must be a number, got '$RESO_REQUEST_DELAY'" >&2
    return 2
  fi
  if ! [[ "$KEEP_DAYS" =~ ^[1-7]+$ ]] || ((KEEP_FROM_HOUR >= KEEP_UNTIL_HOUR || KEEP_UNTIL_HOUR > 24)); then
    echo "backfill: the keep-current schedule must be weekdays 1 to 7 and hours FROM < UNTIL <= 24: it would never run" >&2
    return 2
  fi
}

# One crawler only. The lock belongs to the open descriptor 9, so the kernel frees it when the last
# process that holds it ends: nothing stale survives a crash or a restart. `reso crawl` gets the
# descriptor (RESO_CRAWL_LOCK_FD) and everything else is started without it, so that after a kill
# only a crawl that is still running keeps the lock.
take_lock() {
  exec 9>>"$LOCK" || return 2
  if ! flock -w 5 9; then
    echo "backfill: REFUSED, another crawler is using $DATA_DIR ($(tr '\n' ' ' <"$LOCK"))." \
         "Only one may run against the site." >&2
    return "$EXIT_LOCKED"
  fi
  : >"$LOCK"
  printf 'pid=%s\nhost=%s\nstarted=%s\ncmd=scripts/backfill.sh\nstart_year=%s\nmax_gb=%s\n' \
    "$$" "${HOSTNAME:-?}" "$(date -Iseconds)" "$START_YEAR" "$MAX_GB" >&9
  export RESO_CRAWL_LOCK_FD=9
}

# Only the holder of the lock writes the log, so renaming it between two lines loses nothing.
rotate_log() {
  local size i
  size=$(stat -c %s "$LOG" 2>/dev/null) || return 0
  ((size >= LOG_MAX_BYTES)) || return 0
  for ((i = LOG_KEEP - 1; i >= 1; i--)); do
    if [ -e "$LOG.$i" ]; then mv -f "$LOG.$i" "$LOG.$((i + 1))"; fi
  done
  mv -f "$LOG" "$LOG.1"
}

log() {
  rotate_log
  echo "$(date '+%F %T') $*" | tee -a "$LOG"
}

beat() { echo "$*" >"$HEARTBEAT"; }

nap() {  # seconds what: a sleep that keeps the heartbeat alive
  local left="$1" step
  while ((left > 0)); do
    step=$((left < 300 ? left : 300))
    beat "$2"
    sleep "$step" 9>&-
    left=$((left - step))
  done
}

write_state() {  # file value: whole or not at all
  echo "$2" >"$1.tmp" && mv -f "$1.tmp" "$1"
}

read_epoch() {  # file: the number in it, 0 when missing or damaged
  local value=""
  [ -f "$1" ] && value=$(cat "$1")
  [[ "$value" =~ ^[1-9][0-9]{0,11}$ ]] && echo "$value" || echo 0
}

now_epoch() { date -d "${RESO_NOW:-now}" +%s; }

disk_ok() {
  local used_gb
  used_gb=$(du -s --block-size=1G "$DATA_DIR" 2>/dev/null | cut -f1)
  if [ "${used_gb:-0}" -ge "$MAX_GB" ]; then
    log "STOP: $DATA_DIR uses ${used_gb}G, limit is ${MAX_GB}G"
    return 1
  fi
}

# A restart must not cut short the wait that a block imposed.
wait_out_block() {
  local left
  left=$(($(read_epoch "$BLOCKED_UNTIL") - $(date +%s)))
  ((left > 0)) || return 0
  ((left > BLOCK_SLEEP)) && left=$BLOCK_SLEEP
  log "blocked by the site earlier; waiting ${left}s more"
  nap "$left" "waiting after a block"
}

stage() {  # name [options]: one local stage; its last line goes to the log. Returns its exit code.
  local out rc
  beat "$1"
  # Without the lock, pipe and subshell included: a stage left behind by a kill must not hold it.
  out=$(exec 9>&-; uv run reso "$@" 2>&1 | tail -1)
  rc=$?
  [ "$rc" = 0 ] || out="$1 FAILED (exit $rc): $out"
  log "$out"
  return "$rc"
}

local_stages() {  # every stage after the crawl, in order; stops at the first that fails
  stage parse && stage entities && stage aliases && stage facts || return 1
  if [ -e "$DATA_DIR/.embed-enabled" ]; then
    stage embed && stage classify || return 1      # classify needs embeddings
  fi
  stage publish --wait  # waits for a publish started by hand. The sanitized copy that the HTTP server reads; last, so it has all of the above
}

# Crawl a range and run the local stages on it. Every failure has already slept when it returns.
#   0 done   1 blocked, site down or broken: retry   2 documents pending: retry   3 only listings failed: retry
process_range() {  # from to [extra crawl options]
  local out last_line rc incomplete=0
  wait_out_block
  beat "crawl $1..$2"
  out=$(uv run reso crawl --from "$1" --to "$2" "${@:3}" 2>&1)
  rc=$?
  # The summary, wherever it is: a warning printed after it must not hide a good crawl.
  last_line=$(grep '^crawl .*fetched=' <<<"$out" | tail -1)
  [ -n "$last_line" ] || last_line=$(tail -1 <<<"$out")
  grep '^crawl new:' <<<"$out" | while IFS= read -r line; do log "$line"; done
  log "$last_line"
  if [ "$rc" = 3 ] || grep -q 'BLOCKED' <<<"$last_line"; then
    # The site's bot protection is answering. Never work around it: wait a long time.
    write_state "$BLOCKED_UNTIL" "$(($(date +%s) + BLOCK_SLEEP))"
    log "blocked by the site; sleeping ${BLOCK_SLEEP}s before retrying the same range"
    nap "$BLOCK_SLEEP" "waiting after a block"
    return 1
  fi
  if [ "$rc" = "$EXIT_LOCKED" ]; then
    log "STOP: the crawl was refused by a lock that this loop should hold; not retrying"
    exit "$EXIT_LOCKED"
  fi
  if [ "$rc" != 0 ] || ! grep -q 'fetched=' <<<"$last_line"; then
    # Not a crawl summary: the command itself failed (broken install, disk, database).
    log "crawl did not run for $1..$2 (exit $rc); sleeping 15 min before retrying"
    nap 900 "waiting after a failed crawl"
    return 1
  fi
  # The crawl gave up with work still to do (usually the start of a block, or a site in trouble).
  # Process what arrived, then wait and retry this range instead of moving on.
  if grep -q 'aborted=listings' <<<"$last_line"; then
    incomplete=1      # the site is down, which says nothing about this range: never give it up
  elif grep -Eq 'pending=[1-9]' <<<"$last_line"; then
    incomplete=2
  elif grep -q 'failed_dates=' <<<"$last_line"; then
    incomplete=3
  fi
  # A stage that fails leaves the database half updated: nothing is published and no state file advances. Only the
  # stages are tried again, never the crawl, so a broken stage asks nothing of the site.
  until local_stages; do
    log "$1..$2: a stage failed, nothing published; sleeping 15 min before running the stages again"
    nap 900 "waiting after a failed stage"
  done
  if [ "$incomplete" != 0 ]; then
    log "range $1..$2 is incomplete (documents or listings missing); sleeping 30 min before retrying it"
    nap 1800 "waiting to retry an incomplete range"
  fi
  return "$incomplete"
}

backfill() {
  local month saved first last yesterday rc tries=0
  month=$(date +%Y-%m-01)
  # Resume: months already completed in an earlier run are not listed again (the second phase
  # re-checks the recent ones). Delete the file to walk everything from today.
  if [ -s "$STATE" ] && saved=$(date -d "$(cat "$STATE")" +%Y-%m-01 2>/dev/null) && [[ "$saved" < "$month" ]]; then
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
      process_range "$first" "$last"
      rc=$?
      if [ "$rc" = 3 ] && ((++tries >= MAX_TRIES)); then
        log "WARNING: $first..$last still has listings that fail after $tries tries; moving on (see reso status)"
      elif [ "$rc" != 0 ]; then
        continue      # the same month again
      fi
    fi
    tries=0
    month=$(date -d "$month -1 month" +%Y-%m-01)
    write_state "$STATE" "$month"
  done
}

# What to do now in the second phase: "late FROM TO", "recent FROM TO" or "wait".
keep_decision() {
  local now day hour recent late this_month yesterday
  now=$(now_epoch)
  day=$(date -d "@$now" +%u)
  hour=$(date -d "@$now" +%-H)
  if [[ "$KEEP_DAYS" != *"$day"* ]] || ((hour < KEEP_FROM_HOUR || hour >= KEEP_UNTIL_HOUR)); then
    echo wait
    return
  fi
  recent=$(read_epoch "$LAST_RECENT")
  late=$(read_epoch "$LAST_LATE")
  # A date in the future (the clock was wrong) counts as never, or the checks would stop.
  ((recent > now)) && recent=0
  ((late > now)) && late=0
  this_month=$(date -d "@$now" +%Y-%m-01)
  yesterday=$(date -d "$(date -d "@$now" +%F) -1 day" +%F)
  if ((now - late >= LATE_INTERVAL_DAYS * 86400)); then
    # Never less than the recent window: this check stands in for that one.
    echo "late $(date -d "$this_month -$((LATE_MONTHS > 1 ? LATE_MONTHS : 1)) month" +%F) $yesterday"
  elif ((now - recent >= KEEP_INTERVAL_HOURS * 3600)); then
    echo "recent $(date -d "$this_month -1 month" +%F) $yesterday"
  else
    echo wait
  fi
}

keep_step() {  # one turn of the second phase
  local kind from to rc today
  read -r kind from to <<<"$(keep_decision)"
  if [ "$kind" = wait ]; then
    nap 900 "up to date; waiting for the next check"
    return
  fi
  log "$kind check $from..$to"
  process_range "$from" "$to" --report-new
  rc=$?
  if [ "$rc" = 1 ]; then return; fi      # blocked or broken; has slept, still due
  if [ "$rc" != 0 ]; then
    if ((++KEEP_TRIES < MAX_TRIES)); then return; fi
    log "WARNING: $from..$to still incomplete after $KEEP_TRIES tries; leaving the rest to the next check"
  fi
  KEEP_TRIES=0
  write_state "$LAST_RECENT" "$(now_epoch)"
  [ "$kind" = late ] && write_state "$LAST_LATE" "$(now_epoch)"
  # Daily digest to Telegram: only new watch hits are reported (watch_hits); a no-op without a token.
  today=$(date -d "@$(now_epoch)" +%F)
  if [ "$(cat "$LAST_DIGEST" 2>/dev/null)" != "$today" ]; then
    # A failure (no token, Telegram down) is tried again with the next check.
    stage digest --days 7 --send -o /dev/null && write_state "$LAST_DIGEST" "$today"
  fi
}

main() {
  check_config || exit 2
  mkdir -p "$DATA_DIR/logs" || exit 2
  take_lock || exit $?
  log "backfill start: down to $START_YEAR, limit ${MAX_GB}G"
  backfill
  log "backfill complete; keeping current: last two months every ${KEEP_INTERVAL_HOURS}h" \
      "(weekdays $KEEP_DAYS, ${KEEP_FROM_HOUR}-${KEEP_UNTIL_HOUR}h), last $LATE_MONTHS months every ${LATE_INTERVAL_DAYS} days"
  while true; do
    disk_ok || exit 1
    keep_step
  done
}

# Sourcing the file (tests) defines the functions and runs nothing.
if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  main
fi
