"""Raw tier on disk: the bytes the site served, untouched."""
import datetime as dt
import hashlib
import os
import re
from pathlib import Path

from pipeline.config import settings

_UNID_RE = re.compile(r"[0-9a-f]{32}")


def relative_path(unid: str, fecha) -> str:
    """{yyyy}/{mm}/{unid}.html, relative to RAW_DATA_DIR. fecha: date or 'yyyy-mm-dd'."""
    if not _UNID_RE.fullmatch(unid):
        raise ValueError(f"not a UNID: {unid!r}")
    if not isinstance(fecha, dt.date):
        fecha = dt.date.fromisoformat(fecha)
    return f"{fecha.year:04d}/{fecha.month:02d}/{unid}.html"


def write_raw(unid: str, fecha, content: bytes) -> tuple[str, str]:
    """Store content and return (relative_path, sha256). Writing the same bytes again is a no-op."""
    rel = relative_path(unid, fecha)
    sha256 = hashlib.sha256(content).hexdigest()
    target = Path(settings.RAW_DATA_DIR) / rel
    if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest() == sha256:
        return rel, sha256
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    return rel, sha256
