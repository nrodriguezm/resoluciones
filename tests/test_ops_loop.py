"""scripts/backfill.sh, its lock and its healthcheck, run with bash against a fake `uv`. No network:
the fake answers for every `uv run reso ...`, and proxies point nowhere where the real CLI runs."""
import datetime as dt
import fcntl
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from pipeline import locks
from pipeline.config import settings

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "backfill.sh"
HEALTH = ROOT / "scripts" / "healthcheck.sh"

# `uv run reso STAGE ...`: log the call; for a crawl, play the next line of crawl.script
# ("EXITCODE OUTPUT", the last one repeats), else a clean summary.
FAKE_UV = r"""#!/usr/bin/env bash
shift 2
echo "$*" >>"$FAKE/calls"
{ : >&9; } 2>/dev/null && echo "$1" >>"$FAKE/has_fd9"
if [ "$1" != crawl ]; then
  [ "$1" = "${FAKE_SLOW:-}" ] && /bin/sleep 4
  [ "$1" = "${FAKE_FAILS:-}" ] && { echo "$1: no luck"; exit 2; }
  echo "$1: fake ok"; exit 0
fi
n=$(($(cat "$FAKE/n" 2>/dev/null || echo 0) + 1)); echo "$n" >"$FAKE/n"
[ -n "${FAKE_CRAWL_SECONDS:-}" ] && /bin/sleep "$FAKE_CRAWL_SECONDS"
line="0 crawl $3..$5: dates=1 (empty=0) listed=2 discovered=2 fetched=2 skipped=0 failed=0 pending=0"
if [ -f "$FAKE/crawl.script" ]; then
  total=$(grep -c '' "$FAKE/crawl.script")
  line=$(sed -n "$((n < total ? n : total))p" "$FAKE/crawl.script")
fi
[[ " $* " == *" --report-new "* ]] && echo "crawl new: 2 newly listed in $3..$5 by month [2026-10=2] by office [/4700=2]"
[ -n "${line#* }" ] && printf '%s\n' "${line#* }"
exit "${line%% *}"
"""
# Records the nap and ends the loop (its parent) after STOP_AFTER naps.
FAKE_SLEEP = r"""#!/usr/bin/env bash
echo "$1" >>"$FAKE/sleeps"
{ : >&9; } 2>/dev/null && echo sleep >>"$FAKE/has_fd9"
if [ "$(grep -c '' "$FAKE/sleeps")" -ge "${STOP_AFTER:-1}" ]; then kill -9 "$PPID"; fi
"""


