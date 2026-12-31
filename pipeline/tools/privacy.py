"""C.I. (identity card) masking shared by the web explorer and the tool layer.

The documents are public records, but an identity-card number has no place in an answer.
`mask_ci` works on patterns; `mask_result` also hides every number the entity index knows
to be a C.I. Over-masking is preferred to leaking.
"""
from __future__ import annotations

import re
import threading
import time

MASK = "•••"
_CI_LABELED = re.compile(
    # \[ \] : search snippets wrap matched words in brackets ("[cédula] de [identidad] N° ...")
    r"(?<![\w.])\[?(?:C\.[ ]?I\.?|CI|[Cc][eé]dula\]?(?:\s+\[?de\]?\s+\[?[Ii]dentidad)?)\]?(?![\w])"
    r"[\s:]*(?:(?:N(?:ro|[º°o])?\.?\s?[º°]?|n[uú]mero)\s*)?:?\s*\[?\d[\d.\s]{3,10}\d\]?(?:\s?-\s?\d)?(?!\d)"
)
_CI_DOTTED_DV = re.compile(r"(?<![\d.])\d\.\d{3}\.\d{3}\s?-\s?\d(?!\d)")
# Staff tables ("| 5248/25 1234567 | NOMBRE |", "| V 1234567 |"): a 7-8 digit number that closes a cell.
# or opens one ("| 1234567 3 | NOMBRE"). An integer amount alone in a table cell is masked too; that is
# the accepted cost.
_CI_TABLE = re.compile(r"(?<![\d./,])(?:\d\.\d{3}\.\d{3}|\d{7,8})(?:-\d)?(?=\s*\|)")
_CI_TABLE_START = re.compile(r"(?<=\|\s)((?:V\s)?(?:\d{1,5}/\d\d\s)?)(?:\d\.\d{3}\.\d{3}|\d{7,8})(?:-\d)?(?!\d|[.,]\d)")
_CI_CELL = re.compile(r"\d{6,8}")


def mask_ci(text: str) -> str:
    """Replace identity-card numbers with a mask. Over-masking is preferred to leaking."""
    if not text or not any(ch.isdigit() for ch in text):
        return text
    text = _CI_LABELED.sub(f"C.I. {MASK}", text)
    text = _CI_DOTTED_DV.sub(MASK, text)
    text = _CI_TABLE.sub(MASK, text)
    return _CI_TABLE_START.sub(lambda m: m.group(1) + MASK, text)


def mask_known(text: str, ci_values: list[str]) -> str:
    """Also mask the numbers the entity index knows to be a C.I. in this resolution."""
    for value in ci_values:
        digits = re.sub(r"\D", "", value or "")
        if len(digits) < 6:
            continue
        pattern = r"(?<!\d)" + r"[.\s]?".join(digits) + r"(?:\s?-\s?\d|\d)?(?!\d)"
        text = re.sub(pattern, MASK, text)
    return mask_ci(text)


# ---------------------------------------------------------------- tool results

_KNOWN_TTL_SECONDS = 600
_known_lock = threading.Lock()
_known: dict = {"at": 0.0, "path": None, "digits": frozenset()}
_NUMBER = re.compile(r"(?<![\d.,/])\d(?:[.\s]?\d){6,7}(?:\s?-\s?\d)?(?![\d/]|[.,]\d)")


def known_ci_digits(db_path=None) -> frozenset:
    """Digits of every C.I. in the entity index (with and without the check digit). Cached."""
    from pipeline.tools import core   # late: core imports nothing from here

    path = str(core._db_path(db_path))
    with _known_lock:
        if _known["path"] == path and time.monotonic() - _known["at"] < _KNOWN_TTL_SECONDS:
            return _known["digits"]
    digits = set()
    try:
        conn = core.connect_ro(db_path)
        try:
            for (value,) in conn.execute("select valor_norm from entities where tipo = 'ci'"):
                d = re.sub(r"\D", "", value or "")
                if len(d) >= 7:
                    digits.add(d)
                    digits.add(d[:-1])
        finally:
            conn.close()
    except Exception:   # no database yet: pattern masking still applies
        pass
    frozen = frozenset(x for x in digits if len(x) >= 7)
    with _known_lock:
        _known.update(at=time.monotonic(), path=path, digits=frozen)
    return frozen


def mask_text(text: str, known: frozenset = frozenset()) -> str:
    if not text or not any(ch.isdigit() for ch in text):
        return text
    text = mask_ci(text)
    if known:
        text = _NUMBER.sub(lambda m: MASK if re.sub(r"\D", "", m.group(0)) in known else m.group(0), text)
    return text


def mask_result(value, known: frozenset = frozenset(), _ci_row: bool = False):
    """Copy of a tool result with C.I. numbers masked in every string. Rows that describe a
    C.I. entity (`tipo == 'ci'`) lose every digit run of their text fields."""
    if isinstance(value, str):
        if _ci_row:
            return re.sub(r"\d[\d.\s-]{4,}\d", MASK, value)
        return mask_text(value, known)
    if isinstance(value, dict):
        ci_row = value.get("tipo") == "ci"
        return {k: mask_result(v, known, ci_row and k != "tipo") for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [mask_result(v, known, _ci_row) for v in value]
    return value
