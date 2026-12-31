"""Alerts: watches (what somebody follows) and the digest that reports what is new.

watches.py  - the `watches` table: add / list / remove, and matching one watch against a set
              of resolutions
digest.py   - what is new in a period: hits per watch (recorded in `watch_hits` so nothing is
              reported twice) and a general section, rendered as Markdown, HTML or Telegram text

Everything is SQL over the local database plus, for semantic watches, the local embedder.
No model call. See docs/alerts.md.
"""
import re
from pathlib import Path

ALERTS_SQL = Path(__file__).resolve().parents[1] / "sql" / "alerts.sql"

# Identity card numbers: 'C.I. Nº 1.234.567-8', 'C.I. 1.234.567', 'cédula ... 1234567-8', or the
# bare dotted form with its check digit.
_CI_LABELLED = re.compile(
    r"(?:\bC\.?\s?I\.?|\bc[ée]dula(?:\s+de\s+identidad)?)\s*(?:N[º°o]?\.?|No\.|Nro\.?|n[úu]mero)?\s*:?\s*"
    r"\d[\d.]{5,10}(?:\s?-\s?\d)?",
    re.I,
)
_CI_BARE = re.compile(r"(?<![\d.,/])\d\.\d{3}\.\d{3}\s?-\s?\d\b")
CI_MASK = "C.I. [omitida]"


def has_ci(text: str | None) -> bool:
    """True when the text carries something that reads as an identity card number."""
    text = text or ""
    return bool(_CI_LABELLED.search(text) or _CI_BARE.search(text))


def mask_ci(text: str | None) -> str:
    """The text with identity card numbers replaced. Applied to everything a digest prints."""
    text = text or ""
    return _CI_BARE.sub("[omitida]", _CI_LABELLED.sub(CI_MASK, text))


# A personal title followed by a name: 'al funcionario Sr. Nombre Apellido', 'SRA. NOMBRE APELLIDO'.
# The name is dropped and the title kept, so the line still says what the act is about.
_TITLE = r"(?:(?i:Sres|Sras|Srta|Sra|Sr)\b\.?|(?i:Dres|Dras|Dra|Dr|Arq|Ing|Lic|Cra|Cr|Esc|Prof)\.)"
_ROLE = r"(?i:funcionari[oa]s?|ciudadan[oa]s?|pasantes?|becari[oa]s?|contribuyentes?|permisari[oa]s?)"
_NAME_WORD = r"[A-ZÁÉÍÓÚÑÜ][A-Za-zÁÉÍÓÚÑÜáéíóúñü'’-]+"
_PARTICLE = r"(?:de|del|la|las|los|da|das|do|dos|di|DE|DEL|LA|LAS|LOS|DA|DAS|DO|DOS|DI)"
# Uppercase words that end a name in an all-capitals summary.
_STOP = (r"(?!(?:Y|E|O|A|AL|EN|POR|PARA|COMO|CON|QUE|SE|QUIEN|CUY[OA]S?|DESDE|HASTA|RESPECTO|EQUIVALENTE|"
         r"DEPENDIENTE|TITULAR|RESPONSABLE|CI|RUT|SITO|SITA|PROPIETARI[OA]|No|Nº|N°|"
         r"(?i:Sres|Sras|Srta|Sra|Sr|Dres|Dras|Dra|Dr))\b)")
_FIRST = rf"(?!{_PARTICLE}\b){_STOP}{_NAME_WORD}"
_PERSON = re.compile(
    rf"\b({_ROLE}\s+{_TITLE}|{_TITLE}|{_ROLE})(\s+)"
    rf"({_FIRST}(?:\s+(?:{_PARTICLE}\s+)*{_STOP}{_NAME_WORD}){{0,4}})"
)
NAME_MASK = "[nombre omitido]"


_STREET = re.compile(r"(?i:calle|avenida|av\.|avda\.|bulevar|bvar\.|camino|cno\.|plaza|plazoleta|rambla|pasaje|esquina|esq\.)\s+$")


def _mask_name(match: re.Match) -> str:
    # 'sito en la calle Dr. Nombre Apellido 1234' is a street, not a person.
    if _STREET.search(match.string[max(0, match.start() - 12):match.start()]):
        return match.group(0)
    return f"{match.group(1)}{match.group(2)}{NAME_MASK}"


def mask_personal(text: str | None) -> str:
    """mask_ci plus the names that follow a personal title or a staff role. Conservative on the
    side of hiding: the digest goes to chats, and the link to the resolution has the full text."""
    return _PERSON.sub(_mask_name, mask_ci(text))


def ensure_schema(conn) -> None:
    """Create watches / watch_hits / eval_runs when missing (additive, idempotent)."""
    conn.executescript(ALERTS_SQL.read_text(encoding="utf-8"))
    conn.commit()
