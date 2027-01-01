"""Configuration. Everything is overridable through environment variables."""
import os
from pathlib import Path

DATA_DIR = Path(os.getenv("RESO_DATA_DIR", "data"))
RAW_DATA_DIR = Path(os.getenv("RESO_RAW_DIR", str(DATA_DIR / "raw")))
DB_PATH = Path(os.getenv("RESO_DB_PATH", str(DATA_DIR / "resoluciones.db")))
# Optional: the national supplier register (rut,nombre,estado,nombre_norm), read by `reso aliases`. An empty
# variable counts as not set (Path("") would be the current folder).
RUT_REGISTER_PATH = Path(os.getenv("RESO_RUT_REGISTER") or DATA_DIR / "ruts.csv")

# IMM "gestar" Lotus Domino site. Pages are served as ISO-8859-1.
SITE_BASE = "https://www.montevideo.gub.uy"
GESTAR_DB = "/asl/sistemas/gestar/resoluci.nsf"
# Daily listing: every resolution approved on a date, grouped by departamento > tema.
INDEX_URL_TEMPLATE = (
    SITE_BASE + GESTAR_DB
    + "/BetaWebFechaAp?OpenView&RestrictToCategory={yyyy}/{mm}/{dd}&ExpandView&Count=2000"
)
# A document is addressable by UNID alone using view "0".
DOC_URL_TEMPLATE = SITE_BASE + GESTAR_DB + "/0/{unid}?OpenDocument"
SOURCE_ENCODING = "iso-8859-1"

USER_AGENT = os.getenv("RESO_USER_AGENT", "Mozilla/5.0 (X11; Linux x86_64) resoluciones-research")
# A faster crawl got the client challenged by the site's bot protection, so 2.5 s is a floor: the
# variable can slow the crawler down, never speed it up.
MIN_REQUEST_DELAY_SECONDS = 2.5
REQUEST_DELAY_SECONDS = max(
    MIN_REQUEST_DELAY_SECONDS, float(os.getenv("RESO_REQUEST_DELAY") or MIN_REQUEST_DELAY_SECONDS)
)
REQUEST_TIMEOUT_SECONDS = float(os.getenv("RESO_REQUEST_TIMEOUT", "40"))

# Local embeddings (fastembed, ONNX on CPU). Changing the model means re-embedding.
EMBEDDING_MODEL = os.getenv(
    "RESO_EMBEDDING_MODEL", "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
)
EMBEDDING_DIM = int(os.getenv("RESO_EMBEDDING_DIM", "384"))
