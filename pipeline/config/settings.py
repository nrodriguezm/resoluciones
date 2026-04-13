import os

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://resoluciones:resoluciones@postgres:5432/resoluciones",
)

RAW_DATA_DIR = os.getenv("RAW_DATA_DIR", "data/raw")

# IMM Gestar Domino base URLs
GESTAR_BASE = "https://www.montevideo.gub.uy/asl/sistemas/gestar"
INDEX_VIEW_URL = f"{GESTAR_BASE}/resoluci.nsf/BetaWebFechaApAsc?OpenView"
DOC_BASE_URL = f"{GESTAR_BASE}/Resoluci.nsf"

# Scraping politeness
REQUEST_DELAY_SECONDS = float(os.getenv("REQUEST_DELAY_SECONDS", "1.5"))
REQUEST_TIMEOUT_SECONDS = float(os.getenv("REQUEST_TIMEOUT_SECONDS", "30"))

# MVP cutoff
MVP_YEAR_MIN = 2026
