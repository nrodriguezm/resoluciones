"""Load the national supplier register (RUPE) into `rut_registro`. A step of `reso aliases`.

Input: settings.RUT_REGISTER_PATH (RESO_RUT_REGISTER, default $RESO_DATA_DIR/ruts.csv), a UTF-8 CSV with the
header `rut,nombre,estado,nombre_norm`, one row per RUT. It is optional data and is never committed.

- No file: the table is emptied, so the actors are built from the texts alone. That is how to undo it.
- A file that cannot be used (bad header, or less than half of the rows already loaded, as in a copy cut
  short) is not loaded: the table keeps what it has and the metrics of the run say why.
- Rows with an invalid RUT are skipped. So is every name that does not say it is an organization (no legal
  form at its end, no first word such as COOPERATIVA or CLUB): the register also lists sole proprietors, and this
  database must not become a directory of people. The query tools cannot read the table either.

nombre_norm is computed here (transforms/registro_rut.palabras); the column of the file is not used.
"""
from __future__ import annotations

import csv
import os
from pathlib import Path

from pipeline.config import settings
from pipeline.transforms import registro_rut as rr

COLUMNS = ("rut", "nombre", "estado")
BATCH = 500


def read_register(path: Path) -> tuple[dict[str, tuple], dict]:
    """rut -> (nombre, estado, nombre_norm) of the usable rows, and what was left out."""
    rows: dict[str, tuple] = {}
    stats = {"registro_rut_invalido": 0, "registro_personas": 0}
    with open(path, encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not set(COLUMNS) <= set(reader.fieldnames or ()):
            raise ValueError(f"header {reader.fieldnames} lacks {', '.join(COLUMNS)}")
        for row in reader:
            rut, nombre = (row["rut"] or "").strip(), " ".join((row["nombre"] or "").split())
            if not rr.rut_valido(rut) or not nombre:
                stats["registro_rut_invalido"] += 1
            elif not rr.es_organizacion(nombre):
                stats["registro_personas"] += 1
            else:
                rows[rut] = (nombre, (row["estado"] or "").strip() or None, " ".join(rr.palabras(nombre)))
    return rows, stats


def load_register(conn, path: Path | None = None) -> dict:
    """Bring rut_registro in line with the file. Idempotent, written as a diff. Returns metrics."""
    path = Path(path or settings.RUT_REGISTER_PATH)
    current = {row[0]: tuple(row)[1:] for row in conn.execute("select rut, nombre, estado, nombre_norm from rut_registro")}
    stats: dict = {}
    if os.path.lexists(path):        # a broken link or a folder is an error, not 'no file'
        try:
            wanted, stats = read_register(path)
        except (ValueError, OSError, csv.Error) as exc:
            return {"registro_filas": len(current), "registro_error": str(exc)}
        if len(wanted) * 2 < len(current):
            return {"registro_filas": len(current),
                    "registro_error": f"{len(wanted)} usable rows, {len(current)} loaded before: not replaced"}
    else:
        wanted = {}
    changed = [(rut, *row) for rut, row in wanted.items() if current.get(rut) != row]
    gone = [(rut,) for rut in current if rut not in wanted]
    for start in range(0, len(gone), BATCH):
        conn.executemany("delete from rut_registro where rut = ?", gone[start:start + BATCH])
        conn.commit()
    for start in range(0, len(changed), BATCH):
        conn.executemany("insert or replace into rut_registro (rut, nombre, estado, nombre_norm) values (?, ?, ?, ?)",
                         changed[start:start + BATCH])
        conn.commit()
    return {"registro_filas": len(wanted), "registro_escritas": len(changed), "registro_borradas": len(gone), **stats}


def registro(conn) -> rr.Registro:
    return rr.Registro(tuple(row) for row in conn.execute("select rut, nombre, estado from rut_registro order by rut"))
