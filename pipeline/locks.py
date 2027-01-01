"""One crawler at a time: an flock on `<data dir>/.crawl.lock`.

`scripts/backfill.sh` takes the lock for its whole life, sleeps included (a loop that waits out a
block must not be "helped" by another crawl), and `reso crawl` takes it for the time it runs. The
kernel drops an flock when the last process that holds it ends, so a crash, a `kill -9` or a container
restart cannot leave a stale lock: the file stays, and only its text (who held it last) is old. Never
delete the file to "free" it: a new file is a new lock, and the old holder would still be crawling.

The loop passes its open descriptor to its own crawls (RESO_CRAWL_LOCK_FD). The variable alone opens
nothing: the descriptor must really be this lock file, and taking the lock through it only succeeds
when the parent holds it or nobody does.

The lock protects one data directory (and the directory of the database, when RESO_DB_PATH puts it
elsewhere). Two hosts, or two unrelated data directories, are not covered.
"""
from __future__ import annotations

import fcntl
import os
import socket
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from pipeline.config import settings

EXIT_LOCKED = 4              # same code in scripts/backfill.sh
FD_ENV = "RESO_CRAWL_LOCK_FD"
WAIT_SECONDS = 5.0           # outlasts the instant in which `reso status` probes the lock


class CrawlLocked(RuntimeError):
    """Another crawler holds the lock of this data directory."""


def lock_path() -> Path:
    return settings.DATA_DIR / ".crawl.lock"


def read_holder(path: Path | None = None) -> dict:
    """What the last holder wrote: pid, host, started, cmd, ... Empty when nothing was written."""
    try:
        text = (path or lock_path()).read_text(errors="replace")
    except OSError:
        return {}
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


def is_held(path: Path | None = None) -> bool:
    """Probe without waiting. Takes a shared lock for an instant, which starters tolerate (they wait)."""
    try:
        fd = os.open(path or lock_path(), os.O_RDONLY)
    except FileNotFoundError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)


def _inherited_fd(path: Path) -> int | None:
    """The parent loop's descriptor, when it is open and really is this lock file."""
    try:
        fd = int(os.environ[FD_ENV])
        mine, wanted = os.fstat(fd), os.stat(path)
    except (KeyError, ValueError, OSError, OverflowError):
        return None
    return fd if (mine.st_dev, mine.st_ino) == (wanted.st_dev, wanted.st_ino) else None


@contextmanager
def crawl_lock(wait: float = WAIT_SECONDS):
    """Hold the crawl lock, or raise CrawlLocked."""
    beside_db = Path(settings.DB_PATH).parent / ".crawl.lock"
    with _hold(lock_path(), wait):
        if beside_db.resolve() == lock_path().resolve():
            yield
        else:
            with _hold(beside_db, wait):
                yield


@contextmanager
def _hold(path: Path, wait: float):
    path.parent.mkdir(parents=True, exist_ok=True)
    inherited = _inherited_fd(path)
    fd = inherited if inherited is not None else os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    holder = ", ".join(f"{k}={v}" for k, v in read_holder(path).items()) or "unknown holder"
                    raise CrawlLocked(f"another crawler is using {path.parent} ({holder})") from None
                time.sleep(0.1)
        if inherited is None:
            os.ftruncate(fd, 0)
            os.write(fd, (f"pid={os.getpid()}\nhost={socket.gethostname()}\n"
                          f"started={datetime.now().astimezone().isoformat(timespec='seconds')}\n"
                          "cmd=reso crawl\n").encode())
        yield
    finally:
        if inherited is None:
            os.close(fd)