class Loop:
    def __init__(self, tmp: Path):
        self.data, self.fake, bin_ = tmp / "data", tmp / "fake", tmp / "bin"
        for folder in (self.data, self.fake, bin_):
            folder.mkdir()
        for name, text in (("uv", FAKE_UV), ("sleep", FAKE_SLEEP)):
            (bin_ / name).write_text(text)
            (bin_ / name).chmod(0o755)
        clean = {k: v for k, v in os.environ.items() if not k.startswith("RESO_")}
        self.env = {**clean, "PATH": f"{bin_}:{os.environ['PATH']}", "FAKE": str(self.fake), "RESO_DATA_DIR": str(self.data)}

    def run(self, *args, script=None, **env):
        if script is not None:
            (self.fake / "crawl.script").write_text("\n".join(script) + "\n")
        return subprocess.run(["bash", str(SCRIPT), *(str(a) for a in args)], env={**self.env, **env},
                              capture_output=True, text=True, timeout=60)

    def call(self, code: str, **env) -> str:
        """Source the script (defines functions, runs nothing) and run `code`."""
        done = subprocess.run(["bash", "-c", f'source "{SCRIPT}"; {code}'], env={**self.env, **env},
                              capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    def lines(self, name: str) -> list[str]:
        path = self.fake / name
        return path.read_text().splitlines() if path.exists() else []

    def crawls(self) -> list[str]:
        return [line for line in self.lines("calls") if line.startswith("crawl ")]

    def read(self, name: str) -> str:
        return (self.data / name).read_text().strip()

    @property
    def log(self) -> str:
        return self.read("logs/backfill.log")


@pytest.fixture
def loop(tmp_path):
    return Loop(tmp_path)


THIS_YEAR = dt.date.today().year


def month_back(n: int) -> str:
    today = dt.date.today()
    index = today.year * 12 + today.month - 1 - n
    return f"{index // 12:04d}-{index % 12 + 1:02d}-01"


# ------------------------------------------------------------------ one crawler only

def hold_lock(path: Path):
    handle = open(path, "a+")
    fcntl.flock(handle, fcntl.LOCK_EX)
    return handle


def test_second_instance_is_refused(loop):
    with hold_lock(loop.data / ".crawl.lock") as holder:
        holder.write("pid=77\nhost=other\n")
        holder.flush()
        done = loop.run(THIS_YEAR)
    assert done.returncode == locks.EXIT_LOCKED == 4
    assert "REFUSED" in done.stderr and "pid=77 host=other" in done.stderr
    assert loop.lines("calls") == [] and not (loop.data / "logs/backfill.log").exists()
    assert "pid=77" in loop.read(".crawl.lock")           # the holder's text is not overwritten


def test_lock_left_by_a_killed_loop_is_taken_over(loop):
    first = loop.run(THIS_YEAR, RESO_NOW="2027-01-02 10:00")          # killed with -9 by the fake sleep
    assert first.returncode == -signal.SIGKILL
    assert "cmd=scripts/backfill.sh" in loop.read(".crawl.lock")      # the file stays; the lock does not
    assert loop.run(THIS_YEAR, RESO_NOW="2027-01-02 10:00").returncode == -signal.SIGKILL
    assert loop.log.count("backfill start") == 2


def test_lock_outlives_the_loop_while_its_crawl_is_still_running(loop):
    """kill -9 of the loop leaves the crawl alive for a moment: that is still one crawler too many."""
    process = subprocess.Popen(["bash", str(SCRIPT), str(THIS_YEAR - 1)], env={**loop.env, "FAKE_CRAWL_SECONDS": "3"},
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 20
    while not loop.crawls() and time.monotonic() < deadline:
        time.sleep(0.05)
    process.kill()
    process.wait()
    lock = loop.data / ".crawl.lock"
    assert locks.is_held(lock)
    while locks.is_held(lock) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not locks.is_held(lock)


def test_a_stage_left_behind_by_a_kill_does_not_hold_the_lock(loop):
    process = subprocess.Popen(["bash", str(SCRIPT), str(THIS_YEAR - 1)], env={**loop.env, "FAKE_SLOW": "parse"},
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 20
    while "parse" not in loop.lines("calls") and time.monotonic() < deadline:
        time.sleep(0.05)
    lock = loop.data / ".crawl.lock"
    assert locks.is_held(lock)
    process.kill()
    process.wait()
    time.sleep(0.3)
    assert not locks.is_held(lock)                        # parse still has more than 3 s to go


@pytest.mark.skipif(shutil.which("uv") is None, reason="uv is not installed")
def test_descriptor_survives_the_real_uv_run(loop):
    """bash -> uv run -> python: what the whole guard rests on."""
    code = "from pipeline import locks\nwith locks.crawl_lock(wait=0): print('mine')"
    shell = f"""exec 9>>"$RESO_DATA_DIR/.crawl.lock"; flock -n 9 || exit 1; export RESO_CRAWL_LOCK_FD=9
uv run --no-sync python -c "{code}"; uv run --no-sync python -c "{code}" 9>&-"""
    done = subprocess.run(["bash", "-c", shell], cwd=ROOT, env={**loop.env, "PATH": os.environ["PATH"]},
                          capture_output=True, text=True, timeout=60)
    assert done.stdout == "mine\n" and done.returncode != 0 and "CrawlLocked" in done.stderr


def test_only_the_crawl_inherits_the_lock(loop):
    (loop.data / ".embed-enabled").touch()
    loop.run(THIS_YEAR, RESO_NOW="2027-01-04 10:00")
    assert {"parse", "facts", "classify", "publish", "digest"} <= {c.split()[0] for c in loop.lines("calls")}
    assert set(loop.lines("has_fd9")) == {"crawl"}


def reso_crawl(env):
    """The real CLI. If the lock failed to stop it, the dead proxy would."""
    dead = {k: "http://127.0.0.1:9" for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "https_proxy", "http_proxy")}
    return subprocess.run([sys.executable, "-m", "pipeline.cli", "crawl", "--limit", "0", "--index-only",
                           "--from", "2026-12-29", "--to", "2026-12-29"],
                          cwd=ROOT, env={**env, **dead}, capture_output=True, text=True, timeout=60)


def test_manual_crawl_is_refused_while_the_lock_is_held(loop):
    with hold_lock(loop.data / ".crawl.lock"):
        done = reso_crawl(loop.env)
        assert done.returncode == locks.EXIT_LOCKED and "REFUSED" in done.stderr
        # the database of the loop, reached with another data directory
        elsewhere = {**loop.env, "RESO_DATA_DIR": str(loop.data.parent / "x"), "RESO_DB_PATH": str(loop.data / "r.db")}
        assert reso_crawl(elsewhere).returncode == locks.EXIT_LOCKED
        # claiming to be the loop's child does not help without the loop's descriptor
        assert reso_crawl({**loop.env, "RESO_CRAWL_LOCK_FD": "9"}).returncode == locks.EXIT_LOCKED


def test_lock_through_the_inherited_descriptor(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    monkeypatch.setattr(settings, "DB_PATH", tmp_path / "r.db")
    with hold_lock(tmp_path / ".crawl.lock") as parent:
        with pytest.raises(locks.CrawlLocked):
            with locks.crawl_lock(wait=0):
                pass
        monkeypatch.setenv(locks.FD_ENV, str(parent.fileno()))
        with locks.crawl_lock(wait=0):
            assert locks.is_held()
        assert locks.is_held()                            # the child does not free the parent's lock
        with open(tmp_path / "other", "w") as other:      # a descriptor of another file is ignored
            monkeypatch.setenv(locks.FD_ENV, str(other.fileno()))
            with pytest.raises(locks.CrawlLocked):
                with locks.crawl_lock(wait=0):
                    pass
    monkeypatch.delenv(locks.FD_ENV)
    with locks.crawl_lock(wait=0):
        assert locks.read_holder()["pid"] == str(os.getpid())
    assert not locks.is_held()


# ------------------------------------------------------------------ log rotation

def test_rotation_keeps_n_files_and_every_line(loop):
    (loop.data / "logs").mkdir()
    loop.call('for i in $(seq 1 30); do log "line $i"; done >/dev/null', RESO_LOG_MAX_BYTES="200", RESO_LOG_KEEP="9")
    logs = loop.data / "logs"
    files = sorted(logs.glob("backfill.log*"), key=lambda p: -int(p.suffix[1:]) if p.suffix[1:].isdigit() else 0)
    text = "".join(p.read_text() for p in files)
    assert [line.split("line ")[1] for line in text.splitlines()] == [str(i) for i in range(1, 31)]
    assert len(files) > 2 and all(p.stat().st_size < 200 + 40 for p in files)


def test_rotation_drops_the_oldest(loop):
    (loop.data / "logs").mkdir()
    loop.call('for i in $(seq 1 60); do log "line $i"; done >/dev/null', RESO_LOG_MAX_BYTES="100", RESO_LOG_KEEP="2")
    names = {p.name for p in (loop.data / "logs").iterdir()}
    assert names == {"backfill.log", "backfill.log.1", "backfill.log.2"}
    assert loop.log.endswith("line 60")


# ------------------------------------------------------------------ backfill and failures

def test_backfill_walks_months_and_resumes(loop):
    (loop.data / ".backfill-next-month").write_text(month_back(2) + "\n")
    floor = int(month_back(4)[:4])
    loop.run(floor, RESO_NOW="2027-01-02 10:00")          # a Saturday: no check after the backfill
    expected, n = [], 2
    while int(month_back(n)[:4]) >= floor:
        expected.append(month_back(n))
        n += 1
    assert [c.split()[2] for c in loop.crawls()] == expected
    assert loop.read(".backfill-next-month") == month_back(n)
    assert loop.lines("sleeps") == ["300"]
    loop.run(floor, RESO_NOW="2027-01-02 10:00")          # restart at the floor: nothing is crawled again
    assert len(loop.crawls()) == len(expected)


def test_damaged_state_file_starts_from_the_current_month(loop):
    (loop.data / ".backfill-next-month").write_text("garbage\n")
    loop.run(month_back(0)[:4], RESO_NOW="2027-01-02 10:00")
    assert "resuming" not in loop.log and loop.read(".backfill-next-month") < month_back(0)


PAST = THIS_YEAR - 1          # a floor and a state that always leave one past month to do


def start_at_december(loop):
    (loop.data / ".backfill-next-month").write_text(f"{PAST}-12-01\n")


def test_block_waits_two_hours_and_a_restart_does_not_shorten_it(loop):
    start_at_december(loop)
    loop.run(PAST, script=["3 crawl: BLOCKED by the site's bot protection, stopping (x)"], STOP_AFTER="2")
    assert loop.lines("sleeps") == ["300", "300"] and len(loop.crawls()) == 1
    assert "sleeping 7200s" in loop.log and [c for c in loop.lines("calls") if not c.startswith("crawl")] == []
    assert 7000 < int(loop.read(".blocked-until")) - time.time() <= 7200
    loop.run(PAST, STOP_AFTER="3")                        # restarted in the middle of the wait
    assert len(loop.crawls()) == 1 and "blocked by the site earlier; waiting" in loop.log
    assert loop.read(".backfill-heartbeat") == "waiting after a block"
    (loop.data / ".blocked-until").write_text(f"{int(time.time()) - 1}\n")
    loop.run(PAST, STOP_AFTER="4", script=["3 x"])
    assert [c.split()[2] for c in loop.crawls()] == [f"{PAST}-12-01"] * 2      # the same month again


def test_full_block_sleep_is_two_hours(loop):
    (loop.data / "logs").mkdir()
    (loop.fake / "crawl.script").write_text("3 crawl: BLOCKED\n")
    assert loop.call("process_range 2026-10-01 2026-10-31 >/dev/null; echo $?", STOP_AFTER="99") == "1"
    assert sum(map(int, loop.lines("sleeps"))) == 7200


@pytest.mark.parametrize("answer, code, slept, stages", [
    ("1 ", "1", 900, False),                                                          # no output at all
    ("1 sqlite3.OperationalError: database is locked", "1", 900, False),
    ("0 crawl a..b: dates=31 (empty=0) listed=9 discovered=9 fetched=7 skipped=0 failed=2 pending=2", "2", 1800, True),
    ("0 crawl a..b: dates=30 (empty=0) listed=9 discovered=9 fetched=9 skipped=0 failed=0 pending=0"
     " failed_dates=2026-10-04", "3", 1800, True),
    ("0 crawl a..b: dates=0 (empty=0) listed=0 discovered=0 fetched=0 skipped=0 failed=0 pending=0"
     " failed_dates=2026-10-01,2026-10-02 aborted=listings", "1", 1800, True),
])
def test_failures_wait_and_ask_for_a_retry(loop, answer, code, slept, stages):
    (loop.data / "logs").mkdir()
    (loop.fake / "crawl.script").write_text(answer + "\n")
    assert loop.call("process_range 2026-10-01 2026-10-31 >/dev/null; echo $?", STOP_AFTER="99") == code
    assert sum(map(int, loop.lines("sleeps"))) == slept
    assert ("parse" in loop.lines("calls")) is stages


def test_pending_month_is_retried_and_not_skipped(loop):
    start_at_december(loop)
    loop.run(PAST, script=["0 crawl x: fetched=1 pending=3"], STOP_AFTER=str(6 * 5))
    assert {c.split()[2] for c in loop.crawls()} == {f"{PAST}-12-01"} and len(loop.crawls()) == 5
    assert loop.read(".backfill-next-month") == f"{PAST}-12-01"


def test_listing_that_always_fails_is_given_up_after_three_tries(loop):
    start_at_december(loop)
    loop.run(PAST, script=["0 crawl x: fetched=0 pending=0 failed_dates=2025-12-04"], STOP_AFTER=str(6 * 3 + 1))
    months = [c.split()[2] for c in loop.crawls()]
    assert months == [f"{PAST}-12-01"] * 3 + [f"{PAST}-11-01"]
    assert "WARNING" in loop.log


def test_site_outage_never_skips_a_month(loop):
    start_at_december(loop)
    loop.run(PAST, script=["0 crawl x: fetched=0 pending=0 failed_dates=a,b aborted=listings"], STOP_AFTER=str(6 * 6))
    assert {c.split()[2] for c in loop.crawls()} == {f"{PAST}-12-01"} and len(loop.crawls()) == 6


def test_warning_after_the_summary_does_not_hide_it(loop):
    (loop.data / "logs").mkdir()
    fake = loop.data.parent / "bin" / "uv"
    fake.write_text(FAKE_UV.replace('exit "${line%% *}"', 'echo "ResourceWarning: x" >&2\nexit "${line%% *}"'))
    assert loop.call("process_range 2026-10-01 2026-10-31 >/dev/null; echo $?") == "0"


def test_loop_stops_when_its_own_crawl_is_refused(loop):
    start_at_december(loop)
    assert loop.run(PAST, script=["4 crawl: REFUSED"]).returncode == locks.EXIT_LOCKED
    assert len(loop.crawls()) == 1


def test_disk_ceiling_stops_the_loop(loop):
    assert loop.run(THIS_YEAR, 0).returncode == 1
    assert loop.crawls() == [] and "STOP" in loop.log


@pytest.mark.parametrize("name, value", [("RESO_KEEP_INTERVAL_HOURS", "0"), ("RESO_LATE_INTERVAL_DAYS", "x"),
                                         ("RESO_LOG_KEEP", "0"), ("RESO_KEEP_FROM_HOUR", "08"),
                                         ("RESO_KEEP_UNTIL_HOUR", "8"), ("RESO_KEEP_DAYS", "89"),
                                         ("RESO_BLOCK_SLEEP", "0"), ("RESO_REQUEST_DELAY", "2,5")])
def test_bad_configuration_is_refused(loop, name, value):
    done = loop.run(THIS_YEAR, **{name: value})
    assert done.returncode == 2 and "must be" in done.stderr and loop.lines("calls") == []


# ------------------------------------------------------------------ keep current

def epoch(text: str) -> int:
    return int(dt.datetime.fromisoformat(text).timestamp())


@pytest.mark.parametrize("now, recent, late, expected", [
    # never checked: the weekly window goes first and stands in for the recent one
    ("2027-01-04 08:00", None, None, "late 2026-10-01 2027-01-03"),
    ("2027-01-04 08:00", None, "2027-01-01 08:00", "recent 2026-12-01 2027-01-03"),
    ("2027-01-04 13:59", "2027-01-04 08:00", "2027-01-01 08:00", "wait"),
    ("2027-01-04 14:00", "2027-01-04 08:00", "2027-01-01 08:00", "recent 2026-12-01 2027-01-03"),
    ("2027-01-04 07:59", "2027-01-01 08:00", "2027-01-01 08:00", "wait"),          # before the window
    ("2027-01-04 20:00", "2027-01-01 08:00", "2027-01-01 08:00", "wait"),          # after it
    ("2027-01-02 10:00", None, None, "wait"),                                      # Saturday
    ("2027-01-08 08:00", "2027-01-07 14:00", "2027-01-01 08:00", "late 2026-10-01 2027-01-07"),
    ("2027-03-31 09:00", None, "2027-03-30 09:00", "recent 2027-02-01 2027-03-30"),   # no '31 February'
    ("2027-01-01 09:00", None, "2026-12-31 09:00", "recent 2026-12-01 2026-12-31"),
    ("2027-01-04 09:00", "2030-01-01 00:00", "2027-01-01 08:00", "recent 2026-12-01 2027-01-03"),  # clock was wrong
])
def test_keep_current_schedule(loop, now, recent, late, expected):
    for name, value in ((".keep-last-recent", recent), (".keep-last-late", late)):
        if value:
            (loop.data / name).write_text(f"{epoch(value)}\n")
    assert loop.call("keep_decision", RESO_NOW=now) == expected


def test_keep_current_schedule_is_configurable(loop):
    (loop.data / ".keep-last-late").write_text(f"{epoch('2027-01-02 08:00')}\n")
    assert loop.call("keep_decision", RESO_NOW="2027-01-03 23:00", RESO_KEEP_DAYS="7", RESO_KEEP_UNTIL_HOUR="24") == \
        "recent 2026-12-01 2027-01-02"
    assert loop.call("keep_decision", RESO_NOW="2027-01-04 09:00", RESO_LATE_INTERVAL_DAYS="2", RESO_LATE_MONTHS="5") == \
        "late 2026-08-01 2027-01-03"


def at_floor(loop):
    (loop.data / ".backfill-next-month").write_text(f"{THIS_YEAR - 2}-12-01\n")


def test_keep_current_checks_once_and_logs_what_was_late(loop):
    at_floor(loop)
    loop.run(THIS_YEAR - 1, RESO_NOW="2027-01-04 10:00", STOP_AFTER="3")
    assert loop.crawls() == ["crawl --from 2026-10-01 --to 2027-01-03 --report-new"]      # then only waiting
    assert "late check 2026-10-01..2027-01-03" in loop.log and "by office [/4700=2]" in loop.log
    assert loop.read(".keep-last-late") == loop.read(".keep-last-recent") == str(epoch("2027-01-04 10:00"))
    assert sum(c.startswith("digest") for c in loop.lines("calls")) == 1
    loop.run(THIS_YEAR - 1, RESO_NOW="2027-01-04 16:00", STOP_AFTER="4")                  # a restart, 6 h later
    assert loop.crawls()[1:] == ["crawl --from 2026-12-01 --to 2027-01-03 --report-new"]
    assert sum(c.startswith("digest") for c in loop.lines("calls")) == 1                  # once a day


def test_a_failed_stage_publishes_nothing_and_advances_nothing(loop):
    (loop.data / ".backfill-next-month").write_text(month_back(2) + "\n")
    loop.run(THIS_YEAR - 1, RESO_NOW="2027-01-02 10:00", FAKE_FAILS="facts", STOP_AFTER="4")      # naps are cut in 5 minutes
    calls = [c.split()[0] for c in loop.lines("calls")]
    assert calls == ["crawl", "parse", "entities", "aliases", "facts", "parse", "entities", "aliases", "facts"]   # never crawled again
    assert loop.read(".backfill-next-month") == month_back(2) and "nothing published" in loop.log


def test_failed_digest_is_tried_again_with_the_next_check(loop):
    at_floor(loop)
    loop.run(THIS_YEAR - 1, RESO_NOW="2027-01-04 10:00", FAKE_FAILS="digest")
    assert "digest FAILED (exit 2): digest: no luck" in loop.log and not (loop.data / ".keep-last-digest").exists()


def test_keep_current_stays_due_after_a_block(loop):
    at_floor(loop)
    loop.run(THIS_YEAR - 1, script=["3 crawl: BLOCKED"], RESO_NOW="2027-01-04 10:00", STOP_AFTER="5")
    assert len(loop.crawls()) == 1 and not (loop.data / ".keep-last-late").exists()


def test_keep_current_gives_up_a_document_that_never_arrives(loop):
    at_floor(loop)
    loop.run(THIS_YEAR - 1, script=["0 crawl x: fetched=0 pending=1"], RESO_NOW="2027-01-04 10:00",
             STOP_AFTER=str(6 * 3 + 2))
    assert len(loop.crawls()) == 3 and "leaving the rest to the next check" in loop.log
    assert (loop.data / ".keep-last-late").exists()


# ------------------------------------------------------------------ heartbeat

def health(loop, **env):
    return subprocess.run(["bash", str(HEALTH)], env={**loop.env, **env}, capture_output=True, text=True)


def test_heartbeat_and_healthcheck(loop):
    assert health(loop).returncode == 1                   # the loop never ran
    (loop.data / "logs").mkdir()
    loop.call('nap 7200 "waiting after a block"', STOP_AFTER="99")
    assert loop.lines("sleeps") == ["300"] * 24           # beats every 5 minutes, a block included
    done = health(loop)
    assert done.returncode == 0 and "waiting after a block" in done.stdout
    beat = loop.data / ".backfill-heartbeat"
    os.utime(beat, (time.time() - 10700,) * 2)
    assert health(loop).returncode == 0
    os.utime(beat, (time.time() - 10900,) * 2)
    assert health(loop).returncode == 1
    assert health(loop, RESO_HEARTBEAT_MAX_AGE="20000").returncode == 0
