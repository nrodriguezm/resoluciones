"""SQLite access: one local file, FTS5 for keywords, sqlite-vec for embeddings."""
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

import sqlite_vec

from pipeline.config import settings
from pipeline.config.category_aliases import CANONICAL
from pipeline.transforms.normalize import norm

SCHEMA_PATH = Path(__file__).parent / "sql" / "schema.sql"

# Columns added after the first databases were created. schema.sql has them for new files;
# existing files get them here, once, with `alter table ... add column` (cheap and safe while
# other jobs run: no table is rebuilt).
_ADDED_COLUMNS = (
    ("resoluciones", "departamento_norm", "text"),
    ("resoluciones", "tema_norm", "text"),
    ("entities", "nombre_norm", "text"),
    ("entities", "posible_persona_fisica", "integer"),   # organizations only, filled by `reso aliases`
    ("actores", "rut_fuente", "text"),                   # these four: `reso aliases`, see schema.sql
    ("actores", "rut_valido", "integer"),
    ("actores", "rut_estado", "text"),
    ("actores", "rut_nombre", "text"),
    ("actores", "sigla", "text"),
)
# Indexes over the added columns: they can only be created once the columns exist.
_POST_SQL = """
create index if not exists resoluciones_norm_depto_tema_fecha
  on resoluciones(departamento_norm, tema_norm, fecha);
-- Covering index for refresh_derived(): raw value next to its canonical value.
create index if not exists resoluciones_category_pairs
  on resoluciones(departamento, departamento_norm, tema, tema_norm);
-- Covering (rowid, payload_hash): lets the jobs find changed documents without reading texto.
create index if not exists resoluciones_payload_hash on resoluciones(payload_hash);
-- Covering: the distinct signature lines, for `reso aliases`.
create index if not exists resoluciones_firmante on resoluciones(firmante);
create index if not exists entities_nombre_norm_missing on entities(id) where nombre_norm is null;
"""
# Substring search over entity names: FTS5 with the trigram tokenizer, external content.
_ENTITIES_FTS_SQL = (
    "create virtual table entities_fts using fts5("
    "valor_norm, nombre_norm, content='entities', content_rowid='id', tokenize='trigram')",
    "insert into entities_fts(entities_fts) values ('rebuild')",
    "create trigger entities_fts_ai after insert on entities begin "
    "insert into entities_fts(rowid, valor_norm, nombre_norm) "
    "values (new.id, new.valor_norm, new.nombre_norm); end",
    "create trigger entities_fts_ad after delete on entities begin "
    "insert into entities_fts(entities_fts, rowid, valor_norm, nombre_norm) "
    "values ('delete', old.id, old.valor_norm, old.nombre_norm); end",
    "create trigger entities_fts_au after update of valor_norm, nombre_norm on entities begin "
    "insert into entities_fts(entities_fts, rowid, valor_norm, nombre_norm) "
    "values ('delete', old.id, old.valor_norm, old.nombre_norm); "
    "insert into entities_fts(rowid, valor_norm, nombre_norm) "
    "values (new.id, new.valor_norm, new.nombre_norm); end",
)
REFRESH_BATCH = 500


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
    _migrate(conn)
    conn.executescript((SCHEMA_PATH.parent / "facts.sql").read_text())  # structured facts tier (reso facts)
    conn.execute(
        "create virtual table if not exists chunks_vec using vec0("
        f"embedding float[{settings.EMBEDDING_DIM}] distance_metric=cosine)"
    )
    conn.commit()
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """Additive, idempotent schema upgrades. Runs on every connect(); a no-op once applied."""
    for table, column, decl in _ADDED_COLUMNS:
        present = {row[1] for row in conn.execute(f"pragma table_info({table})")}
        if column in present:
            continue
        try:
            conn.execute(f"alter table {table} add column {column} {decl}")
        except sqlite3.OperationalError as exc:      # another process added it meanwhile
            if "duplicate column" not in str(exc).lower():
                raise
    conn.executescript(_POST_SQL)
    exists = "select 1 from sqlite_master where type = 'table' and name = 'entities_fts'"
    if conn.execute(exists).fetchone() is None:
        # One transaction: the index is built from the rows that exist and the triggers that
        # keep it in sync start in the same instant, so no write can fall in between.
        conn.execute("begin immediate")
        try:
            if conn.execute(exists).fetchone() is None:
                for statement in _ENTITIES_FTS_SQL:
                    conn.execute(statement)
            conn.execute("commit")
        except BaseException:
            conn.execute("rollback")
            raise


def refresh_derived(conn: sqlite3.Connection, batch: int = REFRESH_BATCH) -> dict:
    """Fill the stored canonical columns wherever they are missing or stale.

    resoluciones.departamento_norm / tema_norm follow pipeline/config/category_aliases.py (so
    an edit of the alias map is applied to the rows already stored) and entities.nombre_norm
    follows nombre. Cheap when there is nothing to do (covering indexes), and commits every
    `batch` rows so it can run next to the other jobs. The parse and entities jobs call it on
    every run; call it after writing those tables by hand.
    """
    changed = {"departamento_norm": 0, "tema_norm": 0, "nombre_norm": 0}
    for column, canonical in CANONICAL.items():
        target = f"{column}_norm"
        pairs = conn.execute(
            f"select distinct {column}, {target} from resoluciones where {column} is not null"
        ).fetchall()
        for raw, stored in pairs:
            wanted = canonical(raw)
            if wanted == stored:
                continue
            while True:
                cur = conn.execute(
                    f"update resoluciones set {target} = ? where id in ("
                    f"select id from resoluciones where {column} = ? and {target} is ? limit ?)",
                    (wanted, raw, stored, batch),
                )
                conn.commit()
                changed[target] += cur.rowcount
                if cur.rowcount < batch:
                    break
    while True:
        rows = conn.execute(
            "select id, nombre from entities where nombre_norm is null limit ?", (batch,)
        ).fetchall()
        if not rows:
            break
        conn.executemany(
            "update entities set nombre_norm = ? where id = ?",
            [(norm(row[1]), row[0]) for row in rows],
        )
        conn.commit()
        changed["nombre_norm"] += len(rows)
    return changed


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
