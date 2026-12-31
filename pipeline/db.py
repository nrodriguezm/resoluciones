"""SQLite access: one local file, FTS5 for keywords, sqlite-vec for embeddings."""
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

import sqlite_vec

from pipeline.config import settings

SCHEMA_PATH = Path(__file__).parent / "sql" / "schema.sql"


def connect(db_path=None) -> sqlite3.Connection:
    """Open the database, load sqlite-vec and make sure the schema exists."""
    path = Path(db_path) if db_path else settings.DB_PATH
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=60)
    conn.row_factory = sqlite3.Row
    conn.enable_load_extension(True)
    sqlite_vec.load(conn)
    conn.enable_load_extension(False)
    conn.execute("pragma busy_timeout = 60000")  # several jobs may write concurrently
    conn.execute("pragma journal_mode = wal")
    conn.execute("pragma foreign_keys = on")
    conn.executescript(SCHEMA_PATH.read_text())
    conn.execute(
        "create virtual table if not exists chunks_vec using vec0("
        f"embedding float[{settings.EMBEDDING_DIM}] distance_metric=cosine)"
    )
    conn.commit()
    return conn


@contextmanager
def pipeline_run(conn: sqlite3.Connection, job_name: str):
    """Record a job run. Yields a dict; whatever the job puts in it is stored as metrics."""
    cur = conn.execute("insert into pipeline_runs (job_name) values (?)", (job_name,))
    run_id = cur.lastrowid
    conn.commit()
    metrics: dict = {}
    status = "ok"
    try:
        yield metrics
    except BaseException as exc:
        status = "error"
        metrics["error"] = repr(exc)
        raise
    finally:
        conn.execute(
            "update pipeline_runs set finished_at = datetime('now'), status = ?, metrics = ? where id = ?",
            (status, json.dumps(metrics, ensure_ascii=False), run_id),
        )
        conn.commit()
