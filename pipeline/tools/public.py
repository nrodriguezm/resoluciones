"""What the HTTP server may see: the sanitized copy and the names in it.

`reso publish` (pipeline/jobs/publish.py) copies exactly these tables and `sql_query` over HTTP reads
exactly these. A new table of the schema has to be added to one of the two lists: a test fails otherwise.
"""
import os
from pathlib import Path

from pipeline.config import settings

PUBLIC_TABLES = (
    "resoluciones", "chunks", "entities", "resolucion_entities", "entity_aliases", "actores", "actor_entities",
    "organos", "actos", "acto_motivos", "acto_partes", "acto_urbanismo", "acto_expropiacion", "multas_transito",
    "multas_transito_docs", "multas_matriculas",
)
PUBLIC_VIRTUAL = ("resoluciones_fts", "entities_fts", "chunks_vec")
# Bookkeeping, or about the people who use the system. Never copied.
PRIVATE_TABLES = (
    "raw_documents", "pipeline_runs", "entity_extractions", "facts_meta", "acto_reparto", "rut_registro", "rut_revision", "cls_seeds", "cls_labels",
    "cls_gold", "cls_llm_labels", "cls_clusters", "watches", "watch_hits", "eval_runs",
)
VIEW_PREFIX = "v_"
# About the staff as persons (designations, leave, disciplinary files): no remote caller reads them by person. The view is
# not created in the copy, and the links between these acts and their person are left out of acto_partes.
PRIVATE_VIEWS = ("v_actor_actos_personal",)
PERSONNEL_TIPOS = (
    "designacion", "asignacion_tareas", "contratacion", "compensacion", "horas_extras", "extension_horaria", "licencia",
    "traslado", "renuncia_baja", "personal_otros", "sumario", "llamado_concurso",
)

# Marks a file as written by `reso publish`; the HTTP server opens nothing else. SANITIZER_VERSION goes up when the
# masking improves, so that a server with the new rules does not serve a copy made with the old ones.
APPLICATION_ID = 0x5245534F          # 'RESO'
SANITIZER_VERSION = 5


def serve_db_path() -> Path:
    """The sanitized copy. It has its own directory, so a container can mount that and nothing else."""
    return Path(os.getenv("RESO_SERVE_DB_PATH") or settings.DATA_DIR / "serve" / "resoluciones.db")


def is_sanitized(conn) -> bool:
    return (conn.execute("pragma application_id").fetchone()[0] == APPLICATION_ID
            and conn.execute("pragma user_version").fetchone()[0] == SANITIZER_VERSION)
